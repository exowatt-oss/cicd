"""Host-side services for test runs (`mbs run`, template `tests` block): an isolated NATIVE PostgreSQL cluster.

Never a database container: the cluster is the host's own PostgreSQL binaries, `initdb` into a temp dir under the MBS
cache, a random port, scram-sha-256 with random passwords, listening only where the recorder container can reach
it, stopped and deleted afterwards. The tests get the same kind of role as in T2 (ci-dagger's throwaway role on the
engine VM's native server): LOGIN CREATEDB, not a superuser (`mbs_test`, created in single-user mode before the
server starts). Its URL goes to the container as $MBS_PG_ADMIN_URL (environment only); `mbs record-tests` forwards a
Unix socket to it and the tests get the socket URL (mbs.pgsock), exactly like T2's `mbs node-exec`.

Container → host address (overridable with MBS_PG_HOST / MBS_PG_LISTEN):
  * Linux Docker: listen on the docker bridge gateway, `--add-host=host.docker.internal:host-gateway`.
  * macOS Colima (vz): containers reach the host's loopback at 192.0.2.52 (`host.lima.internal`); listen on
    127.0.0.1 and map host.docker.internal there. Docker Desktop / OrbStack resolve host.docker.internal themselves.
  * MBS_DOCKER_NETWORK=host: 127.0.0.1 on both sides.
"""
import glob
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time

PG_SEARCH = ("/opt/homebrew/opt/postgresql*/bin", "/usr/local/opt/postgresql*/bin", "/usr/lib/postgresql/*/bin",
             "/usr/local/pgsql/bin", "/opt/homebrew/bin", "/usr/local/bin")
COLIMA_HOST_IP = "192.0.2.52"
TEST_ROLE = "mbs_test"
CONTAINER_HOST = "host.docker.internal"


class ServiceError(RuntimeError):
    def __init__(self, code, message, exit_code=2):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code


def _version_key(path):
    m = re.search(r"postgresql@?(\d+)|postgresql/(\d+)", path)
    return int(next(g for g in m.groups() if g)) if m else 0


def find_pg_bin(env=None):
    """Directory holding initdb + pg_ctl + postgres: MBS_PG_BIN, then PATH, then the usual install prefixes (the
    newest major version wins). None when there is none."""
    env = os.environ if env is None else env
    if env.get("MBS_PG_BIN"):
        d = env["MBS_PG_BIN"]
        return d if all(os.access(os.path.join(d, b), os.X_OK) for b in ("initdb", "pg_ctl", "postgres")) else None
    cands = []
    w = shutil.which("pg_ctl", path=env.get("PATH"))
    if w:
        cands.append(os.path.dirname(os.path.realpath(w)))
        cands.append(os.path.dirname(w))
    globbed = []
    for pat in PG_SEARCH:
        globbed += glob.glob(pat)
    cands += sorted(globbed, key=_version_key, reverse=True)
    for d in cands:
        if all(os.access(os.path.join(d, b), os.X_OK) for b in ("initdb", "pg_ctl", "postgres")):
            return d
    return None


def install_hint():
    if platform.system() == "Darwin":
        return "brew install postgresql@17 (or set MBS_PG_BIN to a directory with initdb/pg_ctl/postgres)"
    return ("sudo apt-get install -y postgresql (binaries land in /usr/lib/postgresql/<v>/bin), or set MBS_PG_BIN "
            "to a directory with initdb/pg_ctl/postgres")


def _docker_host():
    if os.environ.get("DOCKER_HOST"):
        return os.environ["DOCKER_HOST"]
    try:
        p = subprocess.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
        return p.stdout.decode(errors="replace").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _bridge_gateway():
    try:
        p = subprocess.run(["docker", "network", "inspect", "bridge", "--format",
                            "{{range .IPAM.Config}}{{.Gateway}} {{end}}"], stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=15)
        for tok in p.stdout.decode(errors="replace").split():
            if re.match(r"^\d+\.\d+\.\d+\.\d+$", tok):
                return tok
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def endpoint(env=None, system=None):
    """-> {"listen": listen_addresses, "host": what the container connects to, "docker_args": [...], "how": str}."""
    env = os.environ if env is None else env
    system = system or platform.system()
    net = env.get("MBS_DOCKER_NETWORK", "bridge")
    if net == "host":
        ep = {"listen": "127.0.0.1", "host": "127.0.0.1", "docker_args": [], "how": "docker host network"}
    elif system == "Darwin":
        dh = env.get("DOCKER_HOST") or _docker_host()
        if "colima" in dh or "lima" in dh:
            ep = {"listen": "127.0.0.1", "host": CONTAINER_HOST,
                  "docker_args": ["--add-host=%s:%s" % (CONTAINER_HOST, COLIMA_HOST_IP)],
                  "how": "Colima: host loopback via %s" % COLIMA_HOST_IP}
        else:
            ep = {"listen": "127.0.0.1", "host": CONTAINER_HOST, "docker_args": [],
                  "how": "Docker Desktop/OrbStack host.docker.internal"}
    else:
        gw = _bridge_gateway() or "192.0.2.71"
        ep = {"listen": gw, "host": CONTAINER_HOST,
              "docker_args": ["--add-host=%s:host-gateway" % CONTAINER_HOST],
              "how": "docker bridge gateway %s" % gw}
    if env.get("MBS_PG_LISTEN"):
        ep["listen"] = env["MBS_PG_LISTEN"]
    if env.get("MBS_PG_HOST"):
        ep["host"] = env["MBS_PG_HOST"]
    return ep


