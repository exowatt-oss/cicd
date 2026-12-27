"""HTTP client for the MBS API (`/api/mbs/v1`, CONTRACT §7) — stdlib urllib, bounded timeouts, no prompts."""
import base64
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

from mbs import __version__
from mbs import common as C
from mbs import dagutil as D
from mbs import wire

DEFAULT_URL = "https://cicd.apps.exowatt.com"
PREFIX = "/api/mbs/v1"
TERMINAL = ("accepted", "rejected", "error", "superseded")
SINGLE_PUT_MAX = 64 << 20
PART = 32 << 20


class ApiError(Exception):
    def __init__(self, status, code, message, exit_code=None):
        super().__init__("%s: %s" % (code, message))
        self.status = status
        self.code = code
        self.message = message
        self.exit_code = exit_code if exit_code is not None else (3 if status in (0, 502, 503, 504) or status >= 500
                                                                  else 1 if status in (409, 422) else 2)


def base_url():
    return os.environ.get("MBS_URL", DEFAULT_URL).rstrip("/")


class Client:
    def __init__(self, url=None, token=None, timeout=60):
        self.url = (url or base_url()).rstrip("/")
        self._token = token
        self.timeout = timeout

    @property
    def token(self):
        if self._token is None:
            from mbs import sign
            self._token = sign.gh_token()
        return self._token

    def _req(self, method, path, body=None, ctype=None, auth=True, timeout=None, raw=False, headers=None):
        url = path if path.startswith("http") else self.url + PREFIX + path
        data = None
        h = {"User-Agent": "mbs/%s" % __version__, "Accept": "application/json"}
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                data = bytes(body)
                h["Content-Type"] = ctype or "application/octet-stream"
            else:
                data = json.dumps(body).encode()
                h["Content-Type"] = "application/json"
        if auth:
            h["Authorization"] = "Bearer " + self.token
        h.update(headers or {})
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                payload = r.read()
                if raw:
                    return payload, dict(r.headers)
                try:
                    return json.loads(payload) if payload else {}
                except ValueError:
                    raise ApiError(r.status, "bad_response", "%s %s did not return JSON (is MBS deployed at %s?)"
                                   % (method, url.split("?")[0], self.url), exit_code=3)
        except urllib.error.HTTPError as e:
            txt = e.read()
            code, msg = "http_%d" % e.code, txt[:300].decode(errors="replace")
            try:
                d = json.loads(txt).get("detail")
                if isinstance(d, dict):
                    code, msg = d.get("error", code), d.get("message", msg)
                elif isinstance(d, str):
                    msg = d
            except (ValueError, AttributeError):
                pass
            raise ApiError(e.code, code, msg)
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as e:
            raise ApiError(0, "unreachable", "%s %s: %s" % (method, url.split("?")[0], getattr(e, "reason", e)))

    def get(self, path, **kw):
        return self._req("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self._req("POST", path, body if body is not None else {}, **kw)

    def put(self, path, body, **kw):
        return self._req("PUT", path, body, **kw)

    def delete(self, path, **kw):
        return self._req("DELETE", path, **kw)

    # ---- blobs
    def put_presigned(self, url, body, timeout=600):
        req = urllib.request.Request(url, data=body, method="PUT", headers={"Content-Type": "application/gzip"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.headers.get("ETag", "").strip('"')

    def upload_blob(self, entry, raw, submission):
        """entry = {sha256, url} | {sha256, multipart:{upload_id, part_size, parts:[url…]}}; body = gzip-1(raw)."""
        sha = entry["sha256"]
        body = wire.gzip_blob(raw)
        try:
            if "multipart" in entry:
                mp = entry["multipart"]
                ps = int(mp.get("part_size") or PART)
                etags = []
                for i, url in enumerate(mp["parts"]):
                    etags.append(self.put_presigned(url, body[i * ps:(i + 1) * ps]))
                return {"sha256": sha, "upload_id": mp["upload_id"], "etags": etags}
            self.put_presigned(entry["url"], body)
            return None
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as e:
            if isinstance(e, urllib.error.HTTPError):
                raise ApiError(e.code, "blobs_missing", "upload of %s failed: HTTP %d" % (sha[:12], e.code))
            # presigned endpoint unreachable from this client → authenticated proxy fallback
            self._req("PUT", "/blobs/%s?submission=%s" % (sha, submission), body, ctype="application/gzip",
                      timeout=600)
            return None


# ------------------------------------------------------------------ submit flow
def frontier_bundle(run_dir, keys):
    keys = set(keys)
    with open(os.path.join(run_dir, "frontier-all.json.gz"), "rb") as f:
        nodes = wire.unpack_frontier(f.read())
    return wire.pack_frontier([n for n in nodes if n["key"] in keys]), nodes


def submit(run_dir, pr=None, ref=None, wait=True, timeout=1800, client=None, out=sys.stdout, key=None):
    from mbs import record
    cl = client or Client()
    t0 = time.time()
    ver = cl.get("/version", auth=False)
    if ver.get("tooling_digest") and ver["tooling_digest"] != D.tooling_digest():
        raise ApiError(400, "client_outdated", "this mbs (%s) differs from the server's; run `mbs self-update`, "
                                               "then `mbs run` again" % __version__, exit_code=2)
    token_raw, sig = record.seal(run_dir, pr=pr, ref=ref, key=key)
    with open(os.path.join(run_dir, "nodes.bin"), "rb") as f:
        nodes_bin = f.read()
    body = {"token_b64": base64.b64encode(token_raw).decode(), "sig": sig,
            "nodes_bin_b64": base64.b64encode(nodes_bin).decode()}
    r = cl.post("/submissions", body)
    sid = r["id"]
    out.write("mbs: submission %s — %s (%d ledger hits, %d frontier)\n"
              % (sid, r.get("state"), r.get("hits", 0), len(r.get("frontier_keys") or [])))
    upload_bytes = 0
    if r.get("state") == "needs_frontier":
        bundle, _ = frontier_bundle(run_dir, r["frontier_keys"])
        fr = cl.put("/submissions/%s/frontier" % sid, bundle, ctype="application/gzip", timeout=300)
        if fr.get("state") == "rejected":
            return finish(cl, sid, wait=False, out=out)
        cas = C.CAS(os.path.join(record.CACHE, "cas"))
        completes = []
        missing = fr.get("missing") or []
        for i, m in enumerate(missing):
            if not cas.has(m["sha256"]):
                raise ApiError(409, "blobs_missing", "blob %s is not in the local CAS (%s); re-run `mbs run`"
                               % (m["sha256"][:12], cas.root), exit_code=1)
            raw = cas.get_bytes(m["sha256"])
            upload_bytes += len(raw)
            c = cl.upload_blob(m, raw, sid)
            if c:
                completes.append(c)
        if completes:
            cl.post("/submissions/%s/blobs/complete" % sid, {"multipart": completes})
        if missing:
            out.write("mbs: uploaded %d blob(s), %.1f MB raw in %.1fs\n" % (len(missing), upload_bytes / 1e6,
                                                                             time.time() - t0))
        s = cl.post("/submissions/%s/seal" % sid, {})
        out.write("mbs: %s%s\n" % (s.get("state"), (" (job %s)" % s["job"]) if s.get("job") else ""))
    return finish(cl, sid, wait=wait, timeout=timeout, out=out)


def finish(cl, sid, wait=True, timeout=1800, out=sys.stdout):
    deadline = time.time() + timeout
    d = cl.get("/submissions/%s" % sid)
    if d.get("state") not in TERMINAL:
        out.write("mbs: %s — follow it at %s/mbs/submissions/%s or with `mbs watch %s`\n"
                  % (d.get("state", "verifying"), cl.url, sid, sid))
        out.flush()
    while wait and d.get("state") not in TERMINAL and time.time() < deadline:
        time.sleep(3)
        try:
            d = cl.get("/submissions/%s" % sid)
        except ApiError as e:
            if e.status not in (0, 502, 503, 504):
                raise
    print_detail(d, out)
    st = d.get("state")
    if st == "accepted":
        return 0
    if st in ("rejected", "superseded"):
        return 1
    if st == "error":
        return 3
    if wait:
        out.write("mbs: still %s after %ds; check later with `mbs status %s`\n" % (st, timeout, sid))
        return 3
    return 0


def _ms(v):
    return "-" if v is None else ("%.0f ms" % v if v < 1000 else "%.1f s" % (v / 1000.0))


def print_detail(d, out=sys.stdout):
    tiers = d.get("tiers") or {}
    out.write("mbs: %s %s %s head %s — %s\n" % (d.get("id", "?"), d.get("repo", ""),
                                                ("PR #%s" % d["pr"]) if d.get("pr") else d.get("ref") or "",
                                                (d.get("head") or "")[:12], (d.get("state") or "?").upper()))
    if tiers:
        out.write("     T0a %s · T1 %s · T0b %s · upload %s · T2 wall %s (sum %s) · total %s\n" % tuple(
            _ms(tiers.get(k)) for k in ("t0a_ms", "t1_ms", "t0b_ms", "upload_ms", "t2_wall_ms", "t2_sum_ms",
                                        "total_ms")))
    if d.get("nodes") is not None:
        out.write("     nodes %s · ledger hits %s · frontier %s\n" % (d.get("nodes"), d.get("hits"), d.get("frontier")))
    tests = d.get("tests")
    if tests:
        verified = d.get("state") == "accepted"
        out.write("     tests %s/%s %s (set fixed by the base template) · root %s\n"
                  % (tests.get("passed") if verified else "?", tests.get("expected"),
                     "passed, verified by cicd" if verified else "claimed, verified by re-running them (T2) or the "
                     "ledger", (tests.get("root") or "")[:12]))
        for r in tests.get("runs") or []:
            names = r.get("names") or []
            proof = {"t2": "re-run by T2", "ledger": "ledger hit"}.get(r.get("test_proof"), "?")
            out.write("       test:%s %s tests %s x%s: %s, list: %s · %s%s\n" % (
                r.get("name"), r.get("expected"), r.get("target"), r.get("repeat"), proof,
                {"t2": "re-run by T2", "ledger": "ledger hit"}.get(r.get("testlist_proof"), "?"), ", ".join(names[:8]),
                " …" if len(names) > 8 or r.get("names_truncated") else ""))
    rj = d.get("reject")
    if rj:
        out.write("     REJECTED at %s: %s — %s\n" % (rj.get("tier"), rj.get("code"), rj.get("title") or rj.get("message")))
        if rj.get("title") and rj.get("message"):
            out.write("     detail: %s\n" % rj["message"][:600])
        if rj.get("fix"):
            out.write("     fix: %s\n" % rj["fix"])
        if rj.get("cmd"):
            out.write("     run: %s\n" % rj["cmd"])
    st = d.get("status") or {}
    if st.get("url"):
        out.write("     status %s=%s %s\n" % (st.get("context", "mbs/verify"), st.get("state"), st.get("url")))
    rel = d.get("release")
    if rel:
        out.write("     release %s (%s bytes)%s\n" % ((rel.get("sha256") or "")[:12], rel.get("size"),
                                                    " deployable" if rel.get("deployable") else ""))
