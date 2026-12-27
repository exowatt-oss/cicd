"""`mbs setup` and `mbs watch` — getting started and following a verification (CONTRACT-CHANGES C8).

``setup`` is idempotent and never prompts: it checks the install, updates the CLI when the server's tooling
differs, runs the doctor checks, creates an ed25519 signing key only when there is none, registers it,
looks at the current repo / PR, and prints the same checklist the cicd MBS page shows.
Exit: 0 ready · 2 something to fix (each ✗ line says how) · 3 server unreachable.

``watch`` follows one submission until it is terminal: stage times, T2 elapsed against the estimate, then the
verdict (and, on a reject, the fix). Exit like ``mbs submit``: 0 accepted · 1 rejected · 3 error/timeout.
"""
import os
import shutil
import subprocess
import sys
import time

from mbs import __version__

STEP_LABEL = {
    "cli": "CLI installed",
    "key": "signing key registered",
    "repo": "a repo opted in",
    "submit": "first submission",
    "accepted": "first accepted",
}
UPDATED_ENV = "MBS_SETUP_UPDATED"
NO_ENV = dict(os.environ, GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0")


def _marks(out):
    enc = (getattr(out, "encoding", None) or "ascii").lower()
    try:
        "✓✗–⟳".encode(enc)
        return {"ok": "✓", "bad": "✗", "skip": "–", "run": "⟳"}
    except (UnicodeEncodeError, LookupError):
        return {"ok": "+", "bad": "x", "skip": "-", "run": "*"}


class _Report:
    def __init__(self, out):
        self.out, self.m, self.worst = out, _marks(out), 0

    def line(self, state, name, detail="", fix=None, sev=2):
        self.out.write("  %s %-15s %s\n" % (self.m[state], name, detail))
        if fix:
            self.out.write("    %-15s → %s\n" % ("", fix))
        if state == "bad":
            self.worst = max(self.worst, sev)

    def head(self, title):
        self.out.write("\n%s\n" % title)


def _pyz_path():
    p = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return p if os.path.isfile(p) else None


def _git_repo():
    """(top-level dir, owner/name) of the git checkout we are in, or (None, None)."""
    try:
        p = subprocess.run(["git", "rev-parse", "--show-toplevel"], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=20, env=NO_ENV)
        if p.returncode != 0:
            return None, None
        top = p.stdout.decode().strip()
        from mbs import record
        return top, record.repo_slug(top)
    except Exception:  # noqa: BLE001 - not a GitHub checkout: setup just skips the repo line
        return None, None


def _pr_here():
    """(number, labels) of the PR for the current branch, or (None, None)."""
    if not shutil.which("gh"):
        return None, None
    try:
        p = subprocess.run(["gh", "pr", "view", "--json", "number,labels", "--jq", "[.number, [.labels[].name]]"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=30, env=NO_ENV)
        if p.returncode != 0:
            return None, None
        import json
        n, labels = json.loads(p.stdout.decode() or "null") or (None, None)
        return n, labels
    except Exception:  # noqa: BLE001
        return None, None


def _ensure_key(rep, key=None, generate=True):
    """The signing key's public line, creating ~/.ssh/id_ed25519 (no passphrase) only when nothing is there."""
    from mbs import sign
    try:
        pub = sign.public_key(key)
    except sign.SignError as e:
        path = sign.key_path(key)
        if not generate or os.path.exists(path) or os.path.exists(path + ".pub") or not shutil.which("ssh-keygen"):
            rep.line("bad", "signing key", str(e), "ssh-keygen -t ed25519 -N '' -f %s" % path)
            return None
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        host = (os.uname().nodename or "host").split(".")[0]
        p = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "mbs@%s" % host, "-f", path],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        if p.returncode != 0:
            rep.line("bad", "signing key", "ssh-keygen failed: %s" % p.stderr.decode(errors="replace")[-200:],
                     "ssh-keygen -t ed25519 -N '' -f %s" % path)
            return None
        pub = sign.public_key(key)
        rep.line("ok", "signing key", "created %s (%s)" % (path, sign.fingerprint(pub)))
        return pub
    ok, why = sign.key_type_ok(pub)
    if not ok:
        rep.line("bad", "signing key", why, "set MBS_SIGNING_KEY to an ed25519 key")
        return None
    rep.line("ok", "signing key", "%s %s" % (pub.split()[0], sign.fingerprint(pub)))
    return pub


def setup(client=None, out=sys.stdout, update=True, key=None, generate=True, argv=None):
    from mbs import client as CL
    from mbs import dagutil as D
    from mbs import doctor
    from mbs import sign

    rep = _Report(out)
    out.write("mbs setup — MBS (Merkle Build Service)\n")

    # ---- this machine
    rep.head("This machine")
    pyz = _pyz_path()
    on_path = shutil.which("mbs")
    where = pyz or os.path.dirname(os.path.abspath(__file__))
    rep.line("ok" if on_path or not pyz else "bad", "mbs %s" % __version__, where,
             None if on_path or not pyz else 'export PATH="%s:$PATH"   # add to your shell profile'
             % os.path.dirname(pyz))
    login = tok = None
    for name, ok, detail, fix, sev in doctor.checks(skip_server=True):
        if name == "signing key":
            continue
        if name == "github" and ok:
            tok, login = sign.gh_token(), sign.gh_login()
        rep.line("ok" if ok else "bad", name, detail, None if ok else fix, sev)
    pub = _ensure_key(rep, key, generate)

    # ---- server: same tooling (self-update once), key registered
    rep.head("cicd")
    cl = client or CL.Client(token=tok)
    try:
        ver = cl.get("/version", auth=False)
    except CL.ApiError as e:
        rep.line("bad", "server", "%s: %s" % (cl.url, e.message), "check MBS_URL and your network/VPN", 3)
        out.write("\nmbs setup: cicd unreachable\n")
        return 3
    same = ver.get("tooling_digest") == D.tooling_digest()
    if not same and update and pyz and not os.environ.get(UPDATED_ENV):
        out.write("  %s %-15s updating to the server's tooling…\n" % (rep.m["run"], "mbs"))
        out.flush()
        from mbs import cli
        if cli.cmd_self_update(None) == 0:
            env = dict(os.environ, **{UPDATED_ENV: "1"})
            os.execve(sys.executable, [sys.executable, pyz, "setup"] + list(argv or []), env)
    rep.line("ok" if same else "bad", "server", "%s (mbs %s)" % (cl.url, ver.get("version", "?")),
             None if same else "mbs self-update")

    setup_doc = None
    if tok and login:
        if pub:
            fp = sign.fingerprint(pub)
            try:
                keys = cl.get("/keys?login=%s" % login)
                items = keys.get("keys", keys) if isinstance(keys, dict) else keys
                if any(k.get("fingerprint") == fp and not k.get("revoked_at") for k in items or []):
                    rep.line("ok", "key registered", "%s for @%s" % (fp, login))
                else:
                    host = (os.uname().nodename or "host").split(".")[0]
                    cl.post("/keys", {"key": pub, "title": "mbs %s" % host})
                    rep.line("ok", "key registered", "registered %s for @%s just now" % (fp, login))
            except CL.ApiError as e:
                rep.line("bad", "key registered", e.message, "mbs keys register", 2 if e.status else 3)
        try:
            setup_doc = cl.get("/me/setup")
        except CL.ApiError as e:
            if e.status not in (404, 405):
                rep.line("bad", "checklist", e.message, None, 2 if e.status else 3)

    # ---- the repo you are in
    top, slug = _git_repo()
    if slug and tok:
        rep.head("This repo (%s)" % slug)
        try:
            repos = cl.get("/repos")
            items = repos.get("items", repos) if isinstance(repos, dict) else repos
            mine = next((r for r in items or [] if r.get("repo", "").lower() == slug.lower()), None)
        except CL.ApiError as e:
            rep.line("skip", "opted in", "could not read the repo list: %s" % e.message)
            mine = False
        if mine is False:
            pass
        elif mine and mine.get("enabled"):
            rep.line("ok", "opted in", "base %s" % mine.get("base_branch", "main"))
            pin = os.path.join(top, ".mbs", "pipeline.json")
            rep.line("ok" if os.path.exists(pin) else "bad", ".mbs/pipeline.json",
                     "present" if os.path.exists(pin) else "missing in this checkout",
                     None if os.path.exists(pin) else "pull the base branch (it carries the pinned pipeline)")
            n, labels = _pr_here()
            if n is not None:
                lab = "mbs" in (labels or [])
                # a per-PR next step, not a setup problem: shown, never fails setup
                rep.line("ok" if lab else "skip", "PR #%s" % n, "label `mbs` %s" % ("set" if lab else "not set yet"),
                         None if lab else "mbs pr optin %s" % n)
        else:
            rep.line("bad", "opted in", "%s is not opted in" % slug,
                     "mbs repo enable %s   # cicd admins (or %s/mbs/repos)" % (slug, cl.url))

    # ---- the checklist the MBS page shows
    if setup_doc:
        rep.head("Get started (%d/%d) — as on %s/mbs" % (setup_doc.get("done", 0), setup_doc.get("total", 5), cl.url))
        for s in setup_doc.get("steps") or []:
            rep.out.write("  %s %s\n" % (rep.m["ok"] if s.get("done") else rep.m["skip"],
                                         STEP_LABEL.get(s.get("id"), s.get("id"))))

    # ---- next
    out.write("\nNext\n")
    if rep.worst:
        out.write("  fix the %s lines above, then run `mbs setup` again\n" % rep.m["bad"])
    else:
        out.write("  mbs run && git push && mbs submit --pr <N>    # in an opted-in repo, on a PR labelled `mbs`\n")
    out.write("  track: %s/mbs/submissions   (or `mbs watch`)\n" % cl.url)
    out.write("\nmbs setup: %s\n" % ("ready" if rep.worst == 0 else "fix the items above"))
    return rep.worst


# ------------------------------------------------------------------ watch
STAGE_LABEL = {"t0a": "T0a", "t1": "T1", "t0b": "T0b", "upload": "upload", "t2": "T2", "ledger": "ledger"}


def _dur(ms):
    if ms is None:
        return "-"
    s = ms / 1000.0
    if s < 1:
        return "%d ms" % round(ms)
    if s < 60:
        return "%.1f s" % s
    return "%dm%02ds" % (s // 60, s % 60)


def render(p, d, marks):
    """The ≤ 3-line live view of one submission."""
    head = "mbs: %s %s %s — %s  %s" % (
        (d.get("id") or "?")[:8], d.get("repo", ""), ("PR #%s" % d["pr"]) if d.get("pr") else d.get("ref") or "",
        (p.get("state") or d.get("state") or "?").upper(), _dur(p.get("elapsed_ms")))
    sym = {"done": marks["ok"], "failed": marks["bad"], "active": marks["run"], "pending": "·", "skipped": marks["skip"]}
    t2 = p.get("t2") or {}
    parts = []
    for s in p.get("stages") or []:
        txt = STAGE_LABEL.get(s["id"], s["id"])
        if s.get("ms") is not None:
            txt += " " + _dur(s["ms"])
        elif s["state"] == "active" and s["id"] == "t2" and t2.get("elapsed_ms") is not None:
            txt += " " + _dur(t2["elapsed_ms"])
            if t2.get("est_ms"):
                txt += " / ≈" + _dur(t2["est_ms"])
        parts.append("%s %s" % (sym.get(s["state"], "?"), txt))
    lines = [head, "  " + "  ".join(parts)]
    if t2:
        bits = ["T2: %s nodes" % t2.get("total")]
        if t2.get("done") is not None:
            bits.append("%s reproduced" % t2.get("ok"))
            if t2.get("failed"):
                bits.append("%s did not" % t2["failed"])
        elif t2.get("job"):
            bits.append(t2["job"] + ("" if (t2.get("attempt") or 1) < 2 else " (attempt %s)" % t2["attempt"]))
        if (t2.get("pipeline") or {}).get("url"):
            bits.append(t2["pipeline"]["url"])
        lines.append("  " + " · ".join(str(b) for b in bits))
    return lines


def _resolve(cl, a):
    from mbs import cli
    if a.id:
        return a.id
    repo = None
    try:
        from mbs import common as C
        from mbs import record
        repo = record.repo_slug(C.git(os.getcwd(), "rev-parse", "--show-toplevel").decode().strip())
    except Exception:  # noqa: BLE001
        pass
    pr = a.pr
    if pr is None and repo:
        try:
            pr = cli.current_pr()
        except SystemExit:
            pr = None
    if repo and pr is not None:
        items = cl.get("/submissions?repo=%s&pr=%s&limit=1" % (repo, pr))
    else:
        from mbs import sign
        items = cl.get("/submissions?signer=%s&limit=1" % sign.gh_login())
    items = items.get("items", items) if isinstance(items, dict) else items
    if not items:
        raise SystemExit("mbs watch: no submission found%s; pass an id" % (" for %s PR #%s" % (repo, pr) if pr else ""))
    return items[0]["id"]


def watch(a, client=None, out=sys.stdout, sleep=time.sleep):
    from mbs import client as CL
    cl = client or CL.Client()
    marks = _marks(out)
    try:
        sid = _resolve(cl, a)
        d = cl.get("/submissions/%s" % sid)
    except CL.ApiError as e:
        sys.stderr.write("mbs watch: %s: %s\n" % (e.code, e.message))
        return e.exit_code
    out.write("mbs: %s/mbs/submissions/%s\n" % (cl.url, sid))
    tty = hasattr(out, "isatty") and out.isatty() and os.environ.get("TERM") != "dumb"
    deadline = time.time() + a.timeout
    drawn, last = 0, None
    while True:
        try:
            p = cl.get("/submissions/%s/progress" % sid)
        except CL.ApiError as e:
            if e.status == 404 and e.code != "not_found":
                p = {"state": d.get("state"), "terminal": d.get("state") in CL.TERMINAL, "stages": []}
            elif e.status in (0, 502, 503, 504):
                p = None
            else:
                sys.stderr.write("mbs watch: %s: %s\n" % (e.code, e.message))
                return e.exit_code
        if p is not None:
            lines = render(p, d, marks)
            if tty:
                if drawn:
                    out.write("\x1b[%dF\x1b[J" % drawn)
                out.write("\n".join(lines) + "\n")
                drawn = len(lines)
            else:
                key = (p.get("state"), tuple((s["id"], s["state"]) for s in p.get("stages") or []), (p.get("t2") or {}).get("job"))
                if key != last:
                    out.write("\n".join(lines) + "\n")
                    last = key
            out.flush()
            if p.get("terminal") or a.once:
                break
        if time.time() >= deadline:
            out.write("mbs watch: still running after %ds; `mbs watch %s` to keep following\n" % (a.timeout, sid))
            return 3
        sleep(a.interval)
    if a.once and not (p or {}).get("terminal"):
        return 0
    d = cl.get("/submissions/%s" % sid)
    CL.print_detail(d, out)
    st = d.get("state")
    return 0 if st == "accepted" else 1 if st in ("rejected", "superseded") else 3
