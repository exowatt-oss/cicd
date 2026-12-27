"""In-memory MBS (Merkle Build Service) store: same interface as :class:`app.mbs.store.PgStore`.

Used by ``CICD_DEMO_MODE`` (seeded from ``fixtures/demo.json``) and by unit tests. ``tx()`` takes a re-entrant
lock so an acceptance is atomic with respect to other threads; callers validate before they write, so there is
no rollback.
"""

from __future__ import annotations

import copy
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from app.mbs.store import ACTIVE, EMPTY_ROOT


def _now() -> datetime:
    return datetime.now(UTC)


class MemStore:
    kind = "memory"

    def __init__(self):
        self._lock = threading.RLock()
        self.config: dict[str, Any] = {}
        self.repos_: dict[str, dict] = {}
        self.keys: dict[str, dict] = {}
        self.subs: dict[str, dict] = {}
        self.subnodes: dict[str, dict[str, dict]] = {}
        self.head = (0, EMPTY_ROOT)
        self.leaves: list[dict] = []
        self.leaf_idx: dict[str, int] = {}
        self.tree_heads_: dict[int, dict] = {}
        self.nodes: dict[str, tuple[dict, str]] = {}
        self.objects: dict[str, dict] = {}
        self.jobs: dict[str, dict] = {}
        self.artifacts: dict[tuple[str, str, str], dict] = {}
        self.events_: list[dict] = []
        self.leases: dict[str, tuple[str, datetime]] = {}
        self.clients: dict[str, dict] = {}
        self._seq = 0

    @contextmanager
    def tx(self) -> Iterator[MemStore]:
        with self._lock:
            yield self

    def migrate(self) -> None:
        return None

    # ------------------------------------------------------------------ config
    def config_get(self, k: str) -> Any:
        with self._lock:
            return copy.deepcopy(self.config.get(k))

    def config_setdefault(self, k: str, v: Any) -> Any:
        with self._lock:
            self.config.setdefault(k, copy.deepcopy(v))
            return copy.deepcopy(self.config[k])

    # ------------------------------------------------------------------ repos
    def _repo_key(self, repo: str) -> str | None:
        for k in self.repos_:
            if k.lower() == repo.lower():
                return k
        return None

    def repos(self) -> list[dict]:
        with self._lock:
            return [dict(self.repos_[k]) for k in sorted(self.repos_)]

    def repo(self, repo: str) -> dict | None:
        with self._lock:
            k = self._repo_key(repo)
            return dict(self.repos_[k]) if k else None

    def put_repo(self, repo: str, enabled: bool, base_branch: str, artifact_deploy: bool, actor: str) -> dict:
        with self._lock:
            name = self._repo_key(repo) or repo
            row = {
                "repo": name,
                "enabled": enabled,
                "base_branch": base_branch,
                "artifact_deploy": artifact_deploy,
                "updated_by": actor,
                "updated_at": _now(),
            }
            self.repos_[name] = row
            self.event(
                actor,
                "repo_update",
                repo=name,
                detail={"enabled": enabled, "base_branch": base_branch, "artifact_deploy": artifact_deploy},
            )
            return dict(row)

    # ------------------------------------------------------------------ signing keys
    def keys_add(self, row: dict) -> tuple[dict, bool]:
        with self._lock:
            for k in self.keys.values():
                if (
                    k["login"].lower() == row["login"].lower()
                    and k["fingerprint"] == row["fingerprint"]
                    and k["revoked_at"] is None
                ):
                    if row.get("email") and not k.get("email"):
                        k["email"] = row["email"]
                    return dict(k), False
            kid = str(row.get("id") or uuid.uuid4())
            r = {
                "id": kid,
                "login": row["login"],
                "key": row["key"],
                "key_type": row["key_type"],
                "fingerprint": row["fingerprint"],
                "title": row.get("title"),
                "email": row.get("email"),
                "created_by": row["created_by"],
                "created_at": row.get("created_at") or _now(),
                "revoked_at": None,
                "revoked_by": None,
            }
            self.keys[kid] = r
            self.event(
                row["created_by"], "key_register", detail={"login": row["login"], "fingerprint": row["fingerprint"]}
            )
            return dict(r), True

    def keys_list(self, login: str | None = None, email: str | None = None) -> list[dict]:
        with self._lock:
            out = []
            for k in self.keys.values():
                if login is None and email is None:
                    out.append(dict(k))
                elif (login is not None and k["login"].lower() == login.lower()) or (
                    email is not None and (k.get("email") or "").lower() == email.lower()
                ):
                    out.append(dict(k))
            return sorted(out, key=lambda r: (r["created_at"], r["id"]), reverse=True)

    def keys_active(self, login: str) -> list[dict]:
        with self._lock:
            return [
                dict(k) for k in self.keys.values() if k["login"].lower() == login.lower() and k["revoked_at"] is None
            ]

    def key_active_by_fp(self, fingerprint: str) -> list[dict]:
        with self._lock:
            return [dict(k) for k in self.keys.values() if k["fingerprint"] == fingerprint and k["revoked_at"] is None]

    def key_get(self, key_id: str) -> dict | None:
        with self._lock:
            k = self.keys.get(str(key_id))
            return dict(k) if k else None

    def key_revoke(self, key_id: str, actor: str) -> dict | None:
        with self._lock:
            k = self.keys.get(str(key_id))
            if k is None:
                return None
            if k["revoked_at"] is None:
                k["revoked_at"], k["revoked_by"] = _now(), actor
                self.event(actor, "key_revoke", detail={"login": k["login"], "fingerprint": k["fingerprint"]})
            return dict(k)

    # ------------------------------------------------------------------ CLI last-seen (CONTRACT-CHANGES C8)
    def client_seen(self, login: str, version: str | None) -> None:
        with self._lock:
            k = login.lower()
            now = _now()
            r = self.clients.setdefault(
                k,
                {
                    "login": k,
                    "email": None,
                    "version": None,
                    "first_seen": now,
                    "last_seen": now,
                    "email_checked_at": None,
                },
            )
            r["last_seen"] = now
            r["version"] = version or r["version"]

    def client_get(self, login: str) -> dict | None:
        with self._lock:
            r = self.clients.get(login.lower())
            return dict(r) if r else None

    def client_by_email(self, email: str) -> dict | None:
        with self._lock:
            rows = [r for r in self.clients.values() if (r.get("email") or "").lower() == email.lower()]
            rows.sort(key=lambda r: r["last_seen"], reverse=True)
            return dict(rows[0]) if rows else None

    def client_set_email(self, login: str, email: str | None) -> None:
        with self._lock:
            r = self.clients.get(login.lower())
            if r is not None:
                r["email"] = email or r["email"]
                r["email_checked_at"] = _now()

    # ------------------------------------------------------------------ submissions
    def sub_insert(self, row: dict, tx=None) -> None:
        with self._lock:
            r = {
                "pr": None,
                "ref": None,
                "hits": 0,
                "frontier": 0,
                "t0_ms": None,
                "t1_ms": None,
                "t0b_ms": None,
                "upload_ms": None,
                "t2_wall_ms": None,
                "t2_sum_ms": None,
                "upload_bytes": 0,
                "reject_tier": None,
                "reject_code": None,
                "reject_message": None,
                "release": None,
                "sth_size": None,
                "sth_root": None,
                "status_posted": None,
                "created_at": _now(),
                "finished_at": None,
                "meta": {},
            }
            r.update(copy.deepcopy(row))
            r["id"] = str(r["id"])
            self.subs[r["id"]] = r

    def sub_get(self, sub_id: str, tx=None, for_update: bool = False) -> dict | None:
        with self._lock:
            r = self.subs.get(str(sub_id))
            return copy.deepcopy(r) if r else None

    def sub_update(self, sub_id: str, *, expect: tuple[str, ...] | None = None, tx=None, **fields: Any) -> bool:
        with self._lock:
            r = self.subs.get(str(sub_id))
            if r is None or (expect and r["state"] not in expect):
                return False
            r.update(copy.deepcopy(fields))
            return True

    def sub_list(
        self,
        repo: str | None = None,
        pr: int | None = None,
        head: str | None = None,
        state: str | None = None,
        limit: int = 50,
        before: datetime | None = None,
        since: datetime | None = None,
        signer: str | None = None,
    ) -> list[dict]:
        with self._lock:
            rows = [
                r
                for r in self.subs.values()
                if (not repo or r["repo"].lower() == repo.lower())
                and (not signer or r["signer"].lower() == signer.lower())
                and (pr is None or r["pr"] == pr)
                and (not head or r["head"].startswith(head.lower()))
                and (not state or r["state"] in {x.strip() for x in state.split(",")})
                and (before is None or r["created_at"] < before)
                and (since is None or r["created_at"] >= since)
            ]
            rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
            return copy.deepcopy(rows[:limit])

    def sub_supersede_older(self, repo: str, pr: int | None, ref: str | None, new_id: str, tx=None) -> list[dict]:
        with self._lock:
            out = []
            for r in self.subs.values():
                same = r["repo"].lower() == repo.lower() and (r["pr"] == pr if pr is not None else r["ref"] == ref)
                if same and r["id"] != str(new_id) and r["state"] in ACTIVE:
                    r["state"], r["finished_at"] = "superseded", _now()
                    out.append(copy.deepcopy(r))
            return out

    def subnodes_insert(self, sub_id: str, rows: list[dict], tx=None) -> None:
        with self._lock:
            m = self.subnodes.setdefault(str(sub_id), {})
            for r in rows:
                m[r["key"]] = {k: r.get(k) for k in ("key", "output", "name", "kind", "st", "secs")}

    def subnodes_get(self, sub_id: str) -> list[dict]:
        with self._lock:
            m = self.subnodes.get(str(sub_id), {})
            return [dict(m[k]) for k in sorted(m)]

    def subnodes_update(self, sub_id: str, updates: dict[str, tuple[str, float | None]], tx=None) -> None:
        with self._lock:
            m = self.subnodes.get(str(sub_id), {})
            for k, (st, secs) in updates.items():
                if k in m:
                    m[k]["st"], m[k]["secs"] = st, secs

    def subs_for_key(self, key: str, limit: int = 20) -> list[dict]:
        with self._lock:
            out = []
            for sid, m in self.subnodes.items():
                if key in m and sid in self.subs:
                    s = self.subs[sid]
                    out.append(
                        {
                            "id": sid,
                            "repo": s["repo"],
                            "pr": s["pr"],
                            "ref": s["ref"],
                            "st": m[key]["st"],
                            "_at": s["created_at"],
                        }
                    )
            out.sort(key=lambda r: r["_at"], reverse=True)
            for r in out:
                r.pop("_at")
            return out[:limit]

    # ------------------------------------------------------------------ ledger
    def log_head(self, tx=None, for_update: bool = False) -> tuple[int, str]:
        with self._lock:
            return self.head

    def log_head_set(self, size: int, root: str, tx=None) -> None:
        with self._lock:
            self.head = (size, root)

    def leaves_lookup(self, keys: list[str], tx=None) -> dict[str, tuple[int, str, str, str]]:
        with self._lock:
            out = {}
            for k in keys:
                i = self.leaf_idx.get(k)
                if i is not None:
                    r = self.leaves[i]
                    out[k] = (i, r["out"], r.get("kind", ""), r.get("name", ""))
            return out

    def box_facts(self, keys: list[str]) -> dict[str, dict]:
        with self._lock:
            out = {}
            for k in keys:
                i = self.leaf_idx.get(k)
                if i is None:
                    continue
                r = self.leaves[i]
                sid = str(r["submission_id"])
                n = self.subnodes.get(sid, {}).get(k)
                loc = self.nodes.get(k, ({}, ""))[0].get("secs_local")
                ok = isinstance(loc, int | float) and not isinstance(loc, bool)
                secs = n.get("secs") if n else None
                out[k] = {
                    "repo": r["repo"],
                    "submission_id": sid,
                    "secs": None if secs is None else float(secs),
                    "local": float(loc) if ok else None,
                }
            return out

    def leaves_range(self, start: int, end: int, tx=None) -> list[tuple[int, str, str]]:
        with self._lock:
            return [(r["idx"], r["key"], r["out"]) for r in self.leaves[start:end]]

    def leaves_page(self, start: int, limit: int) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.leaves[start : start + limit]]

    def leaf_by_key(self, key: str) -> dict | None:
        with self._lock:
            i = self.leaf_idx.get(key)
            return None if i is None else dict(self.leaves[i])

    def leaves_by_prefix(self, prefix: str, limit: int = 2) -> list[dict]:
        with self._lock:
            got = sorted(k for k in self.leaf_idx if k.startswith(prefix))[:limit]
            return [dict(self.leaves[self.leaf_idx[k]]) for k in got]

    def leaves_insert(self, rows: list[dict], tx=None) -> None:
        with self._lock:
            for r in rows:
                if r["idx"] != len(self.leaves) or r["key"] in self.leaf_idx:
                    raise ValueError("leaf insert out of order or duplicate key")
                row = {
                    "idx": r["idx"],
                    "key": r["key"],
                    "out": r["out"],
                    "kind": r["kind"],
                    "name": r["name"],
                    "repo": r["repo"],
                    "submission_id": str(r["submission_id"]),
                    "appended_at": r.get("appended_at") or _now(),
                }
                self.leaves.append(row)
                self.leaf_idx[r["key"]] = r["idx"]

    def tree_head_insert(self, size: int, root: str, ts: datetime, sig: str, tx=None) -> None:
        with self._lock:
            self.tree_heads_.setdefault(size, {"size": size, "root": root, "ts": ts, "sig": sig})

    def tree_head_latest(self) -> dict | None:
        with self._lock:
            if not self.tree_heads_:
                return None
            return dict(self.tree_heads_[max(self.tree_heads_)])

    def tree_head_at(self, size: int) -> dict | None:
        with self._lock:
            r = self.tree_heads_.get(size)
            return dict(r) if r else None

    def tree_heads(self, limit: int = 50, before: int | None = None) -> list[dict]:
        with self._lock:
            sizes = sorted((s for s in self.tree_heads_ if before is None or s < before), reverse=True)[:limit]
            return [dict(self.tree_heads_[s]) for s in sizes]

    # ------------------------------------------------------------------ node bodies
    def nodes_get(self, keys: list[str]) -> dict[str, tuple[dict, str]]:
        with self._lock:
            return {k: copy.deepcopy(self.nodes[k]) for k in keys if k in self.nodes}

    def nodes_put(self, rows: list[tuple[str, dict, str]], tx=None) -> None:
        with self._lock:
            for k, b, o in rows:
                self.nodes.setdefault(k, (copy.deepcopy(b), o))

    # ------------------------------------------------------------------ CAS objects
    def objects_get(self, shas: list[str]) -> dict[str, dict]:
        with self._lock:
            return {s: dict(self.objects[s]) for s in shas if s in self.objects}

    def object_put(self, sha: str, size: int, stored_size: int | None, sub_id: str | None, tx=None) -> None:
        with self._lock:
            o = self.objects.get(sha)
            if o is None:
                self.objects[sha] = {
                    "sha256": sha,
                    "size": size,
                    "stored_size": stored_size,
                    "verified": False,
                    "first_submission": str(sub_id) if sub_id else None,
                    "created_at": _now(),
                }
            elif stored_size is not None:
                o["stored_size"] = stored_size

    def objects_verify(self, shas: list[str], tx=None) -> None:
        with self._lock:
            for s in shas:
                if s in self.objects:
                    self.objects[s]["verified"] = True

    # ------------------------------------------------------------------ jobs
    def job_insert(self, row: dict, tx=None) -> None:
        with self._lock:
            r = {"wp_number": None, "created_at": _now(), "finished_at": None, "result": None}
            r.update(copy.deepcopy(row))
            r["id"], r["submission_id"] = str(r["id"]), str(r["submission_id"])
            self.jobs[r["id"]] = r

    def job_get(self, job_id: str) -> dict | None:
        with self._lock:
            r = self.jobs.get(str(job_id))
            return copy.deepcopy(r) if r else None

    def job_update(self, job_id: str, *, expect: tuple[str, ...] | None = None, tx=None, **fields: Any) -> bool:
        with self._lock:
            r = self.jobs.get(str(job_id))
            if r is None or (expect and r["state"] not in expect):
                return False
            r.update(copy.deepcopy(fields))
            return True

    def jobs_active(self) -> list[dict]:
        with self._lock:
            rows = [copy.deepcopy(r) for r in self.jobs.values() if r["state"] in ("dispatched", "running")]
            return sorted(rows, key=lambda r: r["created_at"])

    def jobs_for(self, sub_id: str) -> list[dict]:
        with self._lock:
            rows = [copy.deepcopy(r) for r in self.jobs.values() if r["submission_id"] == str(sub_id)]
            return sorted(rows, key=lambda r: r["created_at"])

    # ------------------------------------------------------------------ artifacts
    def artifact_get(self, repo: str, tree: str, kind: str = "release") -> dict | None:
        with self._lock:
            for (r, t, k), row in self.artifacts.items():
                if r.lower() == repo.lower() and t == tree and k == kind:
                    return dict(row)
            return None

    def artifacts_by_sha(self, sha: str) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.artifacts.values() if r["sha256"] == sha]

    def artifact_put(self, row: dict, tx=None) -> None:
        with self._lock:
            r = dict(row)
            r.setdefault("kind", "release")
            r["submission_id"] = str(r["submission_id"])
            r.setdefault("created_at", _now())
            self.artifacts[(r["repo"], r["tree"], r["kind"])] = r

    # ------------------------------------------------------------------ events
    def event(
        self,
        actor: str,
        action: str,
        repo: str | None = None,
        sub_id: str | None = None,
        detail: dict | None = None,
        tx=None,
    ) -> None:
        with self._lock:
            self._seq += 1
            self.events_.append(
                {
                    "id": self._seq,
                    "at": _now(),
                    "actor": actor,
                    "action": action,
                    "repo": repo,
                    "submission_id": str(sub_id) if sub_id else None,
                    "detail": copy.deepcopy(detail or {}),
                }
            )

    def events(self, limit: int = 100, sub_id: str | None = None) -> list[dict]:
        with self._lock:
            rows = [e for e in self.events_ if not sub_id or e["submission_id"] == str(sub_id)]
            return [dict(e) for e in reversed(rows[-limit:])]

    # ------------------------------------------------------------------ lease
    def lease_acquire(self, name: str, owner: str, ttl_s: float) -> bool:
        with self._lock:
            cur = self.leases.get(name)
            now = _now()
            if cur is None or cur[1] <= now or cur[0] == owner:
                self.leases[name] = (owner, now + timedelta(seconds=ttl_s))
                return True
            return False

    def lease_release(self, name: str, owner: str) -> None:
        with self._lock:
            cur = self.leases.get(name)
            if cur and cur[0] == owner:
                self.leases.pop(name, None)
