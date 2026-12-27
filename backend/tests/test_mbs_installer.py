"""The cicd-served installer prefers the native mbs and never replaces it with the zipapp."""

import shutil
import subprocess

import pytest

from app.mbs.pyz import install_sh


def test_installer_prefers_native_and_keeps_it():
    text = install_sh("https://cicd.example/")
    assert "repos/Exowatt-Labs/mbs/contents/install.sh" in text
    assert "MBS_FORCE_PYZ" in text
    assert "name=mbs-py" in text
    assert "https://cicd.example/api/mbs/v1/cli/mbs.pyz" in text
    assert text.index("Exowatt-Labs/mbs/contents/install.sh") < text.index("cli/mbs.pyz")


@pytest.mark.skipif(shutil.which("sh") is None, reason="no sh")
def test_installer_is_valid_posix_sh(tmp_path):
    script = tmp_path / "install.sh"
    script.write_text(install_sh("https://cicd.example"))
    assert subprocess.run(["sh", "-n", str(script)], timeout=10).returncode == 0
