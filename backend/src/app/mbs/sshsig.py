"""OpenSSH SSHSIG (``ssh-keygen -Y sign``) verification in pure Python (``cryptography``).

MBS (Merkle Build Service) tokens are signed with ``ssh-keygen -Y sign -n mbs-token-v1``. Supported key
types: ``ssh-ed25519``, ``ecdsa-sha2-nistp256``, ``ssh-rsa`` with ``rsa-sha2-256``/``rsa-sha2-512``
signatures and a modulus of at least 3072 bits. Security-key types (``sk-*``) are refused with
``sig_key_type``: their signatures carry authenticator flags/counters MBS does not check.

Format (PROTOCOL.sshsig): armored blob = "SSHSIG" || uint32 version || string publickey ||
string namespace || string reserved || string hash_algorithm || string signature; the signed data is
"SSHSIG" || string namespace || string reserved || string hash_algorithm || string H(message).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import struct
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

NAMESPACE = "mbs-token-v1"
MAGIC = b"SSHSIG"
BEGIN = "-----BEGIN SSH SIGNATURE-----"
END = "-----END SSH SIGNATURE-----"
MIN_RSA_BITS = 3072
SUPPORTED = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ssh-rsa")
MAX_ARMORED = 16 * 1024


class SshSigError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class PublicKey:
    key_type: str
    blob: bytes
    comment: str = ""

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.blob)

    @property
    def line(self) -> str:
        return f"{self.key_type} {base64.b64encode(self.blob).decode()}"


def fingerprint(blob: bytes) -> str:
    """OpenSSH ``SHA256:…`` fingerprint (what ``ssh-keygen -lf`` prints)."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


class _Reader:
    def __init__(self, b: bytes):
        self.b, self.i = b, 0

    def raw(self, n: int) -> bytes:
        if n < 0 or self.i + n > len(self.b):
            raise ValueError("truncated")
        out = self.b[self.i : self.i + n]
        self.i += n
        return out

    def u32(self) -> int:
        return struct.unpack(">I", self.raw(4))[0]

    def string(self) -> bytes:
        return self.raw(self.u32())

    def mpint(self) -> int:
        return int.from_bytes(self.string(), "big", signed=True)

    def done(self) -> bool:
        return self.i == len(self.b)


def _s(b: bytes) -> bytes:
    return struct.pack(">I", len(b)) + b


def _mpint(n: int) -> bytes:
    if n == 0:
        return _s(b"")
    b = n.to_bytes((n.bit_length() + 8) // 8, "big", signed=True)
    return _s(b)


def _key_type_of_blob(blob: bytes) -> str:
    try:
        return _Reader(blob).string().decode("ascii")
    except (ValueError, UnicodeDecodeError):
        raise SshSigError("sig_invalid", "the public key in the signature is malformed") from None


def check_key_type(key_type: str, blob: bytes) -> None:
    if key_type.startswith("sk-"):
        raise SshSigError(
            "sig_key_type",
            f"{key_type} (security-key) signatures are not accepted by MBS v1; use an ed25519 key without -sk",
        )
    if key_type not in SUPPORTED:
        raise SshSigError("sig_key_type", f"unsupported key type {key_type}; use ssh-ed25519")
    if key_type == "ssh-rsa":
        pub = load_public_key(blob)
        assert isinstance(pub, rsa.RSAPublicKey)
        if pub.key_size < MIN_RSA_BITS:
            raise SshSigError("sig_key_type", f"RSA keys need at least {MIN_RSA_BITS} bits (this one: {pub.key_size})")


def parse_public_key(line: str) -> PublicKey:
    """One OpenSSH public key line (``type base64 [comment]``); raises ``SshSigError(sig_key_type|bad_key)``."""
    parts = (line or "").strip().split(None, 2)
    if len(parts) < 2:
        raise SshSigError("bad_key", "expected an OpenSSH public key line: `<type> <base64> [comment]`")
    key_type, b64 = parts[0], parts[1]
    try:
        blob = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise SshSigError("bad_key", "the public key is not valid base64") from None
    if _key_type_of_blob(blob) != key_type:
        raise SshSigError("bad_key", "the key type does not match the key data")
    check_key_type(key_type, blob)
    load_public_key(blob)  # parses the key material
    return PublicKey(key_type=key_type, blob=blob, comment=parts[2].strip() if len(parts) > 2 else "")


def load_public_key(blob: bytes):
    r = _Reader(blob)
    try:
        kt = r.string().decode("ascii")
        if kt == "ssh-ed25519":
            raw = r.string()
            if len(raw) != 32 or not r.done():
                raise ValueError("ed25519 key length")
            return ed25519.Ed25519PublicKey.from_public_bytes(raw)
        if kt == "ecdsa-sha2-nistp256":
            curve = r.string()
            q = r.string()
            if curve != b"nistp256" or not r.done():
                raise ValueError("curve")
            return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), q)
        if kt == "ssh-rsa":
            e = r.mpint()
            n = r.mpint()
            if not r.done() or e <= 0 or n <= 0:
                raise ValueError("rsa")
            return rsa.RSAPublicNumbers(e, n).public_key()
    except (ValueError, UnicodeDecodeError) as exc:
        raise SshSigError("bad_key", f"malformed public key ({exc})") from None
    raise SshSigError("sig_key_type", f"unsupported key type {kt}")


