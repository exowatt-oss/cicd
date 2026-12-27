"""`mbs doctor`: every prerequisite of `mbs run` / `mbs submit`, each with the exact fix. Exit 0 = ready,
2 = something to fix (configuration), 3 = the MBS server is unreachable."""
import os
import platform
import shutil
import subprocess
import sys

from mbs import __version__

BINFMT = "/proc/sys/fs/binfmt_misc/qemu-x86_64"
BINFMT_FIX = "docker run --privileged --rm tonistiigi/binfmt --install amd64"


def _run(argv, timeout=20):
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                           env=dict(os.environ, GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0"))
        return p.returncode, p.stdout.decode(errors="replace").strip(), p.stderr.decode(errors="replace").strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, "", str(e)


def binfmt_state(path=BINFMT):
    """'enabled' | 'disabled' | 'missing'."""
    try:
        with open(path) as f:
            first = f.readline().strip()
    except OSError:
        return "missing"
    return "enabled" if first == "enabled" else "disabled"


def emulation(system=None, machine=None, binfmt_path=BINFMT):
    """How this host executes linux/amd64 containers (CONTRACT §14)."""
    system = system or platform.system()
    machine = (machine or platform.machine()).lower()
    if machine in ("x86_64", "amd64"):
        return {"ok": True, "mode": "native", "note": ""}
    if system == "Darwin":
        return {"ok": True, "mode": "emulated: Rosetta",
                "note": "emulated: Rosetta (Docker Desktop/OrbStack must have Rosetta for x86_64/amd64 enabled)"}
    if system == "Linux" and machine in ("aarch64", "arm64"):
        st = binfmt_state(binfmt_path)
        if st == "enabled":
            return {"ok": True, "mode": "emulated: QEMU", "note": "emulated: QEMU ≈ 5–10× slower than native"}
        return {"ok": False, "mode": None, "note": "",
                "fix": "amd64 binfmt is %s; install it once: %s" % (st, BINFMT_FIX)}
    return {"ok": False, "mode": None, "note": "", "fix": "unsupported host %s/%s: record on x86_64 Linux or an "
                                                          "Apple Silicon Mac with Docker" % (system, machine)}


def checks(client=None, skip_server=False):
    """-> list of (name, ok, detail, fix, severity) ; severity 2 = config, 3 = infra."""
    from mbs import sign
    from mbs import client as CL
    from mbs import dagutil as D
    out = []
    py = sys.version_info
    out.append(("python", py >= (3, 9), "%d.%d.%d" % py[:3], "install Python ≥ 3.9", 2))
    if shutil.which("docker"):
        code, so, se = _run(["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"], 30)
        out.append(("docker", code == 0, so or se[-200:], "start Docker (Docker Desktop / OrbStack / dockerd) and "
                                                          "make sure your user can run `docker version`", 2))
    else:
        out.append(("docker", False, "not installed", "install Docker Desktop, OrbStack or docker-ce", 2))
    emu = emulation()
    out.append(("amd64", emu["ok"], emu.get("mode") or "missing", emu.get("fix", ""), 2))
    login = None
    try:
        tok = sign.gh_token()
        login = sign.gh_login()
        out.append(("github", True, "logged in as %s" % login, "", 2))
    except sign.SignError as e:
        tok = None
        out.append(("github", False, str(e), "gh auth login", 2))
    pub = None
    try:
        pub = sign.public_key()
        ok, why = sign.key_type_ok(pub)
        out.append(("signing key", ok, "%s %s (%s)" % (pub.split()[0], sign.fingerprint(pub), sign.key_path()),
                    why or "", 2))
    except sign.SignError as e:
        out.append(("signing key", False, str(e), "ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519", 2))
    if skip_server:
        return out
    cl = client or CL.Client(token=tok)
    try:
        ver = cl.get("/version", auth=False)
        same = ver.get("tooling_digest") == D.tooling_digest()
        out.append(("server", same, "%s protocol %s, server mbs %s, this mbs %s" % (
            cl.url, ver.get("protocol"), ver.get("version"), __version__),
            "mbs self-update", 2))
    except CL.ApiError as e:
        out.append(("server", False, "%s: %s" % (cl.url, e.message), "check MBS_URL and your network/VPN", 3))
        return out
    if pub and tok and login:
        fp = sign.fingerprint(pub)
        try:
            keys = cl.get("/keys?login=%s" % login)
            items = keys.get("keys", keys) if isinstance(keys, dict) else keys
            reg = any(k.get("fingerprint") == fp for k in items or [])
            out.append(("key registered", reg, "%s %s" % (fp, "registered" if reg else "not registered for %s" % login),
                        "mbs keys register", 2))
        except CL.ApiError as e:
            out.append(("key registered", False, e.message, "mbs keys register", 2 if e.status else 3))
    return out


def main(client=None, out=sys.stdout, skip_server=False):
    res = checks(client, skip_server=skip_server)
    worst = 0
    for name, ok, detail, fix, sev in res:
        out.write("%s %-15s %s\n" % ("ok  " if ok else "FAIL", name, detail))
        if not ok:
            if fix:
                out.write("     fix: %s\n" % fix)
            worst = max(worst, sev)
    out.write("mbs doctor: %s\n" % ("ready" if worst == 0 else "fix the items above"))
    return worst
