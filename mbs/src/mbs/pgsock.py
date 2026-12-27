"""PostgreSQL for test runs that have no network (template `tests` block, `services: ["postgres"]`).

The test processes never get a route to any server: in T2 they run in the jail (network namespace with only
loopback), and the recorder's test container runs them the same way it can. Trusted code next to them (T2's
`mbs node-exec`, the recorder's `mbs record-tests`) runs this tiny forwarder: a Unix socket at
<dir>/.s.PGSQL.5432 whose every connection is piped, byte for byte, to the one PostgreSQL server it was given
(T2: the engine VM's native server, with a throwaway role ci-dagger created for this node; recorder: the isolated
native cluster on the developer's host). Nothing else is reachable through it.

The tests' $PG_ADMIN_URL names the socket directory as a percent-encoded host,
`postgresql://<user>:<password>@%2Fmbs%2Fpg/<db>`, which libpq and sqlx both read as "connect through the Unix
socket in /mbs/pg" (port 5432 picks the file name). `?host=/mbs/pg` would reach the same socket with both drivers,
but harnesses that derive a per-test URL by replacing the text after the last '/' (hypergoose's e2e support does:
`admin_url.rsplit_once('/')`) would cut the query; the encoded host contains no '/'.
"""
import os
import socket
import threading
import urllib.parse

SOCK_DIR = "/mbs/pg"
SOCK_PORT = 5432
ADMIN_ENV = "MBS_PG_ADMIN_URL"   # node-exec / record-tests read the server URL from here (never argv, never a file)
BUF = 1 << 16


class PgSockError(RuntimeError):
    pass


def parse_url(url):
    """postgresql://user:password@host:port/db -> dict (TCP form only; this is the URL of the real server)."""
    u = urllib.parse.urlsplit(url or "")
    if u.scheme not in ("postgres", "postgresql") or not u.hostname or "%" in u.hostname or "/" in u.hostname:
        raise PgSockError("the PostgreSQL URL must be postgresql://user:password@host:port/db")
    try:
        port = u.port or 5432
    except ValueError:
        raise PgSockError("the PostgreSQL URL has a bad port") from None
    db = urllib.parse.unquote(u.path.lstrip("/")) or "postgres"
    return {"user": urllib.parse.unquote(u.username or ""), "password": urllib.parse.unquote(u.password or ""),
            "host": u.hostname, "port": port, "db": db}


def socket_url(user, password, db, sock_dir=SOCK_DIR):
    """The URL the tests get: the same role and database, reached through the socket directory."""
    q = lambda s: urllib.parse.quote(s, safe="")  # noqa: E731
    auth = q(user) + (":" + q(password) if password else "")
    return "postgresql://%s@%s/%s" % (auth, q(sock_dir), q(db))


def socket_path(sock_dir=SOCK_DIR, port=SOCK_PORT):
    return os.path.join(sock_dir, ".s.PGSQL.%d" % port)


def probe(host, port, timeout=10):
    """None when the server accepts TCP connections, else why not."""
    try:
        socket.create_connection((host, port), timeout).close()
        return None
    except OSError as e:
        return "%s:%d: %s" % (host, port, e.__class__.__name__)


class Forwarder:
    """Unix socket -> one TCP address. start() binds and serves in daemon threads; stop() closes everything."""

    def __init__(self, host, port, sock_dir=SOCK_DIR, connect_timeout=10):
        self.host, self.port = host, int(port)
        self.sock_dir = sock_dir
        self.path = socket_path(sock_dir)
        self.connect_timeout = connect_timeout
        self.lsock = None
        self.lock = threading.Lock()
        self.open = set()
        self.total = 0
        self.peak = 0
        self.failed = 0
        self._stop = threading.Event()

    def start(self):
        os.makedirs(self.sock_dir, mode=0o755, exist_ok=True)
        os.chmod(self.sock_dir, 0o755)
        if os.path.lexists(self.path):
            os.unlink(self.path)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(self.path)
        os.chmod(self.path, 0o777)   # connect(2) needs write permission on the socket file (the tests run as 65534)
        s.listen(512)
        self.lsock = s
        threading.Thread(target=self._accept, name="pgsock-accept", daemon=True).start()
        return self

    def _accept(self):
        while not self._stop.is_set():
            try:
                c, _ = self.lsock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), name="pgsock-conn", daemon=True).start()

    def _serve(self, c):
        try:
            up = socket.create_connection((self.host, self.port), self.connect_timeout)
        except OSError:
            with self.lock:
                self.failed += 1
            c.close()
            return
        up.settimeout(None)
        with self.lock:
            self.open.update((c, up))
            self.total += 1
            self.peak = max(self.peak, len(self.open) // 2)
        t = threading.Thread(target=_pump, args=(up, c), name="pgsock-down", daemon=True)
        t.start()
        _pump(c, up)
        t.join()
        with self.lock:
            self.open.discard(c)
            self.open.discard(up)
        for x in (c, up):
            try:
                x.close()
            except OSError:
                pass

    def stop(self):
        self._stop.set()
        if self.lsock is not None:
            try:
                self.lsock.close()
            except OSError:
                pass
        with self.lock:
            conns = list(self.open)
        for x in conns:
            try:
                x.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def stats(self):
        with self.lock:
            return {"connections": self.total, "peak": self.peak, "refused": self.failed}


def _pump(src, dst):
    """src -> dst until EOF, then half-close dst so the other direction can finish."""
    try:
        while True:
            b = src.recv(BUF)
            if not b:
                break
            dst.sendall(b)
    except OSError:
        pass
    try:
        dst.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def start_for(url, sock_dir=SOCK_DIR):
    """Forwarder to the server of `url` plus the URL the tests get. -> (Forwarder, test URL). Raises PgSockError
    when the server does not answer (services_unavailable)."""
    u = parse_url(url)
    why = probe(u["host"], u["port"])
    if why:
        raise PgSockError("PostgreSQL is not reachable from the test runner (%s)" % why)
    fwd = Forwarder(u["host"], u["port"], sock_dir).start()
    return fwd, socket_url(u["user"], u["password"], u["db"], sock_dir)
