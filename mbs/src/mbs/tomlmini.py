"""TOML loader: stdlib `tomllib` when available (Python >= 3.11), else a small parser for the subset
Cargo manifests / lockfiles use (tables, arrays of tables, dotted keys, strings, ints, floats, bools,
arrays, inline tables, comments).  Python 3.9/3.10 hosts (macOS system python) use the fallback."""
import re

try:  # pragma: no cover - exercised on 3.11+
    import tomllib as _tomllib
except ImportError:  # pragma: no cover - exercised on 3.9/3.10
    _tomllib = None


class TOMLDecodeError(ValueError):
    pass


def loads(text, force_fallback=False):
    if _tomllib is not None and not force_fallback:
        try:
            return _tomllib.loads(text)
        except _tomllib.TOMLDecodeError as e:
            raise TOMLDecodeError(str(e))
    return _Parser(text).parse()


_BARE = re.compile(r"[A-Za-z0-9_-]+")
_NUM = re.compile(r"[+-]?(0x[0-9A-Fa-f_]+|0o[0-7_]+|0b[01_]+|inf|nan|[0-9_]+(\.[0-9_]+)?([eE][+-]?[0-9_]+)?)")
_ESC = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}


class _Parser:
    def __init__(self, s):
        self.s = s
        self.i = 0
        self.root = {}
        self.cur = self.root

    def err(self, msg):
        line = self.s.count("\n", 0, self.i) + 1
        raise TOMLDecodeError("%s (line %d)" % (msg, line))

    def peek(self):
        return self.s[self.i] if self.i < len(self.s) else ""

    def ws(self, newlines=False):
        while self.i < len(self.s):
            c = self.s[self.i]
            if c in " \t" or (newlines and c in "\r\n"):
                self.i += 1
            elif c == "#":
                while self.i < len(self.s) and self.s[self.i] != "\n":
                    self.i += 1
            else:
                break

    def eol(self):
        self.ws()
        if self.i < len(self.s) and self.s[self.i] not in "\r\n":
            self.err("expected end of line")

    def parse(self):
        while True:
            self.ws(newlines=True)
            if self.i >= len(self.s):
                return self.root
            if self.s.startswith("[[", self.i):
                self.i += 2
                path = self.key()
                self.ws()
                if not self.s.startswith("]]", self.i):
                    self.err("expected ]]")
                self.i += 2
                self.eol()
                parent = self.descend(self.root, path[:-1])
                arr = parent.setdefault(path[-1], [])
                if not isinstance(arr, list):
                    self.err("key %s is not an array of tables" % path[-1])
                self.cur = {}
                arr.append(self.cur)
            elif self.peek() == "[":
                self.i += 1
                path = self.key()
                self.ws()
                if self.peek() != "]":
                    self.err("expected ]")
                self.i += 1
                self.eol()
                self.cur = self.descend(self.root, path)
            else:
                self.keyval(self.cur)
                self.eol()

    def descend(self, d, path):
        for k in path:
            v = d.setdefault(k, {})
            if isinstance(v, list):
                v = v[-1]
            if not isinstance(v, dict):
                self.err("key %s is not a table" % k)
            d = v
        return d

    def key(self):
        parts = []
        while True:
            self.ws()
            c = self.peek()
            if c == '"':
                parts.append(self.basic())
            elif c == "'":
                parts.append(self.literal())
            else:
                m = _BARE.match(self.s, self.i)
                if not m:
                    self.err("bad key")
                parts.append(m.group(0))
                self.i = m.end()
            self.ws()
            if self.peek() == ".":
                self.i += 1
                continue
            return parts

    def keyval(self, table):
        path = self.key()
        if self.peek() != "=":
            self.err("expected =")
        self.i += 1
        self.ws()
        val = self.value()
        d = self.descend(table, path[:-1])
        if path[-1] in d:
            self.err("duplicate key %s" % path[-1])
        d[path[-1]] = val

    def value(self):
        s, i = self.s, self.i
        if s.startswith('"""', i):
            return self.ml_basic()
        if s.startswith("'''", i):
            return self.ml_literal()
        c = self.peek()
        if c == '"':
            return self.basic()
        if c == "'":
            return self.literal()
        if c == "[":
            self.i += 1
            out = []
            while True:
                self.ws(newlines=True)
                if self.peek() == "]":
                    self.i += 1
                    return out
                out.append(self.value())
                self.ws(newlines=True)
                if self.peek() == ",":
                    self.i += 1
                elif self.peek() != "]":
                    self.err("expected , or ] in array")
        if c == "{":
            self.i += 1
            out = {}
            self.ws()
            if self.peek() == "}":
                self.i += 1
                return out
            while True:
                self.keyval(out)
                self.ws()
                if self.peek() == ",":
                    self.i += 1
                elif self.peek() == "}":
                    self.i += 1
                    return out
                else:
                    self.err("expected , or } in inline table")
        if s.startswith("true", i):
            self.i += 4
            return True
        if s.startswith("false", i):
            self.i += 5
            return False
        m = _NUM.match(s, i)
        if not m:
            self.err("bad value")
        self.i = m.end()
        t = m.group(0).replace("_", "")
        body = t.lstrip("+-")
        if body.startswith(("0x", "0o", "0b")):
            v = int(body, 0)
            return -v if t.startswith("-") else v
        if body in ("inf", "nan") or "." in t or "e" in t or "E" in t:
            return float(t)
        return int(t)

    def basic(self):
        self.i += 1
        out = []
        while True:
            if self.i >= len(self.s):
                self.err("unterminated string")
            c = self.s[self.i]
            if c == '"':
                self.i += 1
                return "".join(out)
            if c == "\n":
                self.err("newline in string")
            if c == "\\":
                out.append(self.escape())
                continue
            out.append(c)
            self.i += 1

    def escape(self):
        n = self.s[self.i + 1:self.i + 2]
        if n in _ESC:
            self.i += 2
            return _ESC[n]
        if n in ("u", "U"):
            w = 4 if n == "u" else 8
            h = self.s[self.i + 2:self.i + 2 + w]
            self.i += 2 + w
            return chr(int(h, 16))
        self.err("bad escape")

    def literal(self):
        j = self.s.find("'", self.i + 1)
        if j < 0:
            self.err("unterminated literal string")
        v = self.s[self.i + 1:j]
        self.i = j + 1
        return v

    def ml_basic(self):
        self.i += 3
        if self.s.startswith("\r\n", self.i):
            self.i += 2
        elif self.s.startswith("\n", self.i):
            self.i += 1
        out = []
        while True:
            if self.i >= len(self.s):
                self.err("unterminated string")
            if self.s.startswith('"""', self.i):
                self.i += 3
                while self.peek() == '"':   # up to two extra quotes belong to the content
                    out.append('"')
                    self.i += 1
                return "".join(out)
            c = self.s[self.i]
            if c == "\\":
                nxt = self.s[self.i + 1:self.i + 2]
                if nxt in (" ", "\t", "\n", "\r"):
                    self.i += 1
                    while self.i < len(self.s) and self.s[self.i] in " \t\r\n":
                        self.i += 1
                    continue
                out.append(self.escape())
                continue
            out.append(c)
            self.i += 1

    def ml_literal(self):
        self.i += 3
        if self.s.startswith("\r\n", self.i):
            self.i += 2
        elif self.s.startswith("\n", self.i):
            self.i += 1
        j = self.s.find("'''", self.i)
        if j < 0:
            self.err("unterminated literal string")
        while self.s.startswith("'", j + 3):
            j += 1
        v = self.s[self.i:j]
        self.i = j + 3
        return v
