"""Tree access abstraction (CONTRACT §5): the same T0 code runs over a local git commit (CLI) and over
GitHub's recursive trees API (server)."""
from mbs.common import git

try:
    from typing import Protocol
except ImportError:  # pragma: no cover
    Protocol = object

TREE_MODE = "040000"


class TreeSource(Protocol):
    def blob_id(self, path):
        """Object id (blob or tree) at path ("" = root tree) or None."""

    def read(self, path):
        """File content bytes."""

    def ls(self, prefix):
        """Recursive file paths under prefix ("" = all), sorted."""


def _under(path, prefix):
    if not prefix:
        return True
    p = prefix.rstrip("/")
    return path == p or path.startswith(p + "/")


class ListingTree:
    """entries: {path: (mode, sha)} for blobs AND trees, with "" -> ("040000", root tree sha).
    fetch(sha) -> bytes returns blob contents (cached here)."""

    def __init__(self, entries, fetch):
        self.entries = dict(entries)
        self.fetch = fetch
        self._cache = {}
        self._files = sorted(p for p, (mode, _) in self.entries.items()
                             if p and not mode.startswith("04") and mode != "160000")

    @classmethod
    def from_github(cls, tree_json, root_tree_sha, fetch):
        """tree_json = GET /repos/{o}/{r}/git/trees/{tree}?recursive=1 response."""
        if tree_json.get("truncated"):
            from mbs.token import TokenError
            raise TokenError("tree_too_large", "the head tree is too large for GitHub's trees API")
        entries = {"": (TREE_MODE, root_tree_sha)}
        for e in tree_json.get("tree", []):
            mode = e.get("mode") or (TREE_MODE if e.get("type") == "tree" else "100644")
            entries[e["path"]] = (mode, e["sha"])
        return cls(entries, fetch)

    def blob_id(self, path):
        e = self.entries.get(path.rstrip("/") if path else "")
        return e[1] if e else None

    def mode(self, path):
        e = self.entries.get(path)
        return e[0] if e else None

    def read(self, path):
        e = self.entries.get(path)
        if e is None or e[0].startswith("04"):
            raise FileNotFoundError(path)
        sha = e[1]
        if sha not in self._cache:
            self._cache[sha] = self.fetch(sha)
        return self._cache[sha]

    def ls(self, prefix=""):
        return [p for p in self._files if _under(p, prefix)]


class GitTree:
    """A commit of a local git repository."""

    def __init__(self, repo_dir, commit, timeout=120):
        self.repo = repo_dir
        self.commit = git(repo_dir, "rev-parse", commit + "^{commit}", timeout=timeout).decode().strip()
        root = git(repo_dir, "rev-parse", self.commit + "^{tree}", timeout=timeout).decode().strip()
        self.entries = {"": (TREE_MODE, root)}
        out = git(repo_dir, "ls-tree", "-r", "-t", "-z", "--full-tree", self.commit, timeout=timeout)
        for rec in out.split(b"\0"):
            if not rec:
                continue
            meta, _, path = rec.partition(b"\t")
            mode, _typ, sha = meta.decode().split()
            self.entries[path.decode("utf-8", "surrogateescape")] = (mode, sha)
        self._files = sorted(p for p, (mode, _) in self.entries.items()
                             if p and not mode.startswith("04") and mode != "160000")
        self._cache = {}

    @property
    def tree(self):
        return self.entries[""][1]

    def blob_id(self, path):
        e = self.entries.get(path.rstrip("/") if path else "")
        return e[1] if e else None

    def mode(self, path):
        e = self.entries.get(path)
        return e[0] if e else None

    def read(self, path):
        e = self.entries.get(path)
        if e is None or e[0].startswith("04"):
            raise FileNotFoundError(path)
        sha = e[1]
        if sha not in self._cache:
            self._cache[sha] = git(self.repo, "cat-file", "blob", sha)
        return self._cache[sha]

    def ls(self, prefix=""):
        return [p for p in self._files if _under(p, prefix)]



class DirTree:
    """A plain directory (in-container recorder: renders check commands from the synced source). Object ids
    are not computed (None): the host re-renders every node from GitTree before anything is hashed."""

    def __init__(self, root):
        import os
        self.root = root
        files = []
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d != ".git"]
            for fn in fns:
                files.append(os.path.relpath(os.path.join(dp, fn), root))
        self._files = sorted(files)

    def blob_id(self, path):
        return None

    def read(self, path):
        import os
        with open(os.path.join(self.root, path), "rb") as f:
            return f.read()

    def ls(self, prefix=""):
        return [p for p in self._files if _under(p, prefix)]
