"""Pinned tool archives (MBS, Merkle Build Service): durable, content-addressed copies of the tool zips a template
pins by sha256 (today: Verus, ``verus.asset_sha256``), served unauthenticated at /api/mbs/v1/artifacts/blob/<sha256>.

Upstream deletes the assets of Verus' rolling releases after about a day, so an opted-in repo publishes its own build
as a GitHub release asset under a ``verus-dist/`` tag. The first request for its sha256 mirrors it into the MBS CAS
(sha256-checked) and records a ``tool`` artifact row; later requests, Roadrunner engines, the T2 plan and devs read the
CAS copy. Only assets of enabled MBS repos whose GitHub digest equals the requested sha256 qualify, so the endpoint
cannot be used to fetch anything else, and an unknown sha256 costs at most one cached release listing per repo.
"""

from __future__ import annotations

import gzip
import hashlib
import re
import threading
import time
import zlib

import structlog

from app.mbs import s3 as S3

log = structlog.get_logger(__name__)

TAG_PREFIXES = ("verus-dist/",)
KIND = "tool"
NIL_SUB = "00000000-0000-0000-0000-000000000000"
LIST_TTL_S = 300.0
MAX_BYTES = 1 << 30
SHA_RE = re.compile(r"^[0-9a-f]{64}$")

_lock = threading.Lock()
_mirror_lock = threading.Lock()
_index: dict[str, tuple[float, dict[str, dict]]] = {}


def _qualifies(tag: str) -> bool:
    return any(tag.startswith(p) for p in TAG_PREFIXES)


def _repo_index(mbs, repo: str, now: float) -> dict[str, dict]:
    """sha256 -> {repo, tag, name, id, size} for the repo's tool-release assets (cached LIST_TTL_S)."""
    with _lock:
        hit = _index.get(repo.lower())
    if hit and now - hit[0] < LIST_TTL_S:
        return hit[1]
    idx: dict[str, dict] = {}
    try:
        for rel in mbs.gh.releases(repo):
            tag = rel.get("tag_name") or ""
            if not _qualifies(tag):
                continue
            for a in rel.get("assets") or []:
                d = a.get("digest") or ""
                if d.startswith("sha256:") and SHA_RE.match(d[7:]):
                    idx[d[7:]] = {
                        "repo": repo,
                        "tag": tag,
                        "name": a.get("name"),
                        "id": a.get("id"),
                        "size": a.get("size"),
                    }
    except Exception as e:  # noqa: BLE001 - a GitHub hiccup is a miss, retried after the TTL
        log.warning("mbs_tool_index_failed", repo=repo, error=str(e)[:200])
        if hit:
            idx = hit[1]  # keep serving the last listing; retry after another TTL, not on every request
    with _lock:
        _index[repo.lower()] = (now, idx)
    return idx


def _tool_row(mbs, sha: str) -> dict | None:
    for a in mbs.store.artifacts_by_sha(sha):
        if a.get("kind") == KIND:
            r = mbs.store.repo(a["repo"])
            if r and r["enabled"]:
                return a
    return None


def _stored_raw(mbs, sha: str) -> int | None:
    """Size of the archive's raw bytes at ``cas/<sha>`` (what the 307 serves), or None when it is not there. A copy
    the CLI uploaded (gzip-1, when the mirror was unavailable at T0b) is rewritten raw; anything that does not hash
    to ``sha`` counts as absent. node-exec reads either form."""
    key = S3.cas_key(sha)
    if mbs.s3.head(key) is None:
        return None
    body = mbs.s3.get(key)
    if body is None:
        return None
    if hashlib.sha256(body).hexdigest() == sha:
        return len(body)
    try:
        raw = gzip.decompress(body)
    except (OSError, EOFError, zlib.error):
        return None
    if hashlib.sha256(raw).hexdigest() != sha:
        return None
    mbs.s3.put(key, raw, "application/zip")
    return len(raw)


def ensure(mbs, sha: str) -> dict | None:
    """The ``tool`` artifact row for ``sha`` once its bytes are in the CAS (mirroring the GitHub release asset on
    first use), or None when ``sha`` is no pinned tool archive of an enabled repo."""
    sha = sha.lower()
    if not SHA_RE.match(sha) or mbs.s3 is None:
        return None
    row = _tool_row(mbs, sha)
    # cheap check per request: the raw archive has the asset's size (a gzip copy uploaded later does not)
    if row is not None and mbs.s3.head(S3.cas_key(sha)) == row["size"]:
        return row
    if mbs.gh is None or mbs.demo:
        return None
    now = time.monotonic()
    found = None
    for r in mbs.store.repos():
        if r.get("enabled"):
            found = _repo_index(mbs, r["repo"], now).get(sha)
            if found:
                break
    if not found:
        return None
    with _mirror_lock:
        size = _stored_raw(mbs, sha)
        if size is None:
            t = time.monotonic()
            try:
                data = mbs.gh.release_asset(found["repo"], found["id"], max_bytes=MAX_BYTES)
            except Exception as e:  # noqa: BLE001 - a miss: T0b asks the client to upload its staged copy instead
                log.warning("mbs_tool_mirror_failed", repo=found["repo"], tag=found["tag"], error=str(e)[:200])
                return None
            got = hashlib.sha256(data).hexdigest()
            if got != sha:
                log.warning("mbs_tool_hash_mismatch", repo=found["repo"], tag=found["tag"], want=sha[:12], got=got[:12])
                return None
            mbs.s3.put(S3.cas_key(sha), data, "application/zip")
            size = len(data)
            log.info(
                "mbs_tool_mirrored",
                repo=found["repo"],
                tag=found["tag"],
                name=found["name"],
                sha=sha,
                size=len(data),
                secs=round(time.monotonic() - t, 2),
            )
        row = {
            "repo": found["repo"],
            "tree": f"{found['tag']}/{found['name']}",
            "kind": KIND,
            "sha256": sha,
            "size": size,
            "path": found["name"] or "",
            "template_blob": "",
            "submission_id": NIL_SUB,
        }
        mbs.store.artifact_put(row)
        mbs.store.event(
            "mbs", "tool_mirrored", found["repo"], None, {"sha256": sha, "tag": found["tag"], "name": found["name"]}
        )
    return _tool_row(mbs, sha) or row


