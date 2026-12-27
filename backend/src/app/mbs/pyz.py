"""The ``mbs`` CLI as a zipapp, built in memory from the repo's ``mbs/src`` (MBS = Merkle Build Service; CONTRACT §7
``GET /cli/mbs.pyz``).

Deterministic (sorted entries, fixed timestamps), so ``X-MBS-SHA256`` only changes with the sources. ``__main__.py``
calls ``mbs.cli:main``. ``install.sh`` downloads it with the caller's ``gh auth token``.
"""

from __future__ import annotations

import base64
import hashlib
import io
import tempfile
import threading
import zipfile
from pathlib import Path

MAIN = b"import sys\nfrom mbs.cli import main\nsys.exit(main())\n"
EPOCH = (1980, 1, 1, 0, 0, 0)
_lock = threading.Lock()
_cache: dict[str, tuple[bytes, str]] = {}


def src_dir(settings) -> Path:
    p = Path(settings.mbs_cli_src)
    if not p.is_absolute():
        p = (Path(__file__).resolve().parents[3] / p).resolve()  # backend/ + ../mbs/src
    return p


def build(src: Path) -> tuple[bytes, str]:
    """Same bytes as ``mbs/scripts/build_pyz.py`` (``mbs.record.build_pyz``) when that is importable."""
    pkg = src / "mbs"
    if not (pkg / "__init__.py").exists():
        raise FileNotFoundError(f"no mbs package at {pkg}")
    try:
        from mbs.record import build_pyz
    except ImportError:
        build_pyz = None
    if build_pyz is not None:
        with tempfile.TemporaryDirectory(prefix="mbs-pyz-") as d:
            out = build_pyz(str(pkg), str(Path(d) / "mbs.pyz"))
            data = Path(out).read_bytes()
        return data, hashlib.sha256(data).hexdigest()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("__main__.py", EPOCH), MAIN)
        for f in sorted(pkg.glob("*.py")):
            z.writestr(zipfile.ZipInfo("mbs/" + f.name, EPOCH), f.read_bytes())
    data = b"#!/usr/bin/env python3\n" + buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


def get(settings) -> tuple[bytes, str] | None:
    src = src_dir(settings)
    with _lock:
        hit = _cache.get(str(src))
        if hit:
            return hit
        try:
            got = build(src)
        except OSError:
            return None
        _cache[str(src)] = got
        return got


EXEC_TEMPLATE = """#!/usr/bin/env python3
# MBS (Merkle Build Service) T2 node executor, text form.
#
# ci-dagger writes the executor into each node container with Directory.WithNewFile, whose contents travel as a
# GraphQL string: binary zip bytes do not survive it. So the T2 plan points at this ASCII-only file instead. It
# carries mbs.pyz base64-encoded; on first run (root, before the jail) it puts the real zipapp back at its own
# path, so the rustc wrapper's later `python3 /mbs/mbs.pyz wrapper` calls run the genuine zipapp, then execs it.
import base64
import hashlib
import os
import sys
import tempfile

SHA256 = "{sha}"
PYZ_B64 = (
{body}
)


def _real():
    data = base64.b64decode("".join(PYZ_B64))
    if hashlib.sha256(data).hexdigest() != SHA256:
        sys.stderr.write("mbs-exec: embedded mbs.pyz does not match its sha256\\n")
        sys.exit(70)
    me = os.path.abspath(sys.argv[0])
    for target in (me, os.path.join(tempfile.gettempdir(), "mbs-%s.pyz" % SHA256[:16])):
        try:
            tmp = "%s.tmp%d" % (target, os.getpid())
            with open(tmp, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o755)
            os.replace(tmp, target)
            return target
        except OSError:
            continue
    sys.stderr.write("mbs-exec: nowhere writable for mbs.pyz\\n")
    sys.exit(70)


if __name__ == "__main__":
    path = _real()
    os.execv(sys.executable, [sys.executable, path] + sys.argv[1:])
"""
_exec_cache: dict[str, tuple[bytes, str]] = {}


def exec_text(settings) -> tuple[bytes, str] | None:
    """The ASCII-only T2 executor that wraps ``mbs.pyz`` (see EXEC_TEMPLATE); (bytes, sha256)."""
    got = get(settings)
    if got is None:
        return None
    data, sha = got
    with _lock:
        hit = _exec_cache.get(sha)
        if hit:
            return hit
        b64 = base64.b64encode(data).decode()
        body = "\n".join(f'    "{b64[i : i + 76]}"' for i in range(0, len(b64), 76))
        text = EXEC_TEMPLATE.replace("{sha}", sha).replace("{body}", body).encode("ascii")
        out = (text, hashlib.sha256(text).hexdigest())
        _exec_cache[sha] = out
        return out


def install_sh(public_url: str) -> str:
    base = public_url.rstrip("/")
    return f"""#!/bin/sh
# MBS (Merkle Build Service) installer. Prefers the native `mbs` (Exowatt-Labs/mbs release, which fetches
# the matching zipapp itself for run/submit); falls back to the Python zipapp only where no native build
# exists or MBS_FORCE_PYZ=1. Never replaces a native mbs with the zipapp. Then runs `mbs setup`.
set -eu
command -v gh >/dev/null 2>&1 || {{ echo "mbs install: needs the GitHub CLI (gh)" >&2; exit 2; }}
tok=$(gh auth token) || {{ echo "mbs install: run 'gh auth login' first" >&2; exit 2; }}
dst="${{MBS_INSTALL_DIR:-$HOME/.local/bin}}"
mkdir -p "$dst"
is_native() {{ [ -f "$1" ] && ! head -c 2 "$1" 2>/dev/null | grep -q '#!'; }}
if [ "${{MBS_FORCE_PYZ:-0}}" != 1 ]; then
  if gh api repos/Exowatt-Labs/mbs/contents/install.sh -H 'Accept: application/vnd.github.raw' 2>/dev/null \
      | MBS_INSTALL_DIR="$dst" DEST="$dst" sh; then
    echo "installed native $dst/mbs"
    case ":$PATH:" in *":$dst:"*) ;; *) echo "note: add $dst to your PATH" ;; esac
    "$dst/mbs" setup || true
    exit 0
  fi
  echo "mbs install: native build unavailable here; installing the Python zipapp" >&2
fi
command -v python3 >/dev/null 2>&1 || {{ echo "mbs install: needs python3 >= 3.9" >&2; exit 2; }}
name=mbs
if is_native "$dst/mbs"; then name=mbs-py; echo "mbs install: keeping native $dst/mbs; zipapp goes to $dst/mbs-py"; fi
tmp="$dst/.mbs.$$"
curl -fsS --max-time 120 -H "Authorization: Bearer $tok" -o "$tmp" "{base}/api/mbs/v1/cli/mbs.pyz"
chmod +x "$tmp"
mv -f "$tmp" "$dst/$name"
echo "installed $dst/$name"
case ":$PATH:" in *":$dst:"*) ;; *) echo "note: add $dst to your PATH" ;; esac
"$dst/$name" setup || true
"""
