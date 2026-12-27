#!/usr/bin/env python3
"""Build the `mbs` zipapp: python3 scripts/build_pyz.py OUT.pyz  (stdlib only; deterministic)."""
import hashlib
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "src"))

from mbs.record import build_pyz  # noqa: E402


def main(argv):
    if len(argv) != 1:
        sys.stderr.write("usage: build_pyz.py OUT.pyz\n")
        return 2
    out = build_pyz(os.path.join(HERE, "src", "mbs"), argv[0])
    with open(out, "rb") as f:
        print("%s %s" % (hashlib.sha256(f.read()).hexdigest(), out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