def url(mbs, sha: str, expires: int = 3600) -> str | None:
    """Presigned GET of a pinned tool archive (the endpoint answers 307 to it: archives run to ~100 MB)."""
    row = ensure(mbs, sha)
    if row is None:
        return None
    return mbs.s3.presign("GET", S3.cas_key(sha.lower()), expires=expires)


def declared(template: dict | None) -> list[str]:
    """sha256 of every tool archive the template pins."""
    v = (template or {}).get("verus") or {}
    s = (v.get("asset_sha256") or "").lower()
    return [s] if SHA_RE.match(s) else []


# ------------------------------------------------------------------ test fixtures (template `tests.fixtures`)
GH_DOWNLOAD_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/releases/download/([^?#]+)/([^/?#]+)$"
)
FIXTURE_TIMEOUT_S = 600.0


def _public_https(url: str) -> bool:
    """An https URL whose host resolves only to public addresses (the server never fetches into the lab network)."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit

    u = urlsplit(url or "")
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        return False
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    addrs = {i[4][0] for i in infos}
    return bool(addrs) and all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs)


def _https_get(url: str, max_bytes: int = MAX_BYTES) -> bytes | None:
    """GET a public https URL (at most 3 redirects, each re-checked), body capped at max_bytes."""
    import httpx

    with httpx.Client(timeout=FIXTURE_TIMEOUT_S, follow_redirects=False) as http:
        for _ in range(4):
            if not _public_https(url):
                log.warning("mbs_fixture_url_refused", url=url.split("?")[0][:200])
                return None
            with http.stream("GET", url) as r:
                if r.status_code in (301, 302, 303, 307, 308):
                    url = str(r.url.join(r.headers.get("location", "")))
                    continue
                if r.status_code != 200:
                    log.warning("mbs_fixture_http", url=url.split("?")[0][:200], status=r.status_code)
                    return None
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf += chunk
                    if len(buf) > max_bytes:
                        return None
                return bytes(buf)
    return None


def _gh_release_asset(mbs, url: str) -> bytes | None:
    """A ``https://github.com/<repo>/releases/download/<tag>/<name>`` asset of an enabled MBS repo, read with the
    server's GitHub credentials (the App installation token: private repositories work)."""
    m = GH_DOWNLOAD_RE.match(url or "")
    if not m or mbs.gh is None:
        return None
    repo, tag, name = m.group(1), m.group(2), m.group(3)
    r = mbs.store.repo(repo)
    if not r or not r.get("enabled"):
        return None
    try:
        for rel in mbs.gh.releases(repo):
            if rel.get("tag_name") != tag:
                continue
            for a in rel.get("assets") or []:
                if a.get("name") == name:
                    return mbs.gh.release_asset(repo, a["id"], max_bytes=MAX_BYTES)
    except Exception as e:  # noqa: BLE001 - a miss: the client uploads its staged copy instead
        log.warning("mbs_fixture_mirror_failed", repo=repo, tag=tag, error=str(e)[:200])
    return None


def ensure_fixture(mbs, sha: str, fx: dict, repo: str) -> bool:
    """True once the test fixture with this sha256 is in the MBS CAS, so the client need not upload it: already there
    (an earlier mirror or upload; node-exec checks every blob's hash before using it), else fetched by the server
    from the template's ``mirror`` / ``url``: a GitHub release asset of an enabled MBS repo (server credentials) or a
    public https URL, and sha256-checked. False = the client uploads the copy ``mbs run`` staged."""
    sha = (sha or "").lower()
    if not SHA_RE.match(sha) or mbs.s3 is None:
        return False
    key = S3.cas_key(sha)
    if mbs.s3.head(key) is not None:
        return True
    if mbs.demo:
        return False
    with _mirror_lock:
        if mbs.s3.head(key) is not None:
            return True
        for src in (fx.get("mirror"), fx.get("url")):
            if not src:
                continue
            t = time.monotonic()
            data = _gh_release_asset(mbs, src) if GH_DOWNLOAD_RE.match(src) else None
            if data is None:  # a public URL (a public GitHub release download works this way too)
                try:
                    data = _https_get(src)
                except Exception as e:  # noqa: BLE001 - a miss
                    log.warning("mbs_fixture_fetch_failed", url=src.split("?")[0][:200], error=str(e)[:200])
                    data = None
            if data is None:
                continue
            got = hashlib.sha256(data).hexdigest()
            if got != sha:
                log.warning("mbs_fixture_hash_mismatch", url=src.split("?")[0][:200], want=sha[:12], got=got[:12])
                continue
            mbs.s3.put(key, data, "application/octet-stream")
            log.info("mbs_fixture_mirrored", repo=repo, sha=sha, size=len(data), secs=round(time.monotonic() - t, 2))
            mbs.store.event("mbs", "fixture_mirrored", repo, None, {"sha256": sha, "url": src.split("?")[0][:300]})
            return True
    return False
