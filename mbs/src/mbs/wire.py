"""Wire objects: nodes_bin (sorted key||output pairs), dag_root v1, frontier bundle (CONTRACT §5, §6)."""
import gzip
import io
import json
import re

from mbs import PROTOCOL
from mbs.common import cjson, kv_leaf, leaf_hash, mth

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _check_pair(k, o):
    if not (isinstance(k, str) and isinstance(o, str) and _HEX64.match(k) and _HEX64.match(o)):
        raise ValueError("node pairs must be 64-hex (key, output) strings")


def pack_nodes(pairs):
    """[(key, output)] -> bytes: sorted by key, 64 bytes per node. ValueError on bad hex / duplicate keys."""
    ps = sorted(pairs)
    out = bytearray()
    prev = None
    for k, o in ps:
        _check_pair(k, o)
        if k == prev:
            raise ValueError("duplicate node key %s" % k[:12])
        prev = k
        out += bytes.fromhex(k) + bytes.fromhex(o)
    return bytes(out)


def unpack_nodes(b):
    """bytes -> [(key, output)]. ValueError if the length is not a multiple of 64 or keys are not
    strictly ascending (unsorted or duplicate)."""
    if len(b) % 64:
        raise ValueError("nodes_bin length %d is not a multiple of 64" % len(b))
    out = []
    prev = None
    for i in range(0, len(b), 64):
        k, o = b[i:i + 32], b[i + 32:i + 64]
        if prev is not None and k <= prev:
            raise ValueError("nodes_bin keys not strictly ascending at node %d" % (i // 64))
        prev = k
        out.append((k.hex(), o.hex()))
    return out


def dag_root(pairs):
    """v1 dag_root: RFC 6962 MTH over leaf_hash(kv_leaf(key, output)) with nodes sorted by key."""
    ps = sorted(pairs)
    return mth([leaf_hash(kv_leaf(k, o)) for k, o in ps]).hex()


def pack_frontier(nodes):
    """Frontier bundle: gzip(level 6, mtime 0) of cjson {"v": "mbs/1", "nodes": [...]}."""
    return gzip.compress(cjson({"v": PROTOCOL, "nodes": list(nodes)}), 6, mtime=0)


def gunzip_limited(b, max_bytes):
    with gzip.GzipFile(fileobj=io.BytesIO(b)) as g:
        data = g.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("decompressed payload exceeds %d bytes" % max_bytes)
    return data


def unpack_frontier(b, max_bytes=256 << 20):
    try:
        data = gunzip_limited(b, max_bytes)
        d = json.loads(data)
    except (OSError, EOFError, ValueError) as e:
        raise ValueError("frontier bundle is not gzip(cjson): %s" % e)
    if not isinstance(d, dict) or d.get("v") != PROTOCOL or not isinstance(d.get("nodes"), list):
        raise ValueError("frontier bundle must be {\"v\": \"mbs/1\", \"nodes\": [...]}")
    if any(not isinstance(n, dict) for n in d["nodes"]):
        raise ValueError("frontier nodes must be objects")
    return d["nodes"]


def gzip_blob(raw):
    """CAS blob body: gzip level 1 of the raw bytes (object key cas/<sha256(raw)>)."""
    return gzip.compress(raw, 1, mtime=0)
