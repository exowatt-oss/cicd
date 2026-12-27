"""`mbs run` (host) and `mbs record` (inside the linux/amd64 toolchain container).

Host: sync `git archive <head>` into ~/.cache/mbs/src/<slug> (unchanged files keep their mtimes so the warm
`mbs-target-<slug>` volume rebuilds only what changed), `docker run --platform linux/amd64 <template image>
python3 /mbs/mbs.pyz record /mbs/run/record-config.json`, then build the DAG + token from the container's raw
records with the head tree (GitTree), sign with ssh-keygen and write the run dir.
Container: `cargo fetch --locked` (network) → template stages `--offline` under the RUSTC_WRAPPER recorder,
checks concurrently, toolchain digests; writes raw.json for the host."""
import gzip
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time

from mbs import __version__
from mbs import common as C
from mbs import dagutil as D
from mbs import execnode as X
from mbs import testnodes as TN
from mbs import token as T
from mbs import wire

CACHE = os.path.expanduser(os.environ.get("MBS_CACHE", "~/.cache/mbs"))


class RunError(Exception):
    def __init__(self, code, message, exit_code=2):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code


# ------------------------------------------------------------------ host: source sync
def sync_tree(repo, commit, dest):
    """Like a git checkout: only files whose content/mode changed get rewritten (fresh mtime)."""
    os.makedirs(CACHE, exist_ok=True)
    tmp = C.mkdtemp(CACHE, "extract-")
    try:
        C.git_extract(repo, commit, [], tmp)
        new = set()
        for dp, dns, fns in os.walk(tmp):
            for fn in fns:
                new.add(os.path.relpath(os.path.join(dp, fn), tmp))
        old = set()
        if os.path.isdir(dest):
            for dp, dns, fns in os.walk(dest):
                for fn in fns:
                    old.add(os.path.relpath(os.path.join(dp, fn), dest))
        changed = 0
        for rel in sorted(new):
            s, d = os.path.join(tmp, rel), os.path.join(dest, rel)
            if rel in old and not os.path.islink(s) and not os.path.islink(d):
                with open(s, "rb") as a, open(d, "rb") as b:
                    if a.read() == b.read() and (os.stat(s).st_mode & 0o111) == (os.stat(d).st_mode & 0o111):
                        continue
            os.makedirs(os.path.dirname(d), exist_ok=True)
            if os.path.lexists(d):
                os.unlink(d)
            if os.path.islink(s):
                os.symlink(os.readlink(s), d)
            else:
                shutil.copy2(s, d)
                os.utime(d, None)
            changed += 1
        for rel in old - new:
            os.unlink(os.path.join(dest, rel))
            changed += 1
        return changed
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def repo_slug(repo_dir):
    """owner/name from `origin` (github.com URL forms)."""
    url = C.git(repo_dir, "remote", "get-url", "origin").decode().strip()
    tail = url.split("github.com", 1)[-1].lstrip(":/")
    if tail.endswith(".git"):
        tail = tail[:-4]
    parts = tail.split("/")
    if len(parts) < 2:
        raise RunError("bad_token", "cannot derive owner/name from origin %r" % url)
    return parts[-2] + "/" + parts[-1]


def docker_argv(image, slug, src_dir, run_dir, cas_dir, pyz, extra_env=None, name=None, emulated=False, extra=None,
                cmd=None):
    """The exact docker invocation (unit-tested; CONTRACT §15 volumes). Under QEMU user-mode emulation an
    unlimited stack rlimit selects the kernel's bottom-up mmap layout, which keeps guest addresses below
    2^47 (rustc ≥ 1.99 segfaults on aarch64 hosts otherwise: 48-bit host addresses are not canonical x86_64)."""
    vslug = slug.replace("/", "__")
    argv = ["docker", "run", "--rm", "--platform", "linux/amd64", "--network", os.environ.get("MBS_DOCKER_NETWORK",
                                                                                              "bridge"),
            "--name", name or "mbs-run-%s-%d" % (vslug.lower().replace("_", "-")[:40], os.getpid()),
            "-v", "%s:/mbs/src:ro" % src_dir,
            "-v", "mbs-target-%s:/mbs/target" % vslug,
            "-v", "mbs-cargo:/mbs/cargo",
            "-v", "mbs-tools:/mbs/tools",
            "-v", "%s:/mbs/cas" % cas_dir,
            "-v", "%s:/mbs/run" % run_dir,
            "-v", "%s:/mbs/mbs.pyz:ro" % pyz,
            "-e", "MBS_HOST_UID=%d" % os.getuid(), "-e", "MBS_HOST_GID=%d" % os.getgid()]
    if emulated:
        argv += ["--ulimit", "stack=-1:-1"]
    for k, v in sorted((extra_env or {}).items()):
        argv += ["-e", "%s=%s" % (k, v)]
    return argv + list(extra or []) + [image] + list(cmd or ["python3", "/mbs/mbs.pyz", "record",
                                                             "/mbs/run/record-config.json"])


