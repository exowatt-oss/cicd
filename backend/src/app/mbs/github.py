"""GitHub reads/writes for MBS (Merkle Build Service).

Repository reads (PRs, commits, refs, trees, blobs, tarballs) and ``mbs/verify`` commit statuses use an
installation token of the GitHub App **exowatt-ci-failsafe** (statuses:write, contents:read), minted by
:class:`app.watcher.sources.GitHubApp` (installation looked up per repo owner). Without the App (local dev), reads
fall back to the caller's own GitHub token and statuses are skipped (logged).

Signing keys come from the public ``GET /users/<login>/ssh_signing_keys`` (cached 10 min; while GitHub errors the
last good copy is used for up to 24 h).
"""

from __future__ import annotations

import base64
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
import structlog

log = structlog.get_logger("mbs.github")

STATUS_CONTEXT = "mbs/verify"
MOVED = (301, 302, 307, 308)


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


AuthFn = Callable[[str], dict[str, str]]


class MbsGitHub:
    def __init__(
        self,
        api: str = "https://api.github.com",
        app_auth: AuthFn | None = None,
        *,
        http: httpx.Client | None = None,
        key_ttl_s: float = 600,
        key_stale_s: float = 86400,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.api = api.rstrip("/")
        self.app_auth = app_auth
        self.http = http or httpx.Client(timeout=15, follow_redirects=False)
        self.key_ttl_s, self.key_stale_s, self.clock = key_ttl_s, key_stale_s, clock
        self._keys: dict[str, tuple[float, list[dict]]] = {}
        self._lock = threading.Lock()
        self.calls = 0

    @property
    def can_post_status(self) -> bool:
        return self.app_auth is not None

    def _headers(self, repo: str | None, user_token: str | None) -> dict[str, str]:
        h = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "cicd.apps.exowatt.com (MBS)",
        }
        if self.app_auth is not None and repo:
            try:
                h.update(self.app_auth(repo))
                return h
            except Exception as e:  # noqa: BLE001 - fall back to the caller's token
                if not user_token:
                    # GitHub errors carry no secret (repo, endpoint, status): keep the reason readable
                    why = str(e) if "GitHubError" in type(e).__name__ else type(e).__name__
                    raise GitHubError(f"GitHub App token for {repo}: {why}", getattr(e, "status", None)) from None
        if user_token:
            h["Authorization"] = f"Bearer {user_token}"
        return h

    def _req(
        self,
        method: str,
        path: str,
        *,
        repo: str | None,
        user_token: str | None = None,
        ok404: bool = False,
        **kw: Any,
    ) -> httpx.Response | None:
        self.calls += 1
        try:
            r = self.http.request(method, f"{self.api}{path}", headers=self._headers(repo, user_token), **kw)
            if r.status_code == 403 and method == "GET" and user_token and self.app_auth is not None and repo:
                # the App's installation may lack this permission on the repo (e.g. pull requests: read); a read the
                # submitter's own token can make is still a GitHub fact about that repo
                self.calls += 1
                r = self.http.request(method, f"{self.api}{path}", headers=self._headers(None, user_token), **kw)
        except httpx.HTTPError as e:
            raise GitHubError(f"{method} {path}: {type(e).__name__}") from None
        if r.status_code == 404 and ok404:
            return None
        if r.status_code >= 300:
            raise GitHubError(f"{method} {path}: HTTP {r.status_code}", r.status_code)
        return r

    def _json(self, path: str, *, repo: str | None, user_token: str | None = None, ok404: bool = False, **kw):
        r = self._req("GET", path, repo=repo, user_token=user_token, ok404=ok404, **kw)
        return None if r is None else r.json()

    # ------------------------------------------------------------------ signing keys
    def signing_keys(self, login: str, *, repo: str | None = None, user_token: str | None = None) -> list[dict]:
        """``[{id, key, title, created_at}]`` of the login's GitHub SSH signing keys (cached)."""
        k = login.lower()
        now = self.clock()
        with self._lock:
            hit = self._keys.get(k)
        if hit and now - hit[0] < self.key_ttl_s:
            return hit[1]
        try:
            data = self._json(
                f"/users/{login}/ssh_signing_keys",
                repo=repo,
                user_token=user_token,
                params={"per_page": 100},
                ok404=True,
            )
            keys = [
                {"id": x.get("id"), "key": x.get("key", ""), "title": x.get("title"), "created_at": x.get("created_at")}
                for x in (data or [])
                if isinstance(x, dict)
            ]
        except GitHubError:
            if hit and now - hit[0] < self.key_stale_s:
                log.warning("signing_keys_stale", login=login)
                return hit[1]
            raise
        with self._lock:
            self._keys[k] = (now, keys)
        return keys

    # ------------------------------------------------------------------ repository reads
    def pull(self, repo: str, pr: int, user_token: str | None = None) -> dict | None:
        return self._json(f"/repos/{repo}/pulls/{pr}", repo=repo, user_token=user_token, ok404=True)

    def branch_head(self, repo: str, branch: str, user_token: str | None = None) -> str | None:
        d = self._json(f"/repos/{repo}/git/ref/heads/{branch}", repo=repo, user_token=user_token, ok404=True)
        if not d:
            return None
        obj = d.get("object") or {}
        return obj.get("sha")

    def commit_tree(self, repo: str, sha: str, user_token: str | None = None) -> str | None:
        d = self._json(f"/repos/{repo}/git/commits/{sha}", repo=repo, user_token=user_token, ok404=True)
        return None if not d else (d.get("tree") or {}).get("sha")

    def file_at(self, repo: str, ref: str, path: str, user_token: str | None = None) -> tuple[str, bytes] | None:
        """(blob id, content) of ``path`` at ``ref``, or None if absent."""
        d = self._json(
            f"/repos/{repo}/contents/{path}", repo=repo, user_token=user_token, ok404=True, params={"ref": ref}
        )
        if not d or not isinstance(d, dict) or d.get("type") != "file":
            return None
        content = d.get("content")
        if d.get("encoding") == "base64" and content is not None:
            raw = base64.b64decode(content)
        else:
            raw = self.blob(repo, d["sha"], user_token=user_token)
        return d["sha"], raw

    def tree(self, repo: str, tree_sha: str, user_token: str | None = None) -> dict:
        d = self._json(
            f"/repos/{repo}/git/trees/{tree_sha}", repo=repo, user_token=user_token, params={"recursive": "1"}
        )
        return d or {}

    def blob(self, repo: str, sha: str, user_token: str | None = None) -> bytes:
        d = self._json(f"/repos/{repo}/git/blobs/{sha}", repo=repo, user_token=user_token)
        if d.get("encoding") == "base64":
            return base64.b64decode(d.get("content") or "")
        return (d.get("content") or "").encode()

    def tarball(self, repo: str, sha: str, user_token: str | None = None, max_bytes: int = 512 << 20) -> bytes:
        # GitHub answers the tarball endpoint with a 302 to codeload.github.com (a signed, short-lived URL);
        # _req treats any 3xx as an error, so make the first request here and follow at most 3 hops by hand,
        # without the API credentials (the Location URL carries its own token).
        self.calls += 1
        try:
            r = self.http.get(
                f"{self.api}/repos/{repo}/tarball/{sha}", headers=self._headers(repo, user_token), timeout=120
            )
        except httpx.HTTPError as e:
            raise GitHubError(f"tarball {repo}@{sha[:12]}: {type(e).__name__}") from None
        hops = 0
        while r is not None and r.status_code in MOVED and hops < 3:
            loc = r.headers.get("location", "")
            try:
                r = self.http.get(loc, timeout=120)
            except httpx.HTTPError as e:
                raise GitHubError(f"tarball {repo}@{sha[:12]}: {type(e).__name__}") from None
            hops += 1
        if r is None or r.status_code >= 300:
            raise GitHubError(f"tarball {repo}@{sha[:12]}: HTTP {getattr(r, 'status_code', '?')}")
        if len(r.content) > max_bytes:
            raise GitHubError("tarball too large")
        return r.content

    # ------------------------------------------------------------------ release assets (MBS tool mirror)
    def releases(self, repo: str, user_token: str | None = None) -> list[dict]:
        """The newest 100 releases of ``repo`` (drafts included for an App with contents access)."""
        d = self._json(f"/repos/{repo}/releases", repo=repo, user_token=user_token, params={"per_page": 100})
        return [r for r in (d or []) if isinstance(r, dict)]

    def release_asset(self, repo: str, asset_id: int, max_bytes: int = 1 << 30) -> bytes:
        """Bytes of one release asset. GitHub answers with a 302 to a signed download URL, which is followed by hand
        without the API credentials (like ``tarball``)."""
        self.calls += 1
        h = dict(self._headers(repo, None), Accept="application/octet-stream")
        try:
            r = self.http.get(f"{self.api}/repos/{repo}/releases/assets/{int(asset_id)}", headers=h, timeout=600)
            hops = 0
            while r.status_code in MOVED and hops < 3:
                r = self.http.get(r.headers.get("location", ""), timeout=600)
                hops += 1
        except httpx.HTTPError as e:
            raise GitHubError(f"release asset {repo}#{asset_id}: {type(e).__name__}") from None
        if r.status_code >= 300:
            raise GitHubError(f"release asset {repo}#{asset_id}: HTTP {r.status_code}", r.status_code)
        if len(r.content) > max_bytes:
            raise GitHubError("release asset too large")
        return r.content

    # ------------------------------------------------------------------ statuses
    def post_status(self, repo: str, sha: str, state: str, description: str, url: str) -> bool:
        if self.app_auth is None:
            log.info("status_skipped_no_app", repo=repo, sha=sha[:12], state=state)
            return False
        body = {"state": state, "context": STATUS_CONTEXT, "description": description[:140], "target_url": url}
        self._req("POST", f"/repos/{repo}/statuses/{sha}", repo=repo, json=body)
        return True

    # ------------------------------------------------------------------ caller identity extras
    def login_for_email(self, email: str, repo: str | None) -> str | None:
        """The GitHub login whose commits carry this author e-mail (``GET /search/commits``). GitHub attributes a
        commit's author e-mail to an account only when the account has verified that e-mail, so this links an SSO
        e-mail to a login even when the login shows no Exowatt e-mail. ``repo`` picks the App installation."""
        r = self._json("/search/commits", repo=repo, params={"q": f"author-email:{email}", "per_page": 20}, timeout=5)
        logins = [((i or {}).get("author") or {}).get("login") for i in (r or {}).get("items") or []]
        logins = [x for x in logins if isinstance(x, str) and x]
        return max(sorted(set(logins)), key=logins.count) if logins else None

    def exowatt_emails(self, login: str, user_token: str, orgs: list[str], domains: tuple[str, ...]) -> list[str]:
        """Best-effort: the caller's e-mails in Exowatt domains (GraphQL organizationVerifiedDomainEmails,
        public /user e-mail). Used only to show a person their own keys in the UI."""
        out: list[str] = []
        for org in orgs:
            q = {
                "query": "query($l:String!,$o:String!){user(login:$l){organizationVerifiedDomainEmails(login:$o)}}",
                "variables": {"l": login, "o": org},
            }
            try:
                r = self.http.post(f"{self.api}/graphql", json=q, headers=self._headers(None, user_token), timeout=5)
                if r.status_code == 200:
                    emails = (((r.json() or {}).get("data") or {}).get("user") or {}).get(
                        "organizationVerifiedDomainEmails"
                    ) or []
                    out += [e for e in emails if isinstance(e, str)]
            except (httpx.HTTPError, ValueError):
                pass
            if out:
                break
        if not out:
            try:
                r = self.http.get(f"{self.api}/user", headers=self._headers(None, user_token), timeout=5)
                if r.status_code == 200 and isinstance((r.json() or {}).get("email"), str):
                    out.append(r.json()["email"])
            except (httpx.HTTPError, ValueError):
                pass
        return sorted({e.lower() for e in out if e.lower().endswith(domains)})
