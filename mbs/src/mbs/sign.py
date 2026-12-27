"""SSH signing of MBS tokens (namespace mbs-token-v1) and GitHub identity helpers. Never interactive:
ssh-keygen runs without a controlling terminal, so a passphrase-protected key without an agent fails fast."""
import base64
import hashlib
import os
import shutil
import subprocess

NAMESPACE = "mbs-token-v1"


class SignError(Exception):
    pass


def key_path(override=None):
    return os.path.expanduser(override or os.environ.get("MBS_SIGNING_KEY") or "~/.ssh/id_ed25519")


def public_key(key=None):
    p = key_path(key)
    pub = p if p.endswith(".pub") else p + ".pub"
    if not os.path.exists(pub):
        raise SignError("no public key at %s (set MBS_SIGNING_KEY or create one: "
                        "ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519)" % pub)
    with open(pub) as f:
        parts = f.read().split()
    if len(parts) < 2:
        raise SignError("%s is not an OpenSSH public key" % pub)
    return parts[0] + " " + parts[1]


def fingerprint(pub):
    blob = base64.b64decode(pub.split()[1])
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def key_type_ok(pub):
    t = pub.split()[0]
    if t.startswith("sk-"):
        return False, "security-key (sk-*) keys are not accepted (sig_key_type)"
    if t not in ("ssh-ed25519", "ecdsa-sha2-nistp256", "ssh-rsa"):
        return False, "key type %s is not accepted (sig_key_type)" % t
    return True, ""


def sign_file(path, key=None, timeout=60):
    """ssh-keygen -Y sign -n mbs-token-v1 -f KEY PATH -> armored signature text (also written to PATH.sig)."""
    k = key_path(key)
    if not shutil.which("ssh-keygen"):
        raise SignError("ssh-keygen not found (install OpenSSH)")
    if not os.path.exists(k):
        raise SignError("signing key %s not found (set MBS_SIGNING_KEY)" % k)
    if os.path.exists(path + ".sig"):
        os.unlink(path + ".sig")
    env = dict(os.environ, SSH_ASKPASS_REQUIRE="never", DISPLAY="")
    p = subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-n", NAMESPACE, "-f", k, path], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=timeout, env=env, start_new_session=True)
    if p.returncode != 0 or not os.path.exists(path + ".sig"):
        raise SignError("ssh-keygen -Y sign failed (exit %d): %s — a passphrase-protected key must be loaded in "
                        "ssh-agent" % (p.returncode, p.stderr.decode(errors="replace").strip()[-300:]))
    with open(path + ".sig") as f:
        return f.read()


def verify_file(path, sig_path, pub, principal="mbs", timeout=30):
    """Local check of a signature (ssh-keygen -Y verify) — used by tests and `mbs doctor`."""
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".allowed", delete=False) as f:
        f.write("%s namespaces=\"%s\" %s\n" % (principal, NAMESPACE, pub))
        allowed = f.name
    try:
        with open(path, "rb") as data:
            p = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", allowed, "-I", principal, "-n", NAMESPACE,
                                "-s", sig_path], stdin=data, capture_output=True, timeout=timeout,
                               start_new_session=True)
        return p.returncode == 0
    finally:
        os.unlink(allowed)


def gh_token(timeout=20):
    for k in ("GH_TOKEN", "GITHUB_TOKEN"):
        if os.environ.get(k):
            return os.environ[k]
    if not shutil.which("gh"):
        raise SignError("GitHub CLI `gh` not found and GH_TOKEN unset (install gh, then `gh auth login`)")
    p = subprocess.run(["gh", "auth", "token"], stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                       env=dict(os.environ, GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0"))
    tok = p.stdout.decode().strip()
    if p.returncode != 0 or not tok:
        raise SignError("no GitHub token: run `gh auth login` (or set GH_TOKEN)")
    return tok


def gh_login(timeout=20):
    if os.environ.get("MBS_LOGIN"):
        return os.environ["MBS_LOGIN"]
    if shutil.which("gh"):
        p = subprocess.run(["gh", "api", "user", "--jq", ".login"], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=timeout, env=dict(os.environ, GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0"))
        login = p.stdout.decode().strip()
        if p.returncode == 0 and login:
            return login
    raise SignError("cannot determine your GitHub login: run `gh auth login`")
