"""MBS (Merkle Build Service): the T2 executor is ASCII text (it crosses Dagger's string-typed WithNewFile) and
turns back into the exact mbs.pyz when run."""

import hashlib
import subprocess
import sys
from types import SimpleNamespace

from app.mbs import pyz


def test_exec_text_is_ascii_and_restores_the_zipapp(tmp_path):
    settings = SimpleNamespace(mbs_cli_src="../mbs/src")
    real, real_sha = pyz.get(settings)
    text, sha = pyz.exec_text(settings)
    assert sha == hashlib.sha256(text).hexdigest()
    text.decode("ascii")  # survives a GraphQL string
    assert "\ufffd" not in text.decode("utf-8")
    p = tmp_path / "mbs.pyz"
    p.write_bytes(text)
    r = subprocess.run([sys.executable, str(p), "--help"], capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr.decode()
    assert b"node-exec" in r.stdout or b"usage" in r.stdout.lower()
    assert hashlib.sha256(p.read_bytes()).hexdigest() == real_sha  # the rustc wrapper then runs the real zipapp
    assert p.read_bytes() == real