@dataclass(frozen=True)
class Signature:
    public_key: PublicKey
    namespace: str
    hash_alg: str
    sig_format: str
    sig_bytes: bytes


def parse_armored(armored: str) -> Signature:
    if not isinstance(armored, str) or len(armored) > MAX_ARMORED:
        raise SshSigError("sig_invalid", "the signature is missing or too large")
    text = armored.strip()
    if not (text.startswith(BEGIN) and text.endswith(END)):
        raise SshSigError("sig_invalid", "not an armored SSH signature (`ssh-keygen -Y sign` output)")
    body = "".join(text[len(BEGIN) : -len(END)].split())
    try:
        blob = base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError):
        raise SshSigError("sig_invalid", "the signature is not valid base64") from None
    r = _Reader(blob)
    try:
        if r.raw(6) != MAGIC:
            raise ValueError("magic")
        if r.u32() != 1:
            raise ValueError("version")
        pk = r.string()
        ns = r.string().decode("utf-8")
        r.string()  # reserved
        hash_alg = r.string().decode("ascii")
        sig = _Reader(r.string())
        fmt = sig.string().decode("ascii")
        sig_bytes = sig.string()
        if not r.done():
            raise ValueError("trailing data")
    except (ValueError, UnicodeDecodeError) as exc:
        raise SshSigError("sig_invalid", f"malformed SSH signature ({exc})") from None
    kt = _key_type_of_blob(pk)
    return Signature(PublicKey(kt, pk), ns, hash_alg, fmt, sig_bytes)


def _signed_data(namespace: str, hash_alg: str, message: bytes) -> bytes:
    h = hashlib.sha512(message).digest() if hash_alg == "sha512" else hashlib.sha256(message).digest()
    return MAGIC + _s(namespace.encode()) + _s(b"") + _s(hash_alg.encode()) + _s(h)


def _verify_raw(sig: Signature, data: bytes) -> None:
    try:
        pub = load_public_key(sig.public_key.blob)
    except SshSigError as e:
        raise SshSigError("sig_invalid", e.message) from None
    kt = sig.public_key.key_type
    try:
        if kt == "ssh-ed25519":
            if sig.sig_format != "ssh-ed25519":
                raise InvalidSignature()
            pub.verify(sig.sig_bytes, data)
        elif kt == "ecdsa-sha2-nistp256":
            if sig.sig_format != "ecdsa-sha2-nistp256":
                raise InvalidSignature()
            rr = _Reader(sig.sig_bytes)
            r_, s_ = rr.mpint(), rr.mpint()
            pub.verify(encode_dss_signature(r_, s_), data, ec.ECDSA(hashes.SHA256()))
        elif kt == "ssh-rsa":
            alg = {"rsa-sha2-256": hashes.SHA256(), "rsa-sha2-512": hashes.SHA512()}.get(sig.sig_format)
            if alg is None:
                raise SshSigError("sig_key_type", f"RSA signature format {sig.sig_format} is not accepted")
            pub.verify(sig.sig_bytes, data, padding.PKCS1v15(), alg)
        else:
            raise SshSigError("sig_key_type", f"unsupported key type {kt}")
    except (InvalidSignature, ValueError):
        raise SshSigError("sig_invalid", "the signature does not verify over token.json") from None


