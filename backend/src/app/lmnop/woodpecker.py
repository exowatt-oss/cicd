"""Read-only Woodpecker client for LMNOP (GET only; never logs the token).

LMNOP never changes Woodpecker: it lists repos, pages pipelines back to the
window start, reads pipeline details, and reads failing step logs. A small
retry absorbs the occasional TLS reset from the CI edge.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from app.analytics.collect import log_lines


class WoodpeckerError(RuntimeError):
    pass


class Woodpecker:
    def __init__(self, base_url: str, token: str, *, timeout: float = 30.0, workers: int = 6):
        if not base_url or not token:
            raise WoodpeckerError("WOODPECKER_URL / WOODPECKER_TOKEN not configured")
        self.base = base_url.rstrip("/")
        self.workers = workers
        self._http = httpx.Client(
            base_url=self.base + "/api",
            timeout=timeout,
            headers={"Authorization": f"Bearer {token}", "User-Agent": "cicd-lmnop"},
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Woodpecker:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        last: Exception | None = None
        for attempt in range(4):
            try:
                r = self._http.get(path, params=params)
            except httpx.HTTPError as e:
                last = e
                time.sleep(0.5 * (attempt + 1))
                continue
            if r.status_code in (502, 503, 504):
                last = WoodpeckerError(f"GET {path}: HTTP {r.status_code}")
                time.sleep(0.5 * (attempt + 1))
                continue
            if r.status_code == 404:
                return None
            if r.status_code >= 400:
                raise WoodpeckerError(f"GET {path}: HTTP {r.status_code}")
            return r.json()
        raise WoodpeckerError(f"GET {path}: {type(last).__name__ if last else 'failed'}")

    def repos(self) -> list[dict[str, Any]]:
        """Every repo the token can see that is active in Woodpecker."""
        rows = self._get("/user/repos", {"all": "true"}) or []
        return [r for r in rows if r.get("active", True)]

    def repo(self, full_name: str) -> dict[str, Any] | None:
        owner, name = full_name.split("/", 1)
        return self._get("/repos/lookup/" + f"{owner}/{name}")

    def pipelines_since(
        self, repo_id: int, since_epoch: float, *, per_page: int = 50, max_pages: int = 40
    ) -> list[dict]:
        out: list[dict] = []
        for page in range(1, max_pages + 1):
            items = self._get(f"/repos/{repo_id}/pipelines", {"page": page, "perPage": per_page}) or []
            out.extend(p for p in items if (p.get("created") or 0) >= since_epoch)
            if len(items) < per_page or min((p.get("created") or 0) for p in items) < since_epoch:
                break
        return out

    def pipeline(self, repo_id: int, number: int) -> dict[str, Any] | None:
        return self._get(f"/repos/{repo_id}/pipelines/{number}")

    def step_log(self, repo_id: int, number: int, step_id: int) -> list[str]:
        return log_lines(self._get(f"/repos/{repo_id}/logs/{number}/{step_id}") or [])

    def map(self, fn: Callable[[Any], Any], items: list[Any]) -> list[Any]:
        """Bounded-parallel map (httpx.Client is thread-safe)."""
        if not items:
            return []
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            return list(ex.map(fn, items))
