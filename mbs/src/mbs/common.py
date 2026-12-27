"""Hashing, canonical JSON, RFC 6962 Merkle trees (MTH, multiproofs, consistency proofs), path
normalisation, a local content-addressed store and git helpers.  Stdlib only; Python >= 3.9."""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile

EMPTY_ROOT = hashlib.sha256(b"").hexdigest()
PLACEHOLDERS = ("$TARGET", "$CARGO_HOME", "$WS", "$TOOLCHAIN")


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def cjson(obj):
    """Canonical JSON bytes: sorted keys, separators (",", ":"), ensure_ascii=False, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def H(obj):
    return sha256_bytes(cjson(obj))


def git_blob_id(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def write_json(path, obj, indent=None):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp%d" % os.getpid()
    with open(tmp, "w") as f:
        json.dump(obj, f, sort_keys=True, indent=indent)
    os.replace(tmp, path)


def read_json(path):
    with open(path) as f:
        return json.load(f)


# ---------------------------------------------------------------- Merkle (RFC 6962)
def leaf_hash(data_hex):
    return hashlib.sha256(b"\x00" + bytes.fromhex(data_hex)).digest()


def node_hash(left, right):
    return hashlib.sha256(b"\x01" + left + right).digest()


def _split(n):
    """Largest power of two strictly smaller than n (n >= 2)."""
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def _mth(leaves, lo, hi):
    n = hi - lo
    if n == 1:
        return leaves[lo]
    k = _split(n)
    return node_hash(_mth(leaves, lo, lo + k), _mth(leaves, lo + k, hi))


def mth(leaves):
    """leaves: list of 32-byte leaf hashes -> root bytes (sha256('') for the empty tree)."""
    if not leaves:
        return hashlib.sha256(b"").digest()
    return _mth(leaves, 0, len(leaves))


def merkle_root_hex(leaf_data_hexes):
    return mth([leaf_hash(x) for x in leaf_data_hexes]).hex()


def kv_leaf(key, out):
    """Ledger/DAG leaf data: sha256(bytes(key) || bytes(output)) as hex."""
    return sha256_bytes(bytes.fromhex(key) + bytes.fromhex(out))


def multiproof(leaves, wanted):
    """leaves: leaf hashes; wanted: indices. Returns hex hashes of every maximal subtree containing
    no wanted leaf, in DFS (left-to-right) order."""
    proof = []
    wanted = sorted(set(wanted))

    def rec(lo, hi, ws):
        if not ws:
            proof.append(_mth(leaves, lo, hi).hex())
            return
        if hi - lo == 1:
            return
        mid = lo + _split(hi - lo)
        rec(lo, mid, [w for w in ws if w < mid])
        rec(mid, hi, [w for w in ws if w >= mid])

    if leaves:
        rec(0, len(leaves), wanted)
    return proof


def verify_multiproof(root_hex, size, known, proof):
    """known: {index: leaf_hash_bytes}; proof: list of hex. True iff it rebuilds root_hex."""
    idxs = sorted(known)
    if size <= 0 or not idxs or any(i < 0 or i >= size for i in idxs):
        return False
    it = iter(proof)

    def rec(lo, hi, ws):
        if not ws:
            return bytes.fromhex(next(it))
        if hi - lo == 1:
            return known[lo]
        mid = lo + _split(hi - lo)
        return node_hash(rec(lo, mid, [w for w in ws if w < mid]), rec(mid, hi, [w for w in ws if w >= mid]))

    try:
        got = rec(0, size, idxs)
        extra = next(it, None)
    except (StopIteration, ValueError):
        return False
    return extra is None and got.hex() == root_hex


def consistency_proof(leaves, m):
    """RFC 6962 §2.1.2 PROOF(m, D[n]) as a list of hex hashes (0 < m <= n)."""
    n = len(leaves)
    if not 0 < m <= n:
        raise ValueError("consistency proof needs 0 < m <= n (m=%d n=%d)" % (m, n))
    out = []

    def sub(m_, lo, hi, b):
        n_ = hi - lo
        if m_ == n_:
            if not b:
                out.append(_mth(leaves, lo, hi).hex())
            return
        k = _split(n_)
        if m_ <= k:
            sub(m_, lo, lo + k, b)
            out.append(_mth(leaves, lo + k, hi).hex())
        else:
            sub(m_ - k, lo + k, hi, False)
            out.append(_mth(leaves, lo, lo + k).hex())

    sub(m, 0, n, True)
    return out


def verify_consistency(m, n, root_m, root_n, proof):
    """RFC 9162 §2.1.4.2 verification of a consistency proof between tree sizes m <= n."""
    try:
        path = [bytes.fromhex(p) for p in proof]
        rm, rn = bytes.fromhex(root_m), bytes.fromhex(root_n)
    except (ValueError, TypeError):
        return False
    if m < 0 or m > n:
        return False
    if m == n:
        return not path and rm == rn
    if m == 0:
        return not path
    if m & (m - 1) == 0:          # m is a power of two: the first subtree is the old root itself
        path = [rm] + path
    if not path:
        return False
    fn, sn = m - 1, n - 1
    while fn & 1:
        fn >>= 1
        sn >>= 1
    fr = sr = path[0]
    for c in path[1:]:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            fr = node_hash(c, fr)
            sr = node_hash(c, sr)
            if not fn & 1:
                while fn and not fn & 1:
                    fn >>= 1
                    sn >>= 1
        else:
            sr = node_hash(sr, c)
        fn >>= 1
        sn >>= 1
    return fr == rm and sr == rn and sn == 0


def inclusion_proof(leaves, i):
    """Audit path for leaf i (RFC 6962 §2.1.1) as hex list."""
    return multiproof(leaves, [i])


# ---------------------------------------------------------------- path normalisation
class Roots:
    """Maps absolute roots <-> placeholders ($TARGET, $CARGO_HOME, $WS, $TOOLCHAIN). Longest prefix wins."""

    def __init__(self, **kw):
        self.m = {("$" + k): os.path.realpath(v) if v else v for k, v in kw.items() if v}

    def norm(self, s):
        if not isinstance(s, str):
            return s
        for ph, p in sorted(self.m.items(), key=lambda kv: -len(kv[1])):
            if p and p in s:
                s = s.replace(p, ph)
        return s

    def denorm(self, s):
        if not isinstance(s, str):
            return s
        for ph, p in sorted(self.m.items(), key=lambda kv: -len(kv[0])):
            s = s.replace(ph, p)
        return s


# ---------------------------------------------------------------- local CAS (raw bytes, name = sha256)
class CAS:
    def __init__(self, root):
        self.root = root
        os.makedirs(root, exist_ok=True)

    def path(self, h):
        return os.path.join(self.root, h[:2], h)

    def has(self, h):
        return os.path.exists(self.path(h))

    def put_file(self, src, h=None):
        h = h or sha256_file(src)
        dst = self.path(h)
        if not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + ".tmp%d" % os.getpid()
            shutil.copyfile(src, tmp)
            os.chmod(tmp, 0o444)
            os.replace(tmp, dst)
        return h

    def put_bytes(self, b):
        h = sha256_bytes(b)
        dst = self.path(h)
        if not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + ".tmp%d" % os.getpid()
            with open(tmp, "wb") as f:
                f.write(b)
            os.chmod(tmp, 0o444)
            os.replace(tmp, dst)
        return h

    def get_bytes(self, h, verify=True):
        with open(self.path(h), "rb") as f:
            b = f.read()
        if verify and sha256_bytes(b) != h:
            raise ValueError("blob_hash: CAS blob %s corrupt/swapped" % h[:12])
        return b

    def size(self, h):
        return os.path.getsize(self.path(h))


def materialize(cas_list, h, dst, verify=True, mode=None):
    """Place blob h at dst (hard link when possible), verifying its hash."""
    for cas in cas_list:
        p = cas.path(h)
        if os.path.exists(p):
            if verify and sha256_file(p) != h:
                raise ValueError("blob_hash: blob %s does not hash to its name (swapped)" % h[:12])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.lexists(dst):
                os.unlink(dst)
            try:
                os.link(p, dst)
            except OSError:
                shutil.copyfile(p, dst)
            if mode is not None and (mode & 0o111) and not (os.stat(dst).st_mode & 0o111):
                os.chmod(p, 0o555)   # keep the hard link (copying an executable races with exec: ETXTBSY)
            return
    raise FileNotFoundError("blob %s not available in any CAS" % h[:12])


# ---------------------------------------------------------------- digests of directory trees
def tree_digest(root, skip=()):
    items = []
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if os.path.join(dp, d) not in skip)
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            if os.path.islink(p):
                items.append((os.path.relpath(p, root), "L:" + os.readlink(p)))
            elif os.path.isfile(p):
                items.append((os.path.relpath(p, root), sha256_file(p)))
    return H(items)


# ---------------------------------------------------------------- git (CLI side)
def git_env():
    return dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")


def git(repo, *args, inp=None, timeout=120):
    r = subprocess.run(["git", "-C", repo] + list(args), input=inp, capture_output=True, timeout=timeout,
                       env=git_env())
    if r.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), r.stderr.decode(errors="replace").strip()))
    return r.stdout


def git_extract(repo, commit, paths, dest, timeout=600):
    """git archive <commit> <paths> | tar -x -C dest."""
    os.makedirs(dest, exist_ok=True)
    p1 = subprocess.Popen(["git", "-C", repo, "archive", "--format=tar", commit] + list(paths),
                          stdout=subprocess.PIPE, env=git_env())
    p2 = subprocess.run(["tar", "-x", "-m", "-C", dest], stdin=p1.stdout, timeout=timeout)
    p1.stdout.close()
    if p1.wait(timeout=timeout) != 0 or p2.returncode != 0:
        raise RuntimeError("git archive/extract failed for %s %s" % (commit, paths))


def mkdtemp(base, prefix):
    os.makedirs(base, exist_ok=True)
    return tempfile.mkdtemp(prefix=prefix, dir=base)
