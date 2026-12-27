"""Token v1 (CONTRACT §6): schema, canonical-bytes check, construction."""
import json
import re

from mbs import PROTOCOL
from mbs.common import cjson

HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX32 = re.compile(r"^[0-9a-f]{32}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")
REF_RE = re.compile(r"^[A-Za-z0-9._/-]{1,255}$")

FIELDS = ("v", "repo", "pr", "ref", "head", "tree", "base_ref", "base_commit", "template_blob", "pipeline_root",
          "platform", "toolchain", "dag_root", "outcome_root", "nodes", "all_pass", "release", "signer", "client",
          "created_at", "nonce")
TOOLCHAIN_FIELDS = ("toolchain_id", "host_toolchain", "hosttools", "verus")
RELEASE_FIELDS = ("path", "sha256", "node", "size")
MAX_TOKEN_BYTES = 4096


class TokenError(Exception):
    tier = "T0"

    def __init__(self, code, message):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _bad(msg):
    raise TokenError("bad_token", msg)


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def validate(t):
    """Schema check of a parsed token dict (raises TokenError("bad_token", ...))."""
    if not isinstance(t, dict):
        _bad("token must be a JSON object")
    missing = [f for f in FIELDS if f not in t]
    if missing:
        _bad("missing fields %s" % missing)
    extra = sorted(set(t) - set(FIELDS))
    if extra:
        _bad("unknown fields %s" % extra)
    if t["v"] != PROTOCOL:
        _bad("v must be %r" % PROTOCOL)
    if not isinstance(t["repo"], str) or not REPO_RE.match(t["repo"]):
        _bad("repo must be owner/name")
    pr, ref = t["pr"], t["ref"]
    if (pr is None) == (ref is None):
        _bad("exactly one of pr / ref must be set")
    if pr is not None and (not _is_int(pr) or pr <= 0):
        _bad("pr must be a positive integer")
    if ref is not None and (not isinstance(ref, str) or not REF_RE.match(ref)):
        _bad("ref must be a branch name")
    for f in ("head", "tree", "base_commit", "template_blob"):
        if not isinstance(t[f], str) or not HEX40.match(t[f]):
            _bad("%s must be 40 lowercase hex" % f)
    for f in ("pipeline_root", "dag_root", "outcome_root"):
        if not isinstance(t[f], str) or not HEX64.match(t[f]):
            _bad("%s must be 64 lowercase hex" % f)
    if not isinstance(t["base_ref"], str) or not REF_RE.match(t["base_ref"]):
        _bad("base_ref must be a branch name")
    if not isinstance(t["platform"], str):
        _bad("platform must be a string")
    tc = t["toolchain"]
    if not isinstance(tc, dict) or set(tc) != set(TOOLCHAIN_FIELDS):
        _bad("toolchain must have exactly %s" % (TOOLCHAIN_FIELDS,))
    for f in ("toolchain_id", "host_toolchain", "hosttools"):
        if not isinstance(tc[f], str) or not HEX64.match(tc[f]):
            _bad("toolchain.%s must be 64 hex" % f)
    if tc["verus"] is not None and (not isinstance(tc["verus"], str) or not HEX64.match(tc["verus"])):
        _bad("toolchain.verus must be 64 hex or null")
    if not _is_int(t["nodes"]) or t["nodes"] <= 0:
        _bad("nodes must be a positive integer")
    if not isinstance(t["all_pass"], bool):
        _bad("all_pass must be a boolean")
    rel = t["release"]
    if rel is not None:
        if not isinstance(rel, dict) or set(rel) != set(RELEASE_FIELDS):
            _bad("release must be null or have exactly %s" % (RELEASE_FIELDS,))
        if not isinstance(rel["path"], str) or not rel["path"].startswith("$TARGET/"):
            _bad("release.path must start with $TARGET/")
        for f in ("sha256", "node"):
            if not isinstance(rel[f], str) or not HEX64.match(rel[f]):
                _bad("release.%s must be 64 hex" % f)
        if not _is_int(rel["size"]) or rel["size"] < 0:
            _bad("release.size must be a non-negative integer")
    if not isinstance(t["signer"], str) or not LOGIN_RE.match(t["signer"]):
        _bad("signer must be a GitHub login")
    if not isinstance(t["client"], str) or not t["client"].startswith("mbs/") or len(t["client"]) > 40:
        _bad("client must be mbs/<version>")
    if not isinstance(t["created_at"], str) or not TS_RE.match(t["created_at"]):
        _bad("created_at must be RFC 3339 UTC (…Z)")
    if not isinstance(t["nonce"], str) or not HEX32.match(t["nonce"]):
        _bad("nonce must be 32 hex")
    return t


def parse_token(raw):
    """bytes -> dict. Requires raw == cjson(parsed) (the signature covers exactly these bytes)."""
    if isinstance(raw, str):
        raw = raw.encode()
    if len(raw) > MAX_TOKEN_BYTES:
        _bad("token larger than %d bytes" % MAX_TOKEN_BYTES)
    try:
        t = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        _bad("token is not JSON: %s" % e)
    validate(t)
    if cjson(t) != raw:
        _bad("token bytes are not canonical JSON (sorted keys, no whitespace)")
    return t


def build_token(fields):
    validate(fields)
    return cjson(fields)
