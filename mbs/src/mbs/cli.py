"""`mbs` — MBS (Merkle Build Service) command line (CONTRACT §15).
Exit codes: 0 ok · 1 rejected/failed · 2 usage/config · 3 infrastructure. Nothing here prompts."""
import argparse
import json
import os
import subprocess
import sys

from mbs import __version__

GH_ENV = dict(os.environ, GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0")


def _gh(args, timeout=30):
    p = subprocess.run(["gh"] + args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, env=GH_ENV)
    return p.returncode, p.stdout.decode(errors="replace").strip(), p.stderr.decode(errors="replace").strip()


def current_pr():
    code, so, se = _gh(["pr", "view", "--json", "number", "--jq", ".number"])
    if code != 0 or not so.isdigit():
        raise SystemExit("mbs: no PR for the current branch (%s); pass the PR number" % (se or so)[-200:])
    return int(so)


def pr_labels(n):
    code, so, se = _gh(["pr", "view", str(n), "--json", "labels", "--jq", "[.labels[].name]"])
    if code != 0:
        raise SystemExit("mbs: gh pr view %s failed: %s" % (n, se[-200:]))
    return json.loads(so or "[]")


def default_run_dir(commit="HEAD"):
    from mbs import common as C
    from mbs import record
    repo = C.git(os.getcwd(), "rev-parse", "--show-toplevel").decode().strip()
    head = C.git(repo, "rev-parse", commit + "^{commit}").decode().strip()
    return os.path.join(record.CACHE, "runs", record.repo_slug(repo).replace("/", "__"), head[:12])


# ------------------------------------------------------------------ commands
def cmd_version(a):
    from mbs import dagutil as D
    print("mbs %s (protocol mbs/1, tooling %s)" % (__version__, D.tooling_digest()[:16]))
    return 0


def cmd_doctor(a):
    from mbs import doctor
    return doctor.main(skip_server=a.offline)


def cmd_run(a):
    from mbs import record
    try:
        record.run(a)
    except record.RunError as e:
        sys.stderr.write("mbs run: %s: %s\n" % (e.code, e.message))
        return e.exit_code
    return 0


def cmd_submit(a):
    from mbs import client as CL
    from mbs import sign
    pr, ref = a.pr, a.ref
    if pr is None and ref is None:
        pr = current_pr()
    if pr is not None:
        labels = pr_labels(pr)
        if "mbs" not in labels:
            sys.stderr.write("mbs: PR #%s is not opted in (pr_not_opted_in). Opt in with:\n    mbs pr optin %s\n"
                             % (pr, pr))
            return 2
    run_dir = a.run or default_run_dir()
    if not os.path.exists(os.path.join(run_dir, "summary.json")):
        sys.stderr.write("mbs: no recorded run at %s — run `mbs run` first\n" % run_dir)
        return 2
    try:
        return CL.submit(run_dir, pr=pr, ref=ref, wait=a.wait, timeout=a.timeout)
    except CL.ApiError as e:
        sys.stderr.write("mbs submit: %s: %s\n" % (e.code, e.message))
        return e.exit_code
    except sign.SignError as e:
        sys.stderr.write("mbs submit: %s\n" % e)
        return 2


def cmd_status(a):
    from mbs import client as CL
    cl = CL.Client()
    try:
        if a.id:
            CL.print_detail(cl.get("/submissions/%s" % a.id))
            return 0
        pr = a.pr if a.pr is not None else current_pr()
        from mbs import common as C
        from mbs import record
        repo = record.repo_slug(C.git(os.getcwd(), "rev-parse", "--show-toplevel").decode().strip())
        items = cl.get("/submissions?repo=%s&pr=%s&limit=5" % (repo, pr))
        items = items.get("items", items) if isinstance(items, dict) else items
        if not items:
            print("mbs: no submissions for %s PR #%s" % (repo, pr))
            return 0
        CL.print_detail(cl.get("/submissions/%s" % items[0]["id"]))
        for s in items[1:]:
            print("     older: %s %s head %s" % (s["id"], s.get("state"), (s.get("head") or "")[:12]))
        return 0
    except CL.ApiError as e:
        sys.stderr.write("mbs status: %s: %s\n" % (e.code, e.message))
        return e.exit_code


def cmd_pr(a):
    n = a.number or current_pr()
    flag = "--add-label" if a.action == "optin" else "--remove-label"
    code, so, se = _gh(["pr", "edit", str(n), flag, "mbs"], 60)
    if code != 0:
        sys.stderr.write("mbs: gh pr edit failed: %s\n" % se[-300:])
        return 2
    print("mbs: PR #%d %s (label `mbs` %s)" % (n, "opted in" if a.action == "optin" else
                                               "opted out — the next push runs normal CI",
                                               "added" if a.action == "optin" else "removed"))
    return 0


def _here_slug():
    from mbs import common as C
    from mbs import record
    try:
        return record.repo_slug(C.git(os.getcwd(), "rev-parse", "--show-toplevel").decode().strip())
    except Exception:  # noqa: BLE001 - not a GitHub checkout
        return None


def _repo_line(r):
    tpl = {True: "template on %s" % r.get("base_branch", "main"), False: "NO .mbs/pipeline.json on %s"
           % r.get("base_branch", "main")}.get(r.get("has_template"), "template unknown")
    st = r.get("stats") or {}
    return "%-34s %-8s %-25s artifact deploy %-3s %s/%s accepted (30 d)  by %s" % (
        r["repo"], "enabled" if r.get("enabled") else "disabled", tpl, "on" if r.get("artifact_deploy") else "off",
        st.get("accepted_30d", 0), st.get("submissions_30d", 0), r.get("updated_by") or "-")


def cmd_repo(a):
    """List opted-in repos, or opt one in/out (cicd admins; same call as the MBS page's Repositories tab)."""
    from mbs import client as CL
    cl = CL.Client()
    try:
        items = cl.get("/repos")
        items = items.get("items", items) if isinstance(items, dict) else items
        if a.action == "list":
            if a.json:
                print(json.dumps(items, indent=1, sort_keys=True))
                return 0
            if not items:
                print("mbs: no repo has been opted in yet (`mbs repo enable OWNER/NAME`)")
            for r in items:
                print(_repo_line(r))
            return 0
        slug = a.repo or _here_slug()
        if not slug or slug.count("/") != 1:
            sys.stderr.write("mbs repo: pass OWNER/NAME (or run it inside the repo's checkout)\n")
            return 2
        cur = next((r for r in items if r["repo"].lower() == slug.lower()), None)
        if a.action == "disable" and cur is None:
            print("mbs: %s is not opted in; nothing to do" % slug)
            return 0
        body = {"enabled": a.action == "enable",
                "base_branch": a.base or (cur or {}).get("base_branch") or "main",
                "artifact_deploy": (a.artifact_deploy if a.artifact_deploy is not None
                                    else bool((cur or {}).get("artifact_deploy")))}
        r = cl.put("/repos/%s" % slug, body)
    except CL.ApiError as e:
        sys.stderr.write("mbs repo: %s: %s\n" % (e.code, e.message))
        return e.exit_code
    if a.json:
        print(json.dumps(r, indent=1, sort_keys=True))
        return 0
    print("mbs: %s %s" % (r["repo"], "opted in" if r.get("enabled") else
                          "opted out — submissions are refused (repo_not_opted_in); labelled PRs need normal CI"))
    print("     " + _repo_line(r))
    if r.get("enabled") and r.get("has_template") is False:
        print("mbs: note: %s has no .mbs/pipeline.json yet; submissions stay repo_not_opted_in until the "
              "template is merged there" % r.get("base_branch", "main"))
    return 0


def cmd_proof(a):
    from mbs import client as CL
    from mbs import common as C
    cl = CL.Client()
    try:
        if a.key:
            p = cl.get("/log/proof?keys=%s" % a.key, auth=False)
            known = {i: C.leaf_hash(C.kv_leaf(k, o)) for i, (k, o) in zip(p["indices"], p["leaves"])}
            ok = C.verify_multiproof(p["root"], p["size"], known, p["proof"])
            print("mbs: key %s %s in the ledger (size %d, root %s)" % (a.key[:12], "PROVEN" if ok else "NOT proven",
                                                                         p["size"], p["root"][:16]))
            return 0 if ok else 1
        d = cl.get("/submissions/%s" % a.submission)
        sth = d.get("sth") or {}
        cur = cl.get("/log", auth=False)
        if not sth:
            print("mbs: submission %s has no STH (state %s)" % (a.submission, d.get("state")))
            return 1
        c = cl.get("/log/consistency?first=%d&second=%d" % (sth["size"], cur["size"]), auth=False)
        ok = C.verify_consistency(sth["size"], cur["size"], sth["root"], cur["root"], c.get("proof", []))
        print("mbs: STH at acceptance (size %d) is %s with the current log (size %d)"
              % (sth["size"], "CONSISTENT" if ok else "INCONSISTENT", cur["size"]))
        return 0 if ok else 1
    except CL.ApiError as e:
        sys.stderr.write("mbs proof: %s: %s\n" % (e.code, e.message))
        return e.exit_code


def cmd_log(a):
    from mbs import client as CL
    try:
        s = CL.Client().get("/log", auth=False)
    except CL.ApiError as e:
        sys.stderr.write("mbs log: %s: %s\n" % (e.code, e.message))
        return e.exit_code
    print(json.dumps(s, indent=1, sort_keys=True))
    return 0


def cmd_skill(a):
    from mbs import client as CL
    try:
        s = CL.Client().get("/skill")
    except CL.ApiError as e:
        sys.stderr.write("mbs skill: %s: %s\n" % (e.code, e.message))
        return e.exit_code
    sys.stdout.write(s["setup_prompt"] if a.prompt else s["skill_md"])
    return 0


def cmd_keys(a):
    from mbs import client as CL
    from mbs import sign
    cl = CL.Client()
    try:
        if a.action == "register":
            pub = sign.public_key(a.key)
            ok, why = sign.key_type_ok(pub)
            if not ok:
                sys.stderr.write("mbs keys: %s\n" % why)
                return 2
            r = cl.post("/keys", {"key": pub, "title": a.title or "mbs %s" % os.uname().nodename})
            print("mbs: registered %s for %s (id %s)" % (r.get("fingerprint", sign.fingerprint(pub)),
                                                         r.get("login", "you"), r.get("id")))
            return 0
        if a.action == "list":
            r = cl.get("/keys" + ("?login=%s" % a.login if a.login else ""))
            items = r.get("keys", r) if isinstance(r, dict) else r
            for k in items:
                print("%-8s %-8s %s %s" % (k.get("id", "-"), k.get("source", "?"), k.get("fingerprint"),
                                           k.get("title", "")))
            return 0
        cl.delete("/keys/%s" % a.id)
        print("mbs: key %s revoked" % a.id)
        return 0
    except (CL.ApiError, sign.SignError) as e:
        sys.stderr.write("mbs keys: %s\n" % getattr(e, "message", e))
        return getattr(e, "exit_code", 2)


def cmd_template(a):
    from mbs import record
    return record.digests_main(a.file, verus=a.verus)


def cmd_self_update(a):
    import hashlib
    from mbs import client as CL
    me = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isfile(me):
        sys.stderr.write("mbs self-update: running from source (%s); update the checkout instead\n" % me)
        return 2
    try:
        body, headers = CL.Client().get("/cli/mbs.pyz", raw=True, timeout=120)
    except CL.ApiError as e:
        sys.stderr.write("mbs self-update: %s: %s\n" % (e.code, e.message))
        return e.exit_code
    want = {k.lower(): v for k, v in headers.items()}.get("x-mbs-sha256")
    if want and hashlib.sha256(body).hexdigest() != want:
        sys.stderr.write("mbs self-update: download does not match X-MBS-SHA256\n")
        return 3
    tmp = me + ".new"
    with open(tmp, "wb") as f:
        f.write(body)
    os.chmod(tmp, 0o755)
    os.replace(tmp, me)
    print("mbs: updated %s (%s)" % (me, hashlib.sha256(body).hexdigest()[:12]))
    return 0


def cmd_setup(a):
    from mbs import onboard
    return onboard.setup(update=not a.no_update, key=a.key, generate=not a.no_keygen, argv=a.argv_rest)


def cmd_watch(a):
    from mbs import onboard
    return onboard.watch(a)


def cmd_gc(a):
    from mbs import cachegc, record
    if a.keep < 1:
        sys.stderr.write("mbs gc: --keep must be at least 1\n")
        return 2
    cachegc.gc(record.CACHE, keep=a.keep, dry_run=a.dry_run)
    return 0


def cmd_record(a):
    from mbs import record
    return record.record_main(a.config)


def cmd_record_tests(a):
    from mbs import record
    return record.record_tests_main(a.config)


def cmd_node_exec(a):
    from mbs import execnode
    return execnode.main([a.file])


def cmd_jail_probe(a):
    from mbs import jail
    r = jail.probe()
    print(json.dumps(r, sort_keys=True))
    return 0 if r.get("ok") else 1


# ------------------------------------------------------------------ parser
def parser():
    ap = argparse.ArgumentParser(prog="mbs", description="MBS (Merkle Build Service): record builds locally, "
                                                         "verify them in cicd. New here? Run `mbs setup`.")
    sp = ap.add_subparsers(dest="cmd", metavar="<command>")
    s = sp.add_parser("setup", help="get ready: checks, key, registration, repo (safe to re-run)")
    s.add_argument("--key", help="signing key path (default MBS_SIGNING_KEY or ~/.ssh/id_ed25519)")
    s.add_argument("--no-keygen", action="store_true", help="never create a key when none exists")
    s.add_argument("--no-update", action="store_true", help="do not self-update when the server's tooling differs")
    s.set_defaults(fn=cmd_setup)
    s = sp.add_parser("version", help="print the CLI version and tooling digest")
    s.set_defaults(fn=cmd_version)
    s = sp.add_parser("doctor", help="check Docker, amd64, GitHub login, signing key and the server")
    s.add_argument("--offline", action="store_true", help="skip the server/key-registration checks")
    s.set_defaults(fn=cmd_doctor)
    s = sp.add_parser("run", help="record the build of HEAD in the pinned container and sign it")
    s.add_argument("--commit", default="HEAD")
    s.add_argument("--base", default=None, help="base branch ref (default origin/main)")
    s.add_argument("--jobs", type=int, default=0)
    s.add_argument("--clean", action="store_true")
    s.add_argument("--timeout", type=int, default=7200)
    s.add_argument("--repo", help="owner/name (default: from origin)")
    s.add_argument("--template", help=argparse.SUPPRESS)
    s.add_argument("--pyz", help=argparse.SUPPRESS)
    s.add_argument("--signer", help=argparse.SUPPRESS)
    s.add_argument("--pr", type=int, help=argparse.SUPPRESS)
    s.add_argument("--ref", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_run)
    s = sp.add_parser("submit", help="submit the recorded run for verification (waits for the verdict)")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--pr", type=int)
    g.add_argument("--ref")
    s.add_argument("--run", help="run dir (default: the run of HEAD)")
    s.add_argument("--wait", dest="wait", action="store_true", default=True)
    s.add_argument("--no-wait", dest="wait", action="store_false")
    s.add_argument("--timeout", type=int, default=1800)
    s.set_defaults(fn=cmd_submit)
    s = sp.add_parser("status", help="show the latest submission for this PR (or one id)")
    s.add_argument("id", nargs="?")
    s.add_argument("--pr", type=int)
    s.set_defaults(fn=cmd_status)
    s = sp.add_parser("watch", help="follow a submission live until its verdict")
    s.add_argument("id", nargs="?", help="submission id (default: latest for this PR, else your latest)")
    s.add_argument("--pr", type=int)
    s.add_argument("--interval", type=float, default=3.0, help="seconds between polls (default 3)")
    s.add_argument("--timeout", type=int, default=3600)
    s.add_argument("--once", action="store_true", help="print the current state once and exit")
    s.set_defaults(fn=cmd_watch)
    s = sp.add_parser("pr", help="opt the current PR in or out (label `mbs`)")
    s.add_argument("action", choices=["optin", "optout"])
    s.add_argument("number", nargs="?", type=int)
    s.set_defaults(fn=cmd_pr)
    s = sp.add_parser("repo", help="list opted-in repos, or opt a repo in/out (cicd admins)",
                      description="Opt a repository in to MBS (or out), or list the opted-in ones. Changing a repo "
                                  "needs a cicd admin (your `gh auth token`: ROADRUNNER_ADMIN_LOGINS, an org owner "
                                  "or ROADRUNNER_ADMIN_TEAM); anyone can list. Without OWNER/NAME it uses the "
                                  "current checkout. Exit: 0 ok · 2 usage / needs_admin · 3 MBS unreachable.")
    s.add_argument("action", choices=["list", "enable", "disable"])
    s.add_argument("repo", nargs="?", help="OWNER/NAME (default: this checkout's origin)")
    s.add_argument("--base", help="base branch that carries .mbs/pipeline.json (default: unchanged, else main)")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--artifact-deploy", dest="artifact_deploy", action="store_true", default=None,
                   help="serve the verified release binary to the deploy")
    g.add_argument("--no-artifact-deploy", dest="artifact_deploy", action="store_false")
    s.add_argument("--json", action="store_true", help="print the API result as JSON")
    s.set_defaults(fn=cmd_repo)

    s = sp.add_parser("proof", help="verify a ledger inclusion or consistency proof locally")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--submission")
    g.add_argument("--key")
    s.set_defaults(fn=cmd_proof)
    s = sp.add_parser("log", help="print the current signed tree head")
    s.set_defaults(fn=cmd_log)
    s = sp.add_parser("skill", help="print the /use-mbs agent skill (or --prompt)")
    s.add_argument("--prompt", action="store_true")
    s.set_defaults(fn=cmd_skill)
    s = sp.add_parser("keys", help="register, list or revoke signing keys")
    ks = s.add_subparsers(dest="action")
    k = ks.add_parser("register")
    k.add_argument("--key", help="private or .pub key path (default MBS_SIGNING_KEY or ~/.ssh/id_ed25519)")
    k.add_argument("--title")
    k = ks.add_parser("list")
    k.add_argument("--login")
    k = ks.add_parser("revoke")
    k.add_argument("id")
    s.set_defaults(fn=cmd_keys)
    s = sp.add_parser("template", help="pipeline template tools (digests)")
    ts = s.add_subparsers(dest="action")
    t = ts.add_parser("digests")
    t.add_argument("file", nargs="?", default="/mbs/run/pipeline.json")
    t.add_argument("--verus", action="store_true", help="also download the pinned Verus zip and digest it")
    s.set_defaults(fn=cmd_template)
    s = sp.add_parser("gc", help="trim ~/.cache/mbs: keep the newest runs per repo and the blobs they use")
    s.add_argument("--keep", type=int, default=2, help="recorded runs to keep per repo (default 2)")
    s.add_argument("--dry-run", action="store_true", help="only report what would be deleted")
    s.set_defaults(fn=cmd_gc)
    s = sp.add_parser("self-update", help="replace this CLI with the server's current build")
    s.set_defaults(fn=cmd_self_update)
    s = sp.add_parser("record", help=argparse.SUPPRESS)
    s.add_argument("config")
    s.set_defaults(fn=cmd_record)
    s = sp.add_parser("record-tests", help=argparse.SUPPRESS)
    s.add_argument("config")
    s.set_defaults(fn=cmd_record_tests)
    s = sp.add_parser("node-exec", help=argparse.SUPPRESS)
    s.add_argument("file")
    s.set_defaults(fn=cmd_node_exec)
    s = sp.add_parser("jail-probe", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_jail_probe)
    # internal commands (run inside the container) stay out of `mbs -h`
    sp._choices_actions = [c for c in sp._choices_actions if c.help != argparse.SUPPRESS]
    return ap


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["wrapper"]:
        from mbs import wrapper
        return wrapper.main(argv[1:])
    ap = parser()
    a = ap.parse_args(argv)
    a.argv_rest = argv[1:] if argv[:1] == ["setup"] else []
    if not getattr(a, "fn", None) or (a.cmd in ("keys", "template") and not a.action):
        ap.print_help(sys.stderr)
        return 2
    try:
        return a.fn(a)
    except KeyboardInterrupt:
        return 3
    except subprocess.TimeoutExpired as e:
        sys.stderr.write("mbs: timed out: %s\n" % (e.cmd if isinstance(e.cmd, str) else " ".join(e.cmd)[:200]))
        return 3
    except subprocess.CalledProcessError as e:
        err = e.stderr or b""
        err = err.decode(errors="replace") if isinstance(err, bytes) else err
        sys.stderr.write("mbs: command failed (%d): %s\n%s\n" % (e.returncode, " ".join(map(str, e.cmd))[:200],
                                                                 err[-500:]))
        return 2