def self_pyz():
    """Path of the running zipapp (or a freshly built one when running from source)."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.isfile(here) and here.endswith(".pyz"):
        return here
    out = os.path.join(CACHE, "mbs-dev.pyz")
    build_pyz(os.path.join(here, "mbs"), out)
    return out


def build_pyz(pkg_dir, out):
    """Zipapp of the mbs package (deterministic member order, no __pycache__)."""
    import zipfile
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    tmp = out + ".tmp%d" % os.getpid()
    with open(tmp, "wb") as f:
        f.write(b"#!/usr/bin/env python3\n")
        with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(zipfile.ZipInfo("__main__.py", (1980, 1, 1, 0, 0, 0)),
                       "import sys\nfrom mbs.cli import main\nsys.exit(main())\n")
            for fn in sorted(os.listdir(pkg_dir)):
                if fn.endswith(".py"):
                    with open(os.path.join(pkg_dir, fn), "rb") as src:
                        z.writestr(zipfile.ZipInfo("mbs/" + fn, (1980, 1, 1, 0, 0, 0)), src.read())
    os.chmod(tmp, 0o755)
    os.replace(tmp, out)
    return out


# ------------------------------------------------------------------ host: DAG + token
def count_kinds(nodes):
    c = {}
    for n in nodes:
        c[n["kind"]] = c.get(n["kind"], 0) + 1
    c["total"] = len(nodes)
    return c


def build_dag(raw, template, template_blob, tree):
    """raw (container output) + head tree -> (all nodes, errors). Pure; unit-tested on PoC records."""
    errors = list(raw.get("errors", []))
    nodes = []
    for rec in raw["records"]:
        n = {k: rec[k] for k in ("kind", "cmd", "cmd_hash", "status") if k in rec}
        if rec["kind"] == "build-run":
            n.update(out_dir=rec["out_dir"], files=rec["files"], stdout=rec["stdout"], name="run:" + rec["out_dir"])
        else:
            n.update(crate=rec["crate"], outputs=rec["outputs"], depinfo=rec["depinfo"],
                     depinfo_path=rec["depinfo_path"], depinfo_files=rec["depinfo_files"], env_deps=rec["env_deps"],
                     build_script_compile=rec["build_script_compile"],
                     name="%s:%s:%s" % (rec["kind"], rec["crate"], D.arg_value(rec["cmd"]["args"], "-C") or ""))
        n["secs_local"] = rec.get("secs")
        n["output"] = D.node_output(n)
        nodes.append(n)
    info = D.workspace_info(tree, template)
    git_ids = D.git_ids_for(tree, template, nodes)
    pin = D.plan_inputs(tree, template)
    res = D.InputResolver(template, info["lock"], git_ids, nodes, pin)
    dig = raw["digests"]
    target = D.host_triple(template)

    def tid(t):
        return dig["toolchain_id"] if t == target else None
    for n in nodes:
        res.fill(n, errors, tid, dig["hosttools"])
        n["key"] = D.node_key(n)
    checks = D.render_checks(template, tree, info)
    for n in checks:
        code, summary, secs = raw["checks"].get(n["name"], (1, "not run", 0))
        n.update(status=code, summary=summary, secs_local=secs)
        if n["kind"] in ("fmt", "verus"):
            n["toolchain"] = dig["toolchain_id"]
        if n["kind"] == "verus":
            n["extra"] = dict(n["extra"], verus=dig.get("verus"))
        n["output"] = D.node_output(n)
        n["key"] = D.node_key(n)
    plan = D.plan_node_skeleton(template, pin, template_blob, [n for n in nodes if n["kind"] == "build-run"])
    plan["toolchain"] = dig["toolchain_id"]
    plan.update(status=0 if all(v == 0 for v in raw["stage_status"].values()) and raw["stage_status"] else 1,
                cmds=sorted({n["cmd_hash"] for n in nodes}))
    plan["output"] = D.node_output(plan)
    plan["key"] = D.node_key(plan)
    return nodes + checks + [plan] + testlist_nodes(raw, template, nodes, errors), errors


def testlist_nodes(raw, template, cargo, errors):
    """One `testlist:<run>` node per template run from the container's listings (raw["testlists"]). The executable
    is re-derived from the DAG exactly as the server does (testnodes.producer) and must be the one cargo reported."""
    if not TN.tests_block(template):
        return []
    dig = raw["digests"]
    st = TN.stage(template)["name"]
    got_all = raw.get("testlists") or {}
    out = []
    for r in TN.runs(template):
        got = got_all.get(r["name"])
        if raw["stage_status"].get(st) != 0 or got is None:
            errors.append("tests: run %s was not listed (stage %s: %s)" % (r["name"], st, raw["stage_status"].get(st)))
            continue
        try:
            n = TN.testlist_skeleton(template, r, cargo, dig["toolchain_id"], dig["hosttools"])
        except TN.TestsError as e:
            errors.append("tests: " + e.message)
            continue
        status, tests, ignored = got.get("status", 1), got.get("tests") or [], got.get("ignored") or []
        if got.get("error"):
            errors.append("tests: run %s: %s" % (r["name"], got["error"]))
            status = status or 1
        elif got.get("exe") != n["cmd"]["exe"] or got.get("exe_sha") != n["inputs"][0]["sha"]:
            errors.append("tests: run %s: cargo's executable %s is not the DAG's %s" % (r["name"], got.get("exe"),
                                                                                    n["cmd"]["exe"]))
            status = status or 1
        TN.finish_testlist(n, status, tests, ignored)
        n["secs_local"] = got.get("secs")
        n["key"] = D.node_key(n)
        out.append(n)
    return out


def test_nodes(template, tree, nodes, digests, results, cached=None):
    """`test:<run>` nodes from the testlist nodes and the repetitions' results ({run: {"reps": [...], "secs"}});
    a run in `cached` (key -> cache record) passed earlier with the very same key. Pure."""
    cargo = [n for n in nodes if n["kind"] in D.CARGO_KINDS]
    tls = {n["name"]: n for n in nodes if n["kind"] == "testlist"}
    out = []
    for r in TN.runs(template):
        tl = tls.get("testlist:" + r["name"])
        if tl is None:
            continue
        t = test_skeleton(template, tree, cargo, tl, r, digests)
        hit = (cached or {}).get(t["key"])
        res = results.get(r["name"]) or {}
        if hit:
            TN.finish_test(t, 0)
            t.update(secs_local=hit.get("secs"), cached=True, reps=hit.get("reps"))
        elif tl["status"] != 0:
            TN.finish_test(t, 1, {"error": "its test list failed (testlist exit %s)" % tl["status"]})
        elif res.get("error"):
            TN.finish_test(t, 1, {"error": res["error"]})
        else:
            status, failure = TN.judge(TN.expected_set(tl, r), res.get("reps") or [])
            TN.finish_test(t, status, failure)
            t["secs_local"] = res.get("secs")
            t["reps"] = [{"exit": x.get("exit"), "secs": x.get("secs"), "ok": len(x.get("ok") or []),
                          "failed": len(x.get("failed") or [])} for x in res.get("reps") or []]
        out.append(t)
    return out


def test_skeleton(template, tree, cargo, tl, r, digests):
    t = TN.test_skeleton(template, r, tree, cargo, tl, digests["toolchain_id"], digests["hosttools"])
    t["key"] = D.node_key(t)
    return t


def release_of(template, nodes, cas):
    ra = template.get("release_artifact")
    rel = None
    for n in (nodes if ra else []):
        if n["kind"] == "rustc" and n.get("crate") == ra["crate"] and \
                "bin" in D.arg_values(n["cmd"]["args"], "--crate-type"):
            for pth, sha in sorted(n["outputs"].items()):
                if pth.startswith(ra["dir"]):
                    size = os.path.getsize(cas.path(sha)) if cas and cas.has(sha) else 0
                    rel = {"path": pth, "sha256": sha, "node": n["key"], "size": size}
    return rel


def make_token(*, slug, pr, ref, head, tree_id, base_ref, base_commit, template, template_blob, digests, nodes,
               release, signer):
    tc = {"toolchain_id": digests["toolchain_id"], "host_toolchain": digests["host_toolchain"],
          "hosttools": digests["hosttools"], "verus": digests.get("verus") if template.get("verus") else None}
    return {"v": "mbs/1", "repo": slug, "pr": pr, "ref": ref, "head": head, "tree": tree_id, "base_ref": base_ref,
            "base_commit": base_commit, "template_blob": template_blob, "pipeline_root": D.pipeline_root(template_blob),
            "platform": "linux/amd64", "toolchain": tc, "dag_root": D.dag_root(nodes),
            "outcome_root": D.outcome_root(nodes), "nodes": len(nodes),
            "all_pass": all(n["status"] == 0 for n in nodes), "release": release, "signer": signer,
            "client": "mbs/%s" % __version__, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "nonce": secrets.token_hex(16)}


def write_run(run_dir, token_bytes, nodes, summary):
    with open(os.path.join(run_dir, "token.json"), "wb") as f:
        f.write(token_bytes)
    with open(os.path.join(run_dir, "nodes.bin"), "wb") as f:
        f.write(wire.pack_nodes(D.pairs_of(nodes)))
    with open(os.path.join(run_dir, "frontier-all.json.gz"), "wb") as f:
        f.write(wire.pack_frontier(sorted(nodes, key=lambda n: n["key"])))
    C.write_json(os.path.join(run_dir, "summary.json"), summary, indent=1)


# ------------------------------------------------------------------ host: pinned tool archives
def github_release_asset(url, token, fetch=None, timeout=900):
    """Bytes of `https://github.com/<o>/<r>/releases/download/<tag>/<name>` through the REST API with a token
    (works for private repos; the token is not sent on to the signed download URL)."""
    import re
    import urllib.parse
    import urllib.request
    m = re.match(r"^https://github\.com/([^/]+)/([^/]+)/releases/download/(.+)/([^/]+)$", url or "")
    if not m:
        raise ValueError("not a GitHub release asset URL: %r" % url)
    owner, name, tag, asset = (urllib.parse.unquote(x) for x in m.groups())
    api = "https://api.github.com/repos/%s/%s" % (owner, name)

    def get(u, accept):
        req = urllib.request.Request(u, headers={"Accept": accept, "User-Agent": "mbs/%s" % __version__,
                                                 "X-GitHub-Api-Version": "2022-11-28"})
        if token:
            req.add_unredirected_header("Authorization", "Bearer %s" % token)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    get = fetch or get
    rel = json.loads(get("%s/releases/tags/%s" % (api, urllib.parse.quote(tag, safe="")), "application/vnd.github+json"))
    ids = [a["id"] for a in rel.get("assets", []) if a.get("name") == asset]
    if not ids:
        raise FileNotFoundError("release %s of %s/%s has no asset %s" % (tag, owner, name, asset))
    return get("%s/releases/assets/%d" % (api, ids[0]), "application/octet-stream")


def stage_verus(template, cas_dir, out=sys.stdout, fetch=None, token_fn=None):
    """Put the template's pinned Verus zip into the local CAS (mounted at /mbs/cas in the recorder) so the
    container needs neither network access to it nor credentials. Sources: the CAS itself; `verus.url` (MBS serves
    template-pinned tools unauthenticated on the internal network); `verus.mirror`, a GitHub release asset fetched
    with `gh auth token`; upstream's release asset for `verus.version` (gone after about a day for rolling
    releases). Every source is sha256-checked. -> CAS path, or None when the template runs no Verus."""
    vz = template.get("verus") or {}
    if not any(c.get("kind") == "verus" for c in template.get("checks", [])) or not vz.get("asset_sha256"):
        return None
    return stage_pinned(vz["asset_sha256"], (vz.get("url"), X.VERUS_URL.format(v=vz.get("version"))), vz.get("mirror"),
                        cas_dir, "toolchain_drift", "the pinned Verus zip", fetch=fetch, token_fn=token_fn)


def stage_pinned(want, urls, mirror, cas_dir, code, what, fetch=None, token_fn=None):
    """A file pinned by sha256 into the local CAS. Sources in order: the CAS itself, each of `urls`, then `mirror`
    (a GitHub release asset, fetched with `gh auth token`); every source is sha256-checked. -> CAS path."""
    cas = C.CAS(cas_dir)
    if cas.has(want):
        if C.sha256_file(cas.path(want)) == want:
            return cas.path(want)
        os.unlink(cas.path(want))   # put_bytes never replaces an existing entry
    tried = []
    for url in dict.fromkeys(u for u in urls if u):
        try:
            data = (fetch or X.http_get)(url)
            if C.sha256_bytes(data) == want:
                cas.put_bytes(data)
                return cas.path(want)
            tried.append("%s: sha256 %s" % (url, C.sha256_bytes(data)[:12]))
        except Exception as e:  # noqa: BLE001 - next source
            tried.append("%s: %s" % (url, str(e)[:160]))
    if mirror:
        try:
            if token_fn is None:
                from mbs import sign
                token_fn = sign.gh_token
            data = github_release_asset(mirror, token_fn())
            if C.sha256_bytes(data) == want:
                cas.put_bytes(data)
                return cas.path(want)
            tried.append("%s: sha256 %s" % (mirror, C.sha256_bytes(data)[:12]))
        except Exception as e:  # noqa: BLE001 - reported below
            tried.append("%s: %s" % (mirror, str(e)[:160]))
    raise RunError(code, "cannot fetch %s %s: %s" % (what, want[:12], "; ".join(tried) or
                                                     "no url/mirror and not in the local CAS %s" % cas.path(want)))


def stage_fixtures(template, cas_dir, dest, fetch=None, token_fn=None):
    """The `tests` block's fixtures, pinned by sha256: staged into the local CAS (like the Verus zip), then copied to
    dest/<name> with their mode (dest is mounted read-only at /mbs/fixtures, so $FIXTURE/<name> is the file)."""
    fx = TN.fixtures(template)
    if not fx:
        return {}
    os.makedirs(dest, exist_ok=True)
    out = {}
    for name, f in sorted(fx.items()):
        p = stage_pinned(f["sha256"], (f.get("url"),), f.get("mirror"), cas_dir, "fixture_unavailable",
                         "fixture %r" % name, fetch=fetch, token_fn=token_fn)
        dst = os.path.join(dest, name)
        if not (os.path.isfile(dst) and C.sha256_file(dst) == f["sha256"]):
            tmp = dst + ".tmp%d" % os.getpid()
            shutil.copyfile(p, tmp)
            os.replace(tmp, dst)
        os.chmod(dst, int(TN.fixture_mode(f), 8))
        out[name] = dst
    return out


# ------------------------------------------------------------------ host: `mbs run`
def run(args, out=sys.stdout):
    from mbs import doctor, sign
    from mbs.tree import GitTree
    t_start = time.time()
    repo = C.git(os.getcwd(), "rev-parse", "--show-toplevel").decode().strip()
    slug = args.repo or repo_slug(repo)
    head = C.git(repo, "rev-parse", (args.commit or "HEAD") + "^{commit}").decode().strip()
    tree_id = C.git(repo, "rev-parse", head + "^{tree}").decode().strip()
    base = args.base or "origin/main"
    base_ref = base.split("/", 1)[1] if base.startswith("origin/") else base
    base_commit = C.git(repo, "rev-parse", base + "^{commit}").decode().strip()
    try:
        template_blob = C.git(repo, "rev-parse", "%s:.mbs/pipeline.json" % base_commit).decode().strip()
    except RuntimeError:
        raise RunError("repo_not_opted_in", "%s has no .mbs/pipeline.json (the base branch must carry the MBS "
                                            "template)" % base)
    template_bytes = C.git(repo, "cat-file", "blob", template_blob)
    if args.template:
        with open(args.template, "rb") as f:  # local testing only: the server re-checks template_blob
            template_bytes = f.read()
        template_blob = C.git_blob_id(template_bytes)
    template = json.loads(template_bytes)
    from mbs import t0 as T0
    T0.validate_template(template)
    emu = doctor.emulation()
    if not emu["ok"]:
        raise RunError("platform_unsupported", "no linux/amd64 execution on this host: " + emu["fix"])
    if emu.get("note"):
        out.write("mbs: %s\n" % emu["note"])
    vslug = slug.replace("/", "__")
    run_dir = os.path.join(CACHE, "runs", vslug, head[:12])
    shutil.rmtree(run_dir, ignore_errors=True)
    os.makedirs(run_dir)
    os.makedirs(os.path.join(CACHE, "cas"), exist_ok=True)
    src_dir = os.path.join(CACHE, "src", vslug)
    t = time.time()
    changed = sync_tree(repo, head, src_dir)
    timings = {"checkout": round(time.time() - t, 2)}
    with open(os.path.join(run_dir, "pipeline.json"), "wb") as f:
        f.write(template_bytes)
    cfg = {"template": "/mbs/run/pipeline.json", "jobs": args.jobs, "clean": bool(args.clean),
           "out": "/mbs/run/raw.json"}
    C.write_json(os.path.join(run_dir, "record-config.json"), cfg)
    t = time.time()
    if stage_verus(template, os.path.join(CACHE, "cas"), out):
        timings["stage_verus"] = round(time.time() - t, 2)
    pyz = args.pyz or self_pyz()
    argv = docker_argv(template["image"], slug, src_dir, run_dir, os.path.join(CACHE, "cas"), pyz,
                       emulated="QEMU" in (emu.get("mode") or ""))
    out.write("mbs: recording %s @ %s in %s (linux/amd64%s)\n" % (slug, head[:12], template["image"].split("@")[0],
                                                                   ", " + emu["mode"] if emu.get("mode") else ""))
    t = time.time()
    with open(os.path.join(run_dir, "docker.log"), "wb") as logf:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                           timeout=args.timeout)
    timings["container"] = round(time.time() - t, 2)
    raw_path = os.path.join(run_dir, "raw.json")
    if p.returncode != 0 or not os.path.exists(raw_path):
        with open(os.path.join(run_dir, "docker.log"), "rb") as f:
            tail = f.read()[-3000:].decode(errors="replace")
        raise RunError("t2_error", "recording container failed (exit %d); log %s\n%s"
                       % (p.returncode, os.path.join(run_dir, "docker.log"), tail), 3)
    raw = C.read_json(raw_path)
    t = time.time()
    tree = GitTree(repo, head)
    nodes, errors = build_dag(raw, template, template_blob, tree)
    if TN.tests_block(template):
        st = TN.stage(template)["name"]
        have = {n["name"] for n in nodes if n["kind"] == "testlist"}
        missing = [r["name"] for r in TN.runs(template) if "testlist:" + r["name"] not in have]
        if raw["stage_status"].get(st) == 0 and missing:
            raise RunError("tests_missing", "the test-build stage passed but run(s) %s have no test executable: %s"
                           % (", ".join(missing), "; ".join(e for e in errors if e.startswith("tests:"))[:1500]))
        t1 = time.time()
        nodes = nodes + run_tests(args, template, tree, nodes, raw["digests"], run_dir, slug, src_dir, pyz,
                                  "QEMU" in (emu.get("mode") or ""), out)
        timings["tests"] = round(time.time() - t1, 2)
        t += timings["tests"]
    cas = C.CAS(os.path.join(CACHE, "cas"))
    release = release_of(template, nodes, cas)
    signer = args.signer or sign.gh_login()
    tok = make_token(slug=slug, pr=args.pr, ref=None if args.pr else (args.ref or None), head=head, tree_id=tree_id,
                     base_ref=base_ref, base_commit=base_commit, template=template, template_blob=template_blob,
                     digests=raw["digests"], nodes=nodes, release=release, signer=signer)
    if tok["pr"] is None and tok["ref"] is None:
        tok["ref"] = None  # submit fills pr/ref; the token is re-built there if needed
    timings["dag"] = round(time.time() - t, 2)
    timings.update(raw.get("timings", {}))
    summary = {"repo": slug, "head": head, "tree": tree_id, "base": base, "base_commit": base_commit,
               "template_blob": template_blob, "changed_files": changed, "errors": errors[:50],
               "n_errors": len(errors), "stage_status": raw["stage_status"], "checks": raw["checks"],
               "timings": timings, "wall": round(time.time() - t_start, 2), "counts": count_kinds(nodes),
               "all_pass": tok["all_pass"], "emulation": emu.get("mode"), "release": release, "digests": raw["digests"],
               "pending_token": tok}
    if TN.tests_block(template):
        summary["tests"] = tests_summary(template, nodes)
    write_run(run_dir, b"", nodes, summary)
    os.unlink(os.path.join(run_dir, "token.json"))
    failing = [n["name"] for n in nodes if n["status"] != 0]
    out.write("mbs: %d nodes (%s) in %.0fs; all_pass=%s%s\n" % (
        len(nodes), ", ".join("%s %d" % kv for kv in sorted(count_kinds(nodes).items()) if kv[0] != "total"),
        time.time() - t_start, tok["all_pass"], "" if not failing else "; failing: " + ", ".join(failing[:5])))
    for n in nodes:
        if n["kind"] == "test" and n["status"] != 0:
            out.write("mbs: %s failed: %s\n" % (n["name"], ", ".join(TN.failing_names(n)[:20]) or "see its logs"))
    if errors:
        out.write("mbs: %d recorder warnings (first: %s)\n" % (len(errors), errors[0]))
    out.write("mbs: run dir %s\n" % run_dir)
    return run_dir, tok, nodes


def tests_summary(template, nodes):
    """Per run: expected count, pass/fail, cached, failing names (summary.json and `mbs run` output)."""
    by = {n["name"]: n for n in nodes if n["kind"] in D.TEST_KINDS}
    out = []
    for r in TN.runs(template):
        tl, t = by.get("testlist:" + r["name"]), by.get("test:" + r["name"])
        out.append({"name": r["name"], "expected": len(TN.expected_set(tl, r)) if tl else None,
                    "listed_status": tl["status"] if tl else None, "status": t["status"] if t else None,
                    "cached": bool(t and t.get("cached")), "secs": t.get("secs_local") if t else None,
                    "failing": TN.failing_names(t)[:50] if t and t["status"] != 0 else []})
    return out


def _test_cache_get(cache_dir, key):
    try:
        rec = C.read_json(os.path.join(cache_dir, key[:2], key + ".json"))
    except (OSError, ValueError):
        return None
    return rec if rec.get("key") == key and rec.get("status") == 0 else None


def _test_cache_put(cache_dir, key, rec):
    try:
        C.write_json(os.path.join(cache_dir, key[:2], key + ".json"), dict(rec, key=key, status=0))
    except OSError:
        pass


def run_tests(args, template, tree, nodes, digests, run_dir, slug, src_dir, pyz, emulated, out):
    """The `tests` block's runs on the host side of `mbs run`: a test node whose key (executable, test list, run
    spec, fixtures, input trees, toolchain) passed before is reused from ~/.cache/mbs/tests (said so); the rest run
    in one more recorder container, with an isolated native PostgreSQL when a run needs it. -> test nodes."""
    cargo = [n for n in nodes if n["kind"] in D.CARGO_KINDS]
    tls = {n["name"]: n for n in nodes if n["kind"] == "testlist"}
    cache_dir = os.path.join(CACHE, "tests")
    use_cache = not getattr(args, "clean", False) and os.environ.get("MBS_TEST_CACHE", "1") != "0"
    cached, todo = {}, []
    for r in TN.runs(template):
        tl = tls.get("testlist:" + r["name"])
        if tl is None or tl["status"] != 0:
            continue
        t = test_skeleton(template, tree, cargo, tl, r, digests)
        hit = _test_cache_get(cache_dir, t["key"]) if use_cache else None
        if hit:
            cached[t["key"]] = hit
            out.write("mbs: test:%s: CACHED pass reused (same key %s = same executable, test list, run spec, "
                      "fixtures and input trees, passed %s); MBS_TEST_CACHE=0 or --clean re-runs it\n"
                      % (r["name"], t["key"][:12], hit.get("at", "earlier")))
        else:
            todo.append((r, tl, t))
    results = run_test_container(template, todo, run_dir, slug, src_dir, pyz, emulated, out,
                                 timeout=getattr(args, "timeout", 7200)) if todo else {}
    tnodes = test_nodes(template, tree, nodes, digests, results, cached)
    for n in tnodes:
        r = next(x for x in TN.runs(template) if "test:" + x["name"] == n["name"])
        exp = len(TN.expected_set(tls["testlist:" + r["name"]], r))
        nr = TN.norm_run(template, r)
        if n["status"] == 0:
            if not n.get("cached"):
                _test_cache_put(cache_dir, n["key"], {"secs": n.get("secs_local"), "reps": n.get("reps"),
                                                      "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            out.write("mbs: %s: %d/%d tests passed x%d%s%s\n" % (
                n["name"], exp, exp, nr["repeat"], " (%d at once)" % nr["concurrency"] if nr["concurrency"] > 1 else "",
                " (cached)" if n.get("cached") else " in %.1fs" % (n.get("secs_local") or 0)))
        else:
            f = n.get("failure") or {}
            out.write("mbs: %s: FAILED (%s of %s repetitions): %s\n" % (
                n["name"], f.get("failed_reps", "?"), f.get("reps", nr["repeat"]),
                ", ".join(TN.failing_names(n)[:20]) or "see test-*.log in the run dir"))
    return tnodes


def run_test_container(template, todo, run_dir, slug, src_dir, pyz, emulated, out, timeout=7200):
    """One recorder container for the runs in `todo` [(run, testlist node, test skeleton)], with the fixtures
    mounted read-only at /mbs/fixtures and, when a run needs it, a native PostgreSQL cluster on the host (stopped and
    deleted afterwards, whatever happens). -> {run: {"reps", "secs"}}."""
    from mbs import services
    need_pg = any("postgres" in TN.norm_run(template, r)["services"] for r, _, _ in todo)
    fx = TN.fixtures(template)
    fx_id = C.H(sorted((n, f["sha256"], TN.fixture_mode(f)) for n, f in fx.items()))[:16]
    fixdir = os.path.join(CACHE, "fixtures", fx_id)
    os.makedirs(fixdir, exist_ok=True)
    if fx:
        stage_fixtures(template, os.path.join(CACHE, "cas"), fixdir)
    cfg = {"template": "/mbs/run/pipeline.json", "out": "/mbs/run/raw-tests.json", "pg": need_pg,
           "runs": [{"name": r["name"], "exe": t["cmd"]["exe"], "sha": t["inputs"][0]["sha"], "cwd": t["cmd"]["cwd"],
                     "bins": [i for i in t["inputs"][1:] if i.get("t") == "file"]}
                    for r, _, t in todo]}
    C.write_json(os.path.join(run_dir, "tests-config.json"), cfg)
    run_env = dict(os.environ)
    raw_path = os.path.join(run_dir, "raw-tests.json")
    if os.path.exists(raw_path):
        os.unlink(raw_path)
    extra = ["-v", "%s:/mbs/fixtures:ro" % fixdir]
    pg = None
    try:
        if need_pg:
            try:
                pg = services.NativePostgres(os.path.join(CACHE, "pg"), out=out)
                url = pg.start()
            except services.ServiceError as e:
                raise RunError(e.code, e.message, e.exit_code)
            out.write("mbs: native PostgreSQL %s for the tests, listening on %s:%d (%s; reached as %s)\n"
                      % (pg.version or "?", pg.ep["listen"], pg.port, pg.ep["how"], pg.ep["host"]))
            # `-e NAME` without a value: docker copies it from this process's environment, so the URL (with
            # the cluster's throwaway password) is never in argv or a file
            run_env["MBS_PG_ADMIN_URL"] = url
            extra += ["-e", "MBS_PG_ADMIN_URL"] + list(pg.ep["docker_args"])
        vslug = slug.replace("/", "__")
        argv = docker_argv(template["image"], slug, src_dir, run_dir, os.path.join(CACHE, "cas"), pyz,
                           name="mbs-test-%s-%d" % (vslug.lower().replace("_", "-")[:40], os.getpid()),
                           emulated=emulated, extra=extra,
                           cmd=["python3", "/mbs/mbs.pyz", "record-tests", "/mbs/run/tests-config.json"])
        out.write("mbs: running test run(s) %s in %s\n" % (", ".join(r["name"] for r, _, _ in todo),
                                                         template["image"].split("@")[0]))
        out.flush()
        with open(os.path.join(run_dir, "docker-tests.log"), "wb") as logf:
            p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT, timeout=timeout,
                               env=run_env)
    finally:
        if pg is not None:
            pg.stop()
    if p.returncode != 0 or not os.path.exists(raw_path):
        with open(os.path.join(run_dir, "docker-tests.log"), "rb") as f:
            tail = f.read()[-3000:].decode(errors="replace")
        raise RunError("t2_error", "test container failed (exit %d); log %s\n%s"
                       % (p.returncode, os.path.join(run_dir, "docker-tests.log"), tail), 3)
    res = C.read_json(raw_path)
    if res.get("infra_error"):
        raise RunError("services_unavailable", res["infra_error"], 3)
    return res.get("runs") or {}


def seal(run_dir, pr=None, ref=None, key=None):
    """Finalise the pending token for pr/ref, sign it, write token.json + token.sig."""
    from mbs import sign
    summary = C.read_json(os.path.join(run_dir, "summary.json"))
    tok = dict(summary["pending_token"], pr=pr, ref=None if pr is not None else ref)
    raw = T.build_token(tok)
    with open(os.path.join(run_dir, "token.json"), "wb") as f:
        f.write(raw)
    sig = sign.sign_file(os.path.join(run_dir, "token.json"), key)
    return raw, sig


# ------------------------------------------------------------------ container: `mbs record CONFIG`
def unit_index(records_dir):
    by_inode, runs, all_recs = {}, {}, []
    for fn in os.listdir(records_dir):
        if not fn.endswith(".json"):
            continue
        rec = C.read_json(os.path.join(records_dir, fn))
        all_recs.append(rec)
        if rec["kind"] == "build-run":
            od = rec["out_dir"]
            if od not in runs or runs[od]["t_end"] < rec["t_end"]:
                runs[od] = rec
        else:
            for ino in rec.get("inodes", []):
                k = (ino[0], ino[1])  # cargo re-stamps rmeta mtimes, so match on (inode, size)
                if k not in by_inode or by_inode[k]["t_end"] < rec["t_end"]:
                    by_inode[k] = rec
    return by_inode, runs, all_recs


def reset_target(target, tooling, clean=False):
    """Empty the warm target when asked to or when its records were made by other tooling: cargo does not
    rebuild fresh units, so their records (e.g. build-script stdout) would otherwise keep the old tooling's form.
    -> True when the target was emptied."""
    stamp = os.path.join(target, ".mbs-tooling")
    try:
        with open(stamp) as f:
            same = f.read().strip() == tooling
    except OSError:
        same = not os.listdir(target) if os.path.isdir(target) else True
    wiped = bool(clean or not same)
    if wiped:
        for x in os.listdir(target):
            p = os.path.join(target, x)
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.unlink(p)
    os.makedirs(target, exist_ok=True)
    with open(stamp, "w") as f:
        f.write(tooling + "\n")
    return wiped


def record_main(cfg_path):
    """In-container recorder entry point."""
    t_start = time.time()
    cfg = C.read_json(cfg_path)
    template = C.read_json(cfg["template"])
    toolchain = X.toolchain_dir(template)
    ws = D.wsjoin(D.SRC_ROOT, template["workspace"])
    target, cargo_home, cas = D.TARGET_ROOT, D.CARGO_ROOT, "/mbs/cas"
    records = os.path.join(target, ".mbs-records")
    if reset_target(target, D.tooling_digest(), cfg.get("clean")):
        sys.stderr.write("mbs: recording from an empty target (--clean, or the warm one was recorded by other tooling)\n")
    # records persist with the warm target: a fresh (not rebuilt) unit is matched to its earlier record by inode
    os.makedirs(records, exist_ok=True)
    X.ensure_components(template)
    wrapper_bin = X.write_wrapper_bin()
    env = X.cargo_env(template, cargo_home, target, ws, records, "record", cfg["template"], toolchain, cas=cas,
                      wrapper_bin=wrapper_bin)
    timings, errors = {}, []
    cargo = os.path.join(toolchain, "bin", "cargo")
    t = time.time()
    fenv = dict(env)
    fenv.pop("RUSTC_WRAPPER", None)
    p = subprocess.run([cargo, "fetch", "--locked"], cwd=ws, env=fenv, stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=1800)
    timings["fetch"] = round(time.time() - t, 2)
    if p.returncode != 0:
        sys.stderr.write(p.stderr.decode(errors="replace")[-3000:])
        errors.append("cargo fetch --locked failed (exit %d)" % p.returncode)
    # checks run concurrently with cargo (inputs are git paths of the synced source)
    check_res = {}
    verus_box = {}

    def run_checks():
        from mbs.tree import DirTree
        dtree = DirTree(D.SRC_ROOT)
        info = D.workspace_info(dtree, template)
        vdir = None
        for n in D.render_checks(template, dtree, info):
            t1 = time.time()
            try:
                if n["kind"] == "verus" and vdir is None:
                    vdir = X.ensure_verus(template, "/mbs/tools")
                    verus_box["dir"] = vdir
                code, summary, text = X.run_check_in(n, D.SRC_ROOT, toolchain, vdir)
                if code != 0:
                    sys.stderr.write("check %s failed:\n%s\n" % (n["name"], text[-2000:]))
            except Exception as e:  # noqa: BLE001 - a check that cannot run is a failing check
                code, summary = 1, "error: %s" % e
            check_res[n["name"]] = (code, summary, round(time.time() - t1, 2))
    th = threading.Thread(target=run_checks)
    th.start()
    filenames, out_dirs, stage_status = [], [], {}
    test_stage = (TN.stage(template) or {}).get("name")
    test_artifacts = []
    for st in D.cargo_stages(template):
        a = list(st["args"])
        a.insert(1, "-j%d" % int(cfg.get("jobs") or os.cpu_count() or 4))
        t = time.time()
        with open("/mbs/run/cargo-%s.log" % st["name"], "wb") as logf:
            p = subprocess.Popen([cargo] + a, cwd=ws, env=env, stdout=subprocess.PIPE, stderr=logf,
                                 stdin=subprocess.DEVNULL)
            for line in p.stdout:
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if m.get("reason") == "compiler-artifact":
                    filenames += m.get("filenames", [])
                    if m.get("executable"):
                        filenames.append(m["executable"])
                        if st["name"] == test_stage and (m.get("profile") or {}).get("test"):
                            test_artifacts.append(m)
                elif m.get("reason") == "build-script-executed":
                    out_dirs.append(m["out_dir"])
            code = p.wait(timeout=7200)
        timings["stage:" + st["name"]] = round(time.time() - t, 2)
        stage_status[st["name"]] = code
        if code != 0:
            break
    th.join(timeout=7200)
    timings["checks"] = {k: v[2] for k, v in check_res.items()}
    rt = C.Roots(TARGET=target, CARGO_HOME=cargo_home, WS=ws, TOOLCHAIN=toolchain)
    by_inode, runs, all_recs = unit_index(records)
    picked = {}
    for fnm in filenames:
        try:
            st_ = os.stat(fnm)
        except FileNotFoundError:
            errors.append("artifact vanished: " + fnm)
            continue
        rec = by_inode.get((st_.st_ino, st_.st_size))
        if rec is None:
            errors.append("no record for artifact " + rt.norm(fnm))
            continue
        picked[rec["cmd_hash"]] = rec
    for od in out_dirs:
        rec = runs.get(rt.norm(od))
        if rec is None:
            errors.append("no record for build-script run " + rt.norm(od))
            continue
        picked[rec["cmd_hash"]] = rec
    for rec in all_recs:
        if rec["status"] != 0 and rec["t_end"] >= t_start:
            picked[rec["cmd_hash"]] = rec
    testlists = {}
    if test_stage and stage_status.get(test_stage) == 0:
        t = time.time()
        testlists = record_testlists(template, test_artifacts, rt)
        timings["testlists"] = round(time.time() - t, 2)
    t = time.time()
    digests = X.template_digests(template, verus_box.get("dir"))
    timings["digests"] = round(time.time() - t, 2)
    timings["container_total"] = round(time.time() - t_start, 2)
    raw = {"records": sorted(picked.values(), key=lambda r: r["cmd_hash"]), "checks": check_res,
           "stage_status": stage_status, "digests": digests, "errors": errors, "timings": timings}
    if test_stage:
        raw["testlists"] = testlists
    C.write_json(cfg["out"], raw)
    uid, gid = int(os.environ.get("MBS_HOST_UID", "-1")), int(os.environ.get("MBS_HOST_GID", "-1"))
    if uid >= 0 and os.geteuid() == 0:
        for root in ("/mbs/cas", "/mbs/run"):
            for dp, dns, fns in os.walk(root):
                os.lchown(dp, uid, gid)
                for x in fns:
                    os.lchown(os.path.join(dp, x), uid, gid)
    return 0


def _artifact_kind(m):
    kinds = (m.get("target") or {}).get("kind") or []
    if "bin" in kinds or "example" in kinds:
        return "bin"
    if "test" in kinds or "bench" in kinds:
        return "test"
    return "lib"


def record_testlists(template, artifacts, rt, runner=None):
    """In the container, after the test-build stage: per template run, the test executable cargo reported
    (compiler-artifact, profile.test, target.name, the package's manifest) and its listing (testnodes.list_tests,
    the same call T2's node-exec makes). -> {run: {exe, exe_sha, status, tests, ignored, secs} | {error}}."""
    from mbs import jail
    from mbs.tree import DirTree
    info = D.workspace_info(DirTree(D.SRC_ROOT), template)
    manifests = {m["name"]: D.wsjoin(D.SRC_ROOT, m["dir"], "Cargo.toml") for m in info["members"]}
    out = {}
    for r in TN.runs(template):
        man = manifests.get(r["package"])
        want = r["target"].replace("-", "_")  # cargo names a lib target by its crate name (dashes -> _)
        cands = {m["executable"]: m for m in artifacts
                 if ((m.get("target") or {}).get("name") or "").replace("-", "_") == want
                 and m.get("manifest_path") == man and (not r.get("kind") or _artifact_kind(m) == r["kind"])}
        if len(cands) != 1:
            out[r["name"]] = {"error": "%d test executables for package %s target %s%s in the test-build stage%s"
                              % (len(cands), r["package"], r["target"],
                                 " (%s)" % r["kind"] if r.get("kind") else "",
                                 "; set the run's kind (lib, bin or test)" if len(cands) > 1 else "")}
            continue
        exe = next(iter(cands))
        t = time.time()
        try:
            status, tests, ignored = TN.list_tests(exe, os.path.dirname(man), TN.list_selection(r),
                                                   runner or jail.run_plain)
            out[r["name"]] = {"exe": rt.norm(exe), "exe_sha": C.sha256_file(exe), "status": status, "tests": tests,
                              "ignored": ignored, "secs": round(time.time() - t, 2)}
        except Exception as e:  # noqa: BLE001 - a listing that cannot run is a failing testlist
            out[r["name"]] = {"error": "listing %s failed: %s" % (rt.norm(exe), str(e)[:300])}
    return out


def run_repetitions(template, r, ent, rt, toolchain, pg_url, logdir="/mbs/run", fixture_dir=TN.FIXTURE_DIR,
                    runner=None):
    """One run's repetitions in the test container (testnodes.run_repetitions, the code T2 runs), after checking
    that the executable on disk is the one the DAG names. -> {"reps", "secs"} | {"reps": [], "error"}."""
    from mbs import jail
    exe, cwd = rt.denorm(ent["exe"]), rt.denorm(ent["cwd"])
    if not os.path.isfile(exe) or C.sha256_file(exe) != ent["sha"]:
        return {"reps": [], "secs": 0.0, "error": "test executable %s is not the one the DAG names (%s); record again"
                % (ent["exe"], ent["sha"][:12])}
    for b in ent.get("bins") or []:
        p = rt.denorm(b["path"])
        if not os.path.isfile(p) or C.sha256_file(p) != b["sha"]:
            return {"reps": [], "secs": 0.0, "error": "binary %s is not the one the DAG names (%s); record again"
                    % (b["path"], b["sha"][:12])}
    return TN.run_repetitions(template, r, exe, cwd, toolchain, pg_url, runner or jail.test_runner_local,
                              fixture_dir=fixture_dir, logdir=logdir)


def record_tests_main(cfg_path):
    """In-container entry of the test phase (`mbs record-tests CONFIG`): run each run's repetitions, write the parsed
    results for the host, which judges them against the testlist (testnodes.judge). PostgreSQL: the URL of the
    host's isolated cluster comes in as $MBS_PG_ADMIN_URL; like T2's node-exec, this trusted process forwards a Unix
    socket to it (mbs.pgsock) and the tests get the socket URL."""
    from mbs import pgsock
    cfg = C.read_json(cfg_path)
    template = C.read_json(cfg["template"])
    toolchain = X.toolchain_dir(template)
    ws = D.wsjoin(D.SRC_ROOT, template["workspace"])
    rt = C.Roots(TARGET=D.TARGET_ROOT, CARGO_HOME=D.CARGO_ROOT, WS=ws, TOOLCHAIN=toolchain)
    res = {"runs": {}}
    fwd = url = None
    if cfg.get("pg"):
        try:
            fwd, url = pgsock.start_for(os.environ.get(pgsock.ADMIN_ENV) or "")
        except pgsock.PgSockError as e:
            res["infra_error"] = ("%s; set MBS_PG_HOST (the address containers use for the host) and/or "
                                  "MBS_PG_LISTEN (where PostgreSQL listens)" % e)
    if not res.get("infra_error"):
        # integration tests may write to CARGO_TARGET_TMPDIR; the tests run as 65534, like in T2
        tmpd = os.path.join(D.TARGET_ROOT, "tmp")
        os.makedirs(tmpd, exist_ok=True)
        if os.geteuid() == 0:
            os.chown(tmpd, TN.NOBODY, TN.NOBODY)
        by = {r["name"]: r for r in TN.runs(template)}
        try:
            for ent in cfg["runs"]:
                sys.stderr.write("mbs: test:%s …\n" % ent["name"])
                res["runs"][ent["name"]] = run_repetitions(template, by[ent["name"]], ent, rt, toolchain, url)
        finally:
            if fwd is not None:
                fwd.stop()
                sys.stderr.write("mbs: postgres via %s: %s\n" % (fwd.path, fwd.stats()))
    for x in res["runs"].values():
        for rep in x.get("reps") or []:
            rep.pop("tail", None)
    C.write_json(cfg["out"], res)
    uid, gid = int(os.environ.get("MBS_HOST_UID", "-1")), int(os.environ.get("MBS_HOST_GID", "-1"))
    if uid >= 0 and os.geteuid() == 0:
        for dp, dns, fns in os.walk("/mbs/run"):
            for x in fns:
                try:
                    os.lchown(os.path.join(dp, x), uid, gid)
                except OSError:
                    pass
    return 0


def digests_main(template_path, verus=False):
    """`mbs template digests`: the §4 toolchain block (+ verus digest), computed in the image."""
    template = C.read_json(template_path)
    vdir = X.ensure_verus(template, "/mbs/tools") if verus and template.get("verus") else None
    d = X.template_digests(template, vdir)
    block = {"toolchain": dict(template.get("toolchain") or {}, toolchain_id=d["toolchain_id"],
                               host_toolchain=d["host_toolchain"], hosttools=d["hosttools"])}
    if vdir:
        block["verus"] = dict(template.get("verus") or {}, digest=d["verus"])
    sys.stdout.write(json.dumps(block, indent=2, sort_keys=True) + "\n")
    return 0


def gz(b):
    return gzip.compress(b, 1, mtime=0)