def verify(armored: str, message: bytes, allowed: list[PublicKey], namespace: str = NAMESPACE) -> PublicKey:
    """Verify an SSHSIG over ``message`` by one of ``allowed`` keys; returns the matching key.

    Errors (``SshSigError.code``): ``sig_invalid`` (format, namespace, hash, bad signature),
    ``sig_key_type`` (sk-*, weak RSA, unsupported), ``sig_unknown_key`` (key not registered for the signer).
    """
    sig = parse_armored(armored)
    try:
        check_key_type(sig.public_key.key_type, sig.public_key.blob)
    except SshSigError as e:
        if e.code == "bad_key":
            raise SshSigError("sig_invalid", e.message) from None
        raise
    if sig.namespace != namespace:
        raise SshSigError("sig_invalid", f"signature namespace is {sig.namespace!r}, expected {namespace!r}")
    if sig.hash_alg not in ("sha256", "sha512"):
        raise SshSigError("sig_invalid", f"unsupported signature hash {sig.hash_alg}")
    match = next((k for k in allowed if k.blob == sig.public_key.blob), None)
    if match is None:
        raise SshSigError(
            "sig_unknown_key",
            f"the signing key {sig.public_key.fingerprint} is not registered for this login; "
            "register your key: `mbs keys register`",
        )
    _verify_raw(sig, _signed_data(namespace, sig.hash_alg, message))
    return match


def signature_key(armored: str) -> PublicKey:
    """The public key embedded in an armored signature (no verification)."""
    return parse_armored(armored).public_key


# ------------------------------------------------------------------ signing (demo sample + tests)
def public_key_of(private_key) -> PublicKey:
    pub = private_key.public_key()
    if isinstance(pub, ed25519.Ed25519PublicKey):
        raw = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return PublicKey("ssh-ed25519", _s(b"ssh-ed25519") + _s(raw))
    if isinstance(pub, ec.EllipticCurvePublicKey):
        q = pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        return PublicKey("ecdsa-sha2-nistp256", _s(b"ecdsa-sha2-nistp256") + _s(b"nistp256") + _s(q))
    if isinstance(pub, rsa.RSAPublicKey):
        nums = pub.public_numbers()
        return PublicKey("ssh-rsa", _s(b"ssh-rsa") + _mpint(nums.e) + _mpint(nums.n))
    raise TypeError("unsupported private key")


def sign(private_key, message: bytes, namespace: str = NAMESPACE, hash_alg: str = "sha512") -> str:
    """Armored SSHSIG, byte-compatible with ``ssh-keygen -Y sign`` (used by the demo and tests)."""
    pk = public_key_of(private_key)
    data = _signed_data(namespace, hash_alg, message)
    if pk.key_type == "ssh-ed25519":
        fmt, raw = "ssh-ed25519", private_key.sign(data)
    elif pk.key_type == "ecdsa-sha2-nistp256":
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

        r_, s_ = decode_dss_signature(private_key.sign(data, ec.ECDSA(hashes.SHA256())))
        fmt, raw = "ecdsa-sha2-nistp256", _mpint(r_) + _mpint(s_)
    else:
        fmt, raw = "rsa-sha2-512", private_key.sign(data, padding.PKCS1v15(), hashes.SHA512())
    blob = (
        MAGIC
        + struct.pack(">I", 1)
        + _s(pk.blob)
        + _s(namespace.encode())
        + _s(b"")
        + _s(hash_alg.encode())
        + _s(_s(fmt.encode()) + _s(raw))
    )
    b64 = base64.b64encode(blob).decode()
    lines = [b64[i : i + 70] for i in range(0, len(b64), 70)]
    return "\n".join([BEGIN, *lines, END]) + "\n"
