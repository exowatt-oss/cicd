"""MBS action recorder (runs inside the linux/amd64 toolchain container).

* RUSTC_WRAPPER for cargo: every rustc / clippy-driver invocation becomes a node record (normalised
  command, scrubbed env, outputs from rustc's --json=artifacts, dep-info).
* Build scripts: after compiling `build_script_build-<h>` the real binary is moved to `<...>.real` and
  replaced by a shim, so every build-script *run* is a node too (scrubbed env, OUT_DIR tree + stdout).
* MBS_MODE=replay (T2 plan node): no compilation; commands are matched against the claimed DAG by
  command hash, placeholder outputs are written and every command hash is logged.

Environment: MBS_MODE record|replay, MBS_TARGET, MBS_CARGO_HOME, MBS_WS, MBS_TOOLCHAIN, MBS_RECORDS,
MBS_POLICY (template path), MBS_CAS (record), MBS_REPLAY_INDEX / MBS_REPLAY_LOG (replay), MBS_PYZ.
"""
import json
import os
import subprocess
import sys
import time

from mbs import common as C
from mbs import dagutil as D
from mbs import tomlmini

E = os.environ


def roots():
    return C.Roots(TARGET=E.get("MBS_TARGET"), CARGO_HOME=E.get("MBS_CARGO_HOME"),
                   WS=E.get("MBS_WS"), TOOLCHAIN=E.get("MBS_TOOLCHAIN"))


_POLICY = None


def policy():
    global _POLICY
    if _POLICY is None:
        _POLICY = C.read_json(E["MBS_POLICY"])
    return _POLICY


def config_env_names(ws):
    p = os.path.join(ws, ".cargo", "config.toml")
    if not os.path.exists(p):
        return set()
    with open(p, "rb") as f:
        return set((tomlmini.loads(f.read().decode()).get("env") or {}).keys())


def rustc_env_from_build_run(out_dir_norm):
    """Names a build script exported with cargo:rustc-env (they reach rustc's env)."""
    names = set()
    if not out_dir_norm:
        return names
    p = os.path.join(E["MBS_RECORDS"], "byout", C.sha256_bytes(out_dir_norm.encode()) + ".json")
    if os.path.exists(p):
        rec = C.read_json(p)
        for line in rec.get("stdout", "").splitlines():
            for pre in ("cargo:rustc-env=", "cargo::rustc-env="):
                if line.startswith(pre) and "=" in line[len(pre):]:
                    names.add(line[len(pre):].split("=", 1)[0])
    return names


def scrub_env(section, tool, rt, extra_names=()):
    pol = policy()[section]
    keep = set(pol["keep"]) | config_env_names(E["MBS_WS"]) | set(extra_names)
    if tool == "clippy-driver":
        keep |= set(pol.get("keep_clippy", []))
    env = {k: v for k, v in E.items()
           if (k in keep or k.startswith(tuple(pol.get("keep_prefixes", [])))) and k not in pol.get("drop", [])}
    for k, v in pol.get("set", {}).items():
        env[k] = rt.denorm(v)
    exec_env = dict(env)
    for k in pol.get("exec_only", []):
        if k in E:
            exec_env[k] = E[k]
    return {k: rt.norm(v) for k, v in env.items()}, exec_env


def arg_value(args, flag):
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1]
    return None


def parse_depinfo(text):
    files, envs = [], {}
    for line in text.splitlines():
        if line.startswith("# env-dep:"):
            kv = line[len("# env-dep:"):]
            k, _, v = kv.partition("=")
            envs[k] = v
        elif ":" in line and not line.startswith("#"):
            tgt, _, deps = line.partition(": ")
            if not deps and line.endswith(":"):
                continue
            toks, cur, esc = [], "", False
            for ch in deps:
                if esc:
                    cur += ch
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == " ":
                    if cur:
                        toks.append(cur)
                    cur = ""
                else:
                    cur += ch
            if cur:
                toks.append(cur)
            files.extend(toks)
    return sorted(set(files)), envs


def cmd_for_rustc(tool, args, rt):
    pol = policy()["rustc"]
    out_dir = arg_value(args, "--out-dir")
    out_env = E.get("OUT_DIR")
    extra = rustc_env_from_build_run(rt.norm(out_env) if out_env else None)
    env_n, exec_env = scrub_env("rustc", tool, rt, extra)
    appended = [rt.denorm(a) for a in pol.get("append_args", [])]
    full = list(args) + appended
    cmd = {"tool": tool, "args": [rt.norm(a) for a in full], "env": env_n, "cwd": rt.norm(os.getcwd())}
    return cmd, full, exec_env, out_dir


