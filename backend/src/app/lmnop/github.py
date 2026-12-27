"""GitHub App client for LMNOP (App id ``LMNOP_APP_ID``, key ``LMNOP_APP_KEY_B64``).

Mirrors the watcher's exowatt-ci-failsafe client: an RS256 App JWT finds each repo
owner's installation with ``GET /repos/{owner}/{repo}/installation`` (cached per
owner), and installation tokens are minted per installation and cached until five
minutes before they expire. Tokens are never logged or written anywhere.
"""

from __future__ import annotations

import base64
import threading
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
import jwt

from app.config import Settings


class GitHubError(RuntimeError):
    pass


class NotInstalled(GitHubError):
    pass


def _parse_ts(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class LmnopGitHub:
    TOKEN_MARGIN_S = 300.0

    def __init__(
        self,
        api: str,
        app_id: str,
        key_pem: str,
        slug: str,
        *,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self.api = api.rstrip("/")
        self.app_id = app_id
        self.slug = slug
        self._key = key_pem
        self._lock = threading.RLock()
        self._installations: dict[str, int] = {}
        self._tokens: dict[int, tuple[str, float]] = {}
        self._http = httpx.Client(
            timeout=timeout,
            transport=transport,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "cicd-lmnop",
            },
        )

    @classmethod
    def from_settings(cls, settings: Settings, **kw: Any) -> LmnopGitHub | None:
        """None when the App is not configured (empty id or key)."""
        key_b64 = settings.lmnop_app_key_b64.get_secret_value().strip()
        if not settings.lmnop_app_id.strip() or not key_b64:
            return None
        try:
            pem = base64.b64decode(key_b64).decode()
        except ValueError as e:
            raise GitHubError("LMNOP_APP_KEY_B64 is not valid base64") from e
        return cls(settings.github_api_url, settings.lmnop_app_id.strip(), pem, settings.lmnop_app_slug, **kw)

    @property
    def bot_login(self) -> str:
        return f"{self.slug}[bot]"

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------------ auth

    def _jwt(self) -> str:
        now = int(time.time())
        try:
            return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": self.app_id}, self._key, algorithm="RS256")
        except (ValueError, TypeError, jwt.PyJWTError) as e:
            raise GitHubError(f"LMNOP App key unusable: {type(e).__name__}") from e

    def _app_request(self, method: str, path: str) -> httpx.Response:
        r = self._http.request(method, self.api + path, headers={"Authorization": f"Bearer {self._jwt()}"})
        return r

    def installation_id(self, repo: str) -> int:
        owner = repo.split("/", 1)[0].lower()
        with self._lock:
            if owner in self._installations:
                return self._installations[owner]
            r = self._app_request("GET", f"/repos/{repo}/installation")
            if r.status_code == 404:
                raise NotInstalled(f"the {self.slug} App is not installed on {repo}")
            if r.status_code >= 400:
                raise GitHubError(f"installation lookup for {repo}: HTTP {r.status_code}")
            self._installations[owner] = int(r.json()["id"])
            return self._installations[owner]

    def token(self, repo: str) -> str:
        """Installation token for the repo's owner (cached until 5 min before expiry)."""
        inst = self.installation_id(repo)
        with self._lock:
            hit = self._tokens.get(inst)
            if hit and hit[1] - self.TOKEN_MARGIN_S > time.time():
                return hit[0]
            r = self._app_request("POST", f"/app/installations/{inst}/access_tokens")
            if r.status_code >= 400:
                raise GitHubError(f"token mint for installation {inst}: HTTP {r.status_code}")
            body = r.json()
            expires = _parse_ts(body.get("expires_at")) or (time.time() + 3600)
            self._tokens[inst] = (body["token"], expires)
            return body["token"]

    def token_expires_at(self, repo: str) -> float | None:
        hit = self._tokens.get(self._installations.get(repo.split("/", 1)[0].lower(), -1))
        return hit[1] if hit else None

    # ------------------------------------------------------------------ REST

    def request(
        self, method: str, repo: str, path: str, *, params: dict | None = None, json: Any = None, ok404: bool = False
    ) -> Any:
        r = self._http.request(
            method,
            self.api + path,
            params=params,
            json=json,
            headers={"Authorization": f"Bearer {self.token(repo)}"},
        )
        if r.status_code == 404 and ok404:
            return None
        if r.status_code >= 400:
            msg = ""
            try:
                msg = str(r.json().get("message", ""))[:200]
            except ValueError:
                pass
            raise GitHubError(f"{method} {path}: HTTP {r.status_code} {msg}".strip())
        return r.json() if r.content else None

    def get(self, repo: str, path: str, **kw: Any) -> Any:
        return self.request("GET", repo, path, **kw)

    def repo_info(self, repo: str) -> dict[str, Any]:
        """Canonical name (follows renames), archived flag and default branch."""
        d = self.get(repo, f"/repos/{repo}")
        return {
            "full_name": d.get("full_name") or repo,
            "archived": bool(d.get("archived")),
            "disabled": bool(d.get("disabled")),
            "default_branch": d.get("default_branch") or "main",
        }

    def bot_prs(self, repo: str, *, state: str = "open", pages: int = 3) -> list[dict[str, Any]]:
        """PRs on ``repo`` authored by this App's bot (newest first)."""
        out: list[dict[str, Any]] = []
        for page in range(1, pages + 1):
            rows = (
                self.get(
                    repo,
                    f"/repos/{repo}/pulls",
                    params={"state": state, "sort": "created", "direction": "desc", "per_page": 100, "page": page},
                )
                or []
            )
            out.extend(r for r in rows if (r.get("user") or {}).get("login", "").lower() == self.bot_login.lower())
            if len(rows) < 100:
                break
        return out

    def create_pr(self, repo: str, *, head: str, base: str, title: str, body: str) -> dict[str, Any]:
        return self.request(
            "POST",
            repo,
            f"/repos/{repo}/pulls",
            json={"title": title, "head": head, "base": base, "body": body, "maintainer_can_modify": True},
        )

    def pr(self, repo: str, number: int) -> dict[str, Any] | None:
        return self.get(repo, f"/repos/{repo}/pulls/{number}", ok404=True)

    def behind_by(self, repo: str, base: str, head_sha: str) -> int:
        """Commits on ``base`` that ``head_sha`` does not contain yet."""
        d = self.get(repo, f"/repos/{repo}/compare/{base}...{head_sha}") or {}
        return int(d.get("behind_by") or 0)

    def update_branch(self, repo: str, number: int, head_sha: str) -> None:
        """Merge the base branch into the PR branch (GitHub's "Update branch"); CI reruns."""
        self.request("PUT", repo, f"/repos/{repo}/pulls/{number}/update-branch", json={"expected_head_sha": head_sha})

    def merge_pr(self, repo: str, number: int, head_sha: str) -> str:
        """Merge the PR at exactly ``head_sha``: squash, else merge commit, else rebase (whichever
        the repo allows). Returns the method used; raises GitHubError when GitHub refuses."""
        last: GitHubError | None = None
        for method in ("squash", "merge", "rebase"):
            try:
                self.request(
                    "PUT", repo, f"/repos/{repo}/pulls/{number}/merge", json={"sha": head_sha, "merge_method": method}
                )
                return method
            except GitHubError as e:
                last = e
                if "not allowed" not in str(e).lower():
                    raise
        raise last or GitHubError(f"{repo}#{number}: no merge method allowed")

    def comment(self, repo: str, number: int, body: str) -> None:
        """A comment on the PR's conversation (the issues endpoint; pull_requests:write covers it)."""
        self.request("POST", repo, f"/repos/{repo}/issues/{number}/comments", json={"body": body})

    def close_pr(self, repo: str, number: int) -> None:
        self.request("PATCH", repo, f"/repos/{repo}/pulls/{number}", json={"state": "closed"})

    def delete_branch(self, repo: str, branch: str) -> None:
        """Delete ``refs/heads/<branch>``; a branch that is already gone is fine."""
        try:
            self.request("DELETE", repo, f"/repos/{repo}/git/refs/heads/{quote(branch, safe='/')}", ok404=True)
        except GitHubError as e:
            if "reference does not exist" not in str(e).lower():
                raise

    def ci_state(self, repo: str, sha: str) -> str | None:
        """success / failure / pending from commit statuses + check runs; None if no CI reported."""
        states: list[str] = []
        st = self.get(repo, f"/repos/{repo}/commits/{sha}/status", ok404=True) or {}
        if st.get("total_count"):
            states.append({"error": "failure"}.get(st.get("state"), st.get("state") or "pending"))
        checks = self.get(repo, f"/repos/{repo}/commits/{sha}/check-runs", params={"per_page": 100}, ok404=True) or {}
        for c in checks.get("check_runs") or []:
            if c.get("status") != "completed":
                states.append("pending")
            elif c.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required", "startup_failure"):
                states.append("failure")
            else:
                states.append("success")
        if not states:
            return None
        if "failure" in states:
            return "failure"
        if "pending" in states:
            return "pending"
        return "success"

    def bot_identity(self, repo: str) -> dict[str, str]:
        """git author identity of the App bot (the noreply address GitHub attributes)."""
        u = self.get(repo, f"/users/{self.bot_login}", ok404=True) or {}
        uid = u.get("id")
        email = (
            f"{uid}+{self.bot_login}@users.noreply.github.com" if uid else f"{self.bot_login}@users.noreply.github.com"
        )
        return {"name": self.bot_login, "email": email}


def created_day(pr: dict[str, Any]) -> str | None:
    ts = _parse_ts(pr.get("created_at"))
    return datetime.fromtimestamp(ts, tz=UTC).date().isoformat() if ts else None
