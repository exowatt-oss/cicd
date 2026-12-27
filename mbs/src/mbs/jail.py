"""T2 jail (CONTRACT §8.4 / DECISIONS D2): untrusted node commands run with no network, uid/gid 65534,
no capabilities, no_new_privs, a clean environment, fresh pid/ipc/uts/mount namespaces and a wall timeout.
The caller (trusted node-exec) runs as root inside a cap-granted per-node container.

`loopback=True` (test nodes only): the fresh network namespace gets its loopback interface up before privileges
are dropped, so tests can talk to their own servers on 127.0.0.1; it still has no other interface, so nothing
outside the jail is reachable over the network (PostgreSQL comes in through a Unix socket, see mbs.pgsock)."""
import os
import resource
import shutil
import signal
import subprocess
import sys

NOBODY = 65534
NOFILE = 4096
TIMEOUT_EXITS = (124, 137)
# the jail chain (unshare, setpriv, timeout) runs with this environment only; `env -i` then sets the command's own
CHAIN_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
# root inside the new network namespace: SIOCGIFFLAGS / SIOCSIFFLAGS(IFF_UP) on "lo", then exec the rest of argv
LO_UP = ("import fcntl,os,socket,struct,sys\n"
         "s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\n"
         "f=struct.unpack('16sH',fcntl.ioctl(s,0x8913,struct.pack('16sH22x',b'lo',0))[:18])[1]\n"
         "fcntl.ioctl(s,0x8914,struct.pack('16sH22x',b'lo',f|1))\n"
         "s.close()\n"
         "os.execv(sys.argv[1],sys.argv[1:])\n")


class JailUnavailable(RuntimeError):
    pass


def _tool(name):
    p = shutil.which(name, path="/usr/bin:/bin:/usr/sbin:/sbin")
    if not p:
        raise JailUnavailable("jail tool %s not found (util-linux/coreutils)" % name)
    return p


def _python():
    if sys.executable and os.path.isabs(sys.executable) and os.path.exists(sys.executable):
        return sys.executable
    return _tool("python3")


def drop_argv():
    """setpriv prefix: uid/gid 65534, no groups, no capabilities, no_new_privs."""
    return [_tool("setpriv"), "--reuid=%d" % NOBODY, "--regid=%d" % NOBODY, "--clear-groups", "--inh-caps=-all",
            "--bounding-set=-all", "--no-new-privs", "--"]


def jail_argv(argv, env, timeout, loopback=False):
    lo = [_python(), "-c", LO_UP] if loopback else []
    return ([_tool("unshare"), "--net", "--pid", "--ipc", "--uts", "--fork", "--mount-proc", "--kill-child", "--"] +
            lo + drop_argv() +
            [_tool("timeout"), "-k", "10", str(int(timeout)), _tool("env"), "-i"] +
            ["%s=%s" % (k, v) for k, v in sorted(env.items())] + list(argv))


def _limits():
    resource.setrlimit(resource.RLIMIT_NOFILE, (NOFILE, NOFILE))
    os.setsid()


def run_jailed(argv, cwd, env, timeout, merge=False, loopback=False):
    """-> (exit code, stdout bytes, stderr bytes). Exit 124/137 = timeout."""
    if os.geteuid() != 0:
        raise JailUnavailable("the T2 jail must be entered as root (node-exec runs as root in its container)")
    cmd = jail_argv(argv, env, timeout, loopback=loopback)
    p = subprocess.run(cmd, cwd=cwd, env=dict(CHAIN_ENV), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT if merge else subprocess.PIPE, preexec_fn=_limits,
                       timeout=timeout + 60)
    return p.returncode, p.stdout, (p.stderr or b"")


def run_plain(argv, cwd, env, timeout, merge=False):
    """Unjailed runner (recorder / tests): same interface."""
    p = subprocess.run(list(argv), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT if merge else subprocess.PIPE, timeout=timeout)
    return p.returncode, p.stdout, (p.stderr or b"")


# ------------------------------------------------------------------ test-run runners: (argv, cwd, env, timeout)
#                                                                    -> (exit, stdout, stderr, timed_out)
def test_runner_jailed(argv, cwd, env, timeout):
    """T2 (`node-exec`, root in the node container): the jail with loopback up. The pid namespace dies with its
    first process, so a timeout takes every server the tests started with it."""
    try:
        code, out, err = run_jailed(argv, cwd, env, timeout, loopback=True)
    except subprocess.TimeoutExpired as e:
        return -1, e.stdout or b"", e.stderr or b"", True
    return code, out, err, code in TIMEOUT_EXITS


def test_runner_local(argv, cwd, env, timeout):
    """Recorder (`mbs record-tests` in the test container): no namespaces (a default Docker container may not create
    them) but the same uid 65534, the same clean environment and no capabilities when it runs as root; the whole
    process group is killed on timeout."""
    pre = drop_argv() if os.geteuid() == 0 else []
    p = subprocess.Popen(pre + list(argv), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, start_new_session=True)
    try:
        so, se = p.communicate(timeout=timeout)
        return p.returncode, so, se, False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        so, se = p.communicate()
        return p.returncode, so, se, True


PROBE = r"""
import os, socket, json
r = {"uid": os.getuid(), "gid": os.getgid(), "euid": os.geteuid()}
try:
    socket.create_connection(("1.1.1.1", 53), 2).close()
    r["net"] = "connected"
except OSError as e:
    r["net"] = "blocked: %s" % e.__class__.__name__
for line in open("/proc/self/status"):
    if line.startswith(("CapEff", "CapPrm", "CapBnd", "NoNewPrivs")):
        k, v = line.split(":", 1)
        r[k] = v.strip()
r["pid"] = os.getpid()
r["env"] = sorted(os.environ)
try:
    open("/root/.mbs-probe", "w").write("x")
    r["root_write"] = "allowed"
except OSError as e:
    r["root_write"] = "denied"
print(json.dumps(r, sort_keys=True))
"""


def probe():
    """Run the acceptance probe inside the jail; returns the parsed dict (+ "ok")."""
    import json
    code, out, err = run_jailed([sys.executable if os.path.exists(sys.executable) else "python3", "-c", PROBE],
                                "/", {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, 30)
    r = json.loads(out.decode().strip().splitlines()[-1]) if out.strip() else {"error": err.decode()[-500:]}
    r["exit"] = code
    r["ok"] = (r.get("uid") == NOBODY and r.get("net", "").startswith("blocked")
               and int(r.get("CapEff", "1"), 16) == 0 and r.get("NoNewPrivs") == "1")
    return r