def shim_text(real_basename):
    pyz = E.get("MBS_PYZ", "/mbs/mbs.pyz")
    return ("#!/usr/bin/env python3\nimport sys\nsys.path.insert(0, %r)\nfrom mbs import wrapper\n"
            "sys.exit(wrapper.shim_main(%r))\n" % (pyz, real_basename))


def install_shim(link_path):
    real = link_path + ".real"
    os.replace(link_path, real)
    with open(link_path, "w") as f:
        f.write(shim_text(os.path.basename(real)))
    os.chmod(link_path, 0o755)
    return real


_INDEX = None


def replay_lookup(cmd_hash):
    global _INDEX
    if _INDEX is None:
        _INDEX = C.read_json(E["MBS_REPLAY_INDEX"])
    return _INDEX.get(cmd_hash)


def replay_log(kind, cmd_hash, note=""):
    with open(E["MBS_REPLAY_LOG"], "a") as f:
        f.write("%s %s %s\n" % (kind, cmd_hash, note))


def write_placeholder(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb"):
        pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return 2
    mode = E.get("MBS_MODE")
    prog, rest = argv[0], argv[1:]
    tool = "rustc"
    real_argv = argv
    if os.path.basename(prog).startswith("clippy-driver"):
        tool = "clippy-driver"
        args = rest[1:]  # rest[0] is the rustc path cargo hands to the workspace wrapper
    else:
        args = rest
    if mode not in ("record", "replay") or "--crate-name" not in args or "-" in args or \
            any(x == "--print" or x.startswith("--print=") for x in args):
        os.execvp(prog, real_argv)
    rt = roots()
    cmd, full_args, exec_env, out_dir = cmd_for_rustc(tool, args, rt)
    cmd_hash = C.H(cmd)
    crate = arg_value(args, "--crate-name")
    is_bs = crate.startswith("build_script_") and arg_value(args, "--crate-type") == "bin"

    if mode == "replay":
        ent = replay_lookup(cmd_hash)
        if ent is None:
            replay_log("MISSING", cmd_hash, crate)
            sys.stderr.write("mbs-replay: no claimed node for %s cmd %s\n" % (crate, cmd_hash[:12]))
            return 1
        replay_log("OK", cmd_hash, crate)
        for p in ent["outputs"]:
            dst = rt.denorm(p)
            if dst.endswith(".real"):
                dst = dst[:-5]
            write_placeholder(dst)
        if ent.get("depinfo_path"):
            dp = rt.denorm(ent["depinfo_path"])
            os.makedirs(os.path.dirname(dp), exist_ok=True)
            with open(dp, "w") as f:
                f.write(rt.denorm(ent.get("depinfo", "")))
        if is_bs:
            for p in ent["outputs"]:
                if p.endswith(".real"):
                    with open(rt.denorm(p)[:-5], "w") as f:
                        f.write(shim_text(os.path.basename(p)))
                    os.chmod(rt.denorm(p)[:-5], 0o755)
        return 0

    # ---- record
    t0 = time.time()
    exe = [prog] + ([rest[0]] if tool == "clippy-driver" else []) + full_args
    p = subprocess.Popen(exe, env=exec_env, stderr=subprocess.PIPE, close_fds=False)
    artifacts = []
    for line in p.stderr:
        sys.stderr.buffer.write(line)
        sys.stderr.buffer.flush()
        if line.startswith(b'{') and b'"artifact":' in line:
            try:
                artifacts.append(json.loads(line))
            except ValueError:
                pass
    code = p.wait()
    secs = time.time() - t0
    cas = C.CAS(E["MBS_CAS"])
    outputs, stat, depinfo, depinfo_path, inodes = {}, {}, "", None, []
    for a in artifacts:
        path = a["artifact"]
        if not os.path.isabs(path):
            path = os.path.join(os.getcwd(), path)
        if a.get("emit") == "dep-info":
            with open(path) as f:
                depinfo = rt.norm(f.read())
            depinfo_path = rt.norm(path)
            continue
        if not os.path.exists(path):
            continue
        if is_bs and a.get("emit") == "link":
            shim_path = path
            path = install_shim(path)
            sst = os.stat(shim_path)
            inodes.append([sst.st_ino, sst.st_size, sst.st_mtime_ns])
        h = cas.put_file(path)
        st = os.stat(path)
        outputs[rt.norm(path)] = h
        stat[rt.norm(path)] = [st.st_size, st.st_mtime_ns]
        inodes.append([st.st_ino, st.st_size, st.st_mtime_ns])
    files, env_deps = parse_depinfo(depinfo) if depinfo else ([], {})
    rec = {"v": 1, "kind": "clippy" if tool == "clippy-driver" else "rustc", "cmd": cmd, "cmd_hash": cmd_hash,
           "crate": crate, "status": code, "outputs": outputs, "stat": stat, "depinfo": depinfo,
           "depinfo_path": depinfo_path, "depinfo_files": files, "env_deps": env_deps, "secs": round(secs, 3),
           "build_script_compile": is_bs, "inodes": inodes, "t_end": time.time()}
    os.makedirs(E["MBS_RECORDS"], exist_ok=True)
    C.write_json(os.path.join(E["MBS_RECORDS"], cmd_hash + ".json"), rec)
    return code


RELOC_MAX = 4 << 20


def tree_manifest(root, rt=None, cas=None):
    """OUT_DIR manifest. Text files embedding an absolute root (e.g. libz-sys' zlib.pc) are path-normalised
    ("R:" entries: hash and CAS blob are of the normalised text, re-rooted on use)."""
    files = {}
    pats = [v.encode() for v in (rt.m.values() if rt else []) if v]
    for dp, dns, fns in os.walk(root):
        dns.sort()
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            rel = os.path.relpath(p, root)
            x = "+x" if os.access(p, os.X_OK) else ""
            if os.path.islink(p):
                files[rel] = "L:" + rt.norm(os.readlink(p)) if rt else "L:" + os.readlink(p)
                continue
            if pats and os.path.getsize(p) <= RELOC_MAX:
                with open(p, "rb") as f:
                    b = f.read()
                if any(q in b for q in pats):
                    try:
                        t = b.decode("utf-8")
                    except UnicodeDecodeError:
                        t = None
                    if t is not None:
                        nb = rt.norm(t).encode()
                        h = cas.put_bytes(nb) if cas else C.sha256_bytes(nb)
                        files[rel] = "R:" + h + x
                        continue
            h = C.sha256_file(p)
            if cas:
                cas.put_file(p, h)
            files[rel] = h + x
    return files


def build_run_cmd(real, rt):
    env_n, exec_env = scrub_env("build_script", "build-script", rt)
    cmd = {"tool": "build-script", "bin": rt.norm(real), "env": env_n, "cwd": rt.norm(os.getcwd())}
    return cmd, exec_env


def shim_main(real_basename):
    """Runs as `build-script-build` (cargo executes it)."""
    real = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), real_basename)
    rt = roots()
    cmd, exec_env = build_run_cmd(real, rt)
    cmd_hash = C.H(cmd)
    out_dir = E["OUT_DIR"]
    mode = E.get("MBS_MODE")
    if mode == "replay":
        ent = replay_lookup(cmd_hash)
        if ent is None:
            replay_log("MISSING", cmd_hash, "build-run " + rt.norm(out_dir))
            sys.stderr.write("mbs-replay: no claimed build-script run %s\n" % cmd_hash[:12])
            return 1
        replay_log("OK", cmd_hash, "build-run")
        os.makedirs(os.path.join(E["MBS_RECORDS"], "byout"), exist_ok=True)
        C.write_json(os.path.join(E["MBS_RECORDS"], "byout", C.sha256_bytes(rt.norm(out_dir).encode()) + ".json"),
                     {"stdout": ent.get("stdout", "")})
        sys.stdout.write(rt.denorm(ent.get("stdout", "")))
        return 0
    t0 = time.time()
    p = subprocess.run([real], env=exec_env, stdout=subprocess.PIPE)
    sys.stdout.buffer.write(p.stdout)
    sys.stdout.flush()
    cas = C.CAS(E["MBS_CAS"])
    files = tree_manifest(out_dir, rt, cas)
    stdout_n = D.canon_build_stdout(rt.norm(p.stdout.decode(errors="surrogateescape")))
    rec = {"v": 1, "kind": "build-run", "cmd": cmd, "cmd_hash": cmd_hash, "status": p.returncode,
           "out_dir": rt.norm(out_dir), "files": files, "stdout": stdout_n, "secs": round(time.time() - t0, 3),
           "t_end": time.time()}
    os.makedirs(os.path.join(E["MBS_RECORDS"], "byout"), exist_ok=True)
    C.write_json(os.path.join(E["MBS_RECORDS"], cmd_hash + ".json"), rec)
    C.write_json(os.path.join(E["MBS_RECORDS"], "byout", C.sha256_bytes(rec["out_dir"].encode()) + ".json"), rec)
    return p.returncode


if __name__ == "__main__":
    sys.exit(main())