def free_port(addr):
    fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
    with socket.socket(fam, socket.SOCK_STREAM) as s:
        # probing only: a wildcard listen address is probed on loopback (never bind a probe to all interfaces)
        s.bind((addr if addr not in ("*", "0.0.0.0", "") else "127.0.0.1", 0))
        return s.getsockname()[1]


class NativePostgres:
    """One throwaway cluster. start() -> admin URL for the container; stop() always cleans up."""

    def __init__(self, cache_dir, ep=None, bin_dir=None, out=None, timeout=120):
        self.bin = bin_dir or find_pg_bin()
        if not self.bin:
            raise ServiceError("services_unavailable", "this template's tests need PostgreSQL (services: "
                                                       "[\"postgres\"]) and no native PostgreSQL binaries were found "
                                                       "(searched MBS_PG_BIN, PATH, %s). Install: %s. MBS never runs a "
                                                       "database container." % (", ".join(PG_SEARCH), install_hint()))
        self.ep = ep or endpoint()
        self.cache_dir = cache_dir
        self.out = out
        self.timeout = timeout
        self.root = None
        self.sock = None
        self.port = None
        self.password = None
        self.test_password = None
        self.version = None

    def _run(self, argv, timeout=None):
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout or self.timeout)

    def start(self):
        os.makedirs(self.cache_dir, exist_ok=True)
        self.root = tempfile.mkdtemp(prefix="pg-", dir=self.cache_dir)
        # PostgreSQL caps Unix-socket paths at 107 bytes: keep the socket dir short
        self.sock = tempfile.mkdtemp(prefix="mbs-pg-", dir="/tmp")
        data = os.path.join(self.root, "data")
        self.password = secrets.token_urlsafe(24)
        self.test_password = secrets.token_urlsafe(24)
        try:
            v = self._run([os.path.join(self.bin, "postgres"), "--version"], 30)
            m = re.search(r"\(PostgreSQL\) (\S+)", v.stdout.decode(errors="replace")) if v.returncode == 0 else None
            self.version = m.group(1) if m else None
            # the throwaway password goes in on stdin: never in argv or a file
            p = subprocess.run([os.path.join(self.bin, "initdb"), "-D", data, "-U", "mbs", "--auth=scram-sha-256",
                                "--pwfile=/dev/stdin", "--no-locale", "--encoding=UTF8"],
                               input=(self.password + "\n").encode(), capture_output=True, timeout=self.timeout)
            if p.returncode != 0:
                raise ServiceError("services_unavailable", "initdb failed: %s"
                                   % p.stderr.decode(errors="replace")[-500:], 3)
            # the tests' role (T2's privileges: LOGIN CREATEDB, no superuser); its password goes in on stdin too
            p = subprocess.run([os.path.join(self.bin, "postgres"), "--single", "-D", data, "postgres"],
                               input=("CREATE ROLE %s LOGIN CREATEDB PASSWORD '%s';\n"
                                      % (TEST_ROLE, self.test_password)).encode(),
                               capture_output=True, timeout=self.timeout)
            if p.returncode != 0:
                raise ServiceError("services_unavailable", "creating the tests' role failed: %s"
                                   % p.stderr.decode(errors="replace")[-500:], 3)
            with open(os.path.join(data, "pg_hba.conf"), "a") as f:
                # the container connects through the docker bridge / VM NAT; the password is the gate
                f.write("\nhost all all 0.0.0.0/0 scram-sha-256\nhost all all ::/0 scram-sha-256\n")
            last = ""
            for _ in range(3):
                self.port = free_port(self.ep["listen"].split(",")[0].strip())
                opts = ("-p %d -k %s -c listen_addresses='%s' -c fsync=off -c synchronous_commit=off "
                        "-c full_page_writes=off -c max_connections=300" % (self.port, self.sock, self.ep["listen"]))
                p = self._run([os.path.join(self.bin, "pg_ctl"), "-D", data, "-o", opts, "-l",
                               os.path.join(self.root, "postgres.log"), "-w", "-t", str(self.timeout), "start"])
                if p.returncode == 0:
                    break
                last = self.log_tail()
            else:
                raise ServiceError("services_unavailable", "native PostgreSQL did not start (listen %s): %s"
                                   % (self.ep["listen"], last[-600:]), 3)
        except BaseException:
            self.stop()
            raise
        return self.url(self.ep["host"])

    def url(self, host):
        """The tests' role (LOGIN CREATEDB) at host:port; the bootstrap superuser `mbs` never leaves this host."""
        return "postgresql://%s:%s@%s:%d/postgres" % (TEST_ROLE, self.test_password, host, self.port)

    def log_tail(self):
        try:
            with open(os.path.join(self.root, "postgres.log"), "rb") as f:
                return f.read()[-2000:].decode(errors="replace")
        except OSError:
            return ""

    def stop(self):
        """Stop (immediate) and delete the cluster; never raises."""
        data = os.path.join(self.root, "data") if self.root else None
        if data and os.path.exists(os.path.join(data, "postmaster.pid")):
            try:
                self._run([os.path.join(self.bin, "pg_ctl"), "-D", data, "-m", "immediate", "-w", "-t", "60", "stop"],
                          90)
            except (OSError, subprocess.SubprocessError):
                pass
            for _ in range(50):
                if not os.path.exists(os.path.join(data, "postmaster.pid")):
                    break
                time.sleep(0.1)
        for d in (self.root, self.sock):
            if d:
                shutil.rmtree(d, ignore_errors=True)
        self.root = self.sock = None
