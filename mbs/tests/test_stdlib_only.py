"""The mbs package must stay stdlib-only (it runs from a zipapp on macOS system python and in the image)."""
import ast
import os
import sys
import unittest

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "mbs")
ALLOWED_THIRD_PARTY = set()
OPTIONAL_STDLIB = {"tomllib"}   # 3.11+, guarded by try/except


def stdlib_names():
    names = set(getattr(sys, "stdlib_module_names", ()))
    if not names:  # Python 3.9: best-effort list of what the package uses
        names = {"abc", "argparse", "ast", "base64", "concurrent", "contextlib", "dataclasses", "datetime",
                 "errno", "fnmatch", "functools", "getpass", "gzip", "hashlib", "hmac", "http", "io", "itertools",
                 "json", "os", "pathlib", "pkgutil", "platform", "posixpath", "queue", "random", "re", "resource",
                 "secrets", "select", "shlex", "shutil", "signal", "socket", "ssl", "stat", "string", "struct",
                 "subprocess", "sys", "tarfile", "tempfile", "textwrap", "threading", "time", "typing", "urllib",
                 "uuid", "zipapp", "zipfile", "zlib", "importlib", "traceback", "email", "binascii", "collections",
                 "math", "copy", "unittest", "warnings", "locale", "codecs", "glob", "atexit", "difflib"}
    return names | OPTIONAL_STDLIB


class StdlibOnly(unittest.TestCase):
    def test_no_third_party_imports(self):
        std = stdlib_names()
        bad = []
        for fn in sorted(os.listdir(SRC)):
            if not fn.endswith(".py"):
                continue
            with open(os.path.join(SRC, fn)) as f:
                tree = ast.parse(f.read(), fn)
            for node in ast.walk(tree):
                mods = []
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    mods = [node.module]
                for m in mods:
                    top = m.split(".")[0]
                    if top != "mbs" and top not in std and top not in ALLOWED_THIRD_PARTY:
                        bad.append("%s: %s" % (fn, m))
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
