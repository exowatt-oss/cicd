"""MBS (Merkle Build Service) state in the app's Postgres (platform ``services: [postgres]``).

Same rules as ``app.watcher.store``: the DSN is the lab's *transaction* pooler, so every statement runs in a
short explicit transaction, no session ``SET``, no prepared statements (``prepare_threshold=None``), no advisory
locks; singletons use a lease row (``mbs_lease``). ``migrate()`` is idempotent and runs at startup.

All hashes are lowercase hex ``text``. The schema is CONTRACT §10 plus (CONTRACT-CHANGES C3):
``mbs_signing_keys`` (DECISIONS-ORCH B1) and ``mbs_submissions.t0b_ms / upload_ms / meta``.

Every method takes an optional ``tx`` (a cursor from :meth:`PgStore.tx`) so the T2 acceptance (append leaves,
store node bodies, mark objects verified, record the artifact, sign the tree head, finish the submission) is one
transaction. :class:`app.mbs.memstore.MemStore` implements the same interface in memory (demo mode, tests).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.watcher.store import normalise_dsn

EMPTY_ROOT = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
TERMINAL = ("accepted", "rejected", "error", "superseded")
ACTIVE = ("needs_frontier", "needs_blobs", "verifying")

SCHEMA = """
CREATE TABLE IF NOT EXISTS mbs_config (k text PRIMARY KEY, v jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS mbs_repos (
  repo text PRIMARY KEY, enabled boolean NOT NULL DEFAULT false, base_branch text NOT NULL DEFAULT 'main',
  artifact_deploy boolean NOT NULL DEFAULT false, updated_by text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS mbs_log_head (id int PRIMARY KEY DEFAULT 1 CHECK (id=1), size bigint NOT NULL DEFAULT 0,
  root text NOT NULL DEFAULT 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
  updated_at timestamptz NOT NULL DEFAULT now());
INSERT INTO mbs_log_head (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
CREATE TABLE IF NOT EXISTS mbs_leaves (idx bigint PRIMARY KEY, key text NOT NULL UNIQUE, out text NOT NULL,
  kind text NOT NULL, name text NOT NULL, repo text NOT NULL, submission_id uuid NOT NULL,
  appended_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS mbs_leaves_key_prefix ON mbs_leaves (key text_pattern_ops);
CREATE TABLE IF NOT EXISTS mbs_tree_heads (size bigint PRIMARY KEY, root text NOT NULL, ts timestamptz NOT NULL,
  sig text NOT NULL);
CREATE TABLE IF NOT EXISTS mbs_nodes (key text PRIMARY KEY, body jsonb NOT NULL, output text NOT NULL);
CREATE TABLE IF NOT EXISTS mbs_submissions (
  id uuid PRIMARY KEY, repo text NOT NULL, pr int, ref text, head text NOT NULL, tree text NOT NULL,
  base_ref text NOT NULL, base_commit text NOT NULL, template_blob text NOT NULL, pipeline_root text NOT NULL,
  signer text NOT NULL, actor text NOT NULL, token jsonb NOT NULL, token_sha256 text NOT NULL, sig text NOT NULL,
  state text NOT NULL CHECK (state IN ('needs_frontier','needs_blobs','verifying','accepted','rejected','error',
  'superseded')),
  nodes int NOT NULL, hits int NOT NULL DEFAULT 0, frontier int NOT NULL DEFAULT 0,
  t0_ms real, t1_ms real, t2_wall_ms real, t2_sum_ms real, upload_bytes bigint NOT NULL DEFAULT 0,
  reject_tier text, reject_code text, reject_message text, release jsonb,
  sth_size bigint, sth_root text, status_posted text, created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz);
ALTER TABLE mbs_submissions ADD COLUMN IF NOT EXISTS t0b_ms real;
ALTER TABLE mbs_submissions ADD COLUMN IF NOT EXISTS upload_ms real;
ALTER TABLE mbs_submissions ADD COLUMN IF NOT EXISTS meta jsonb NOT NULL DEFAULT '{}'::jsonb;
CREATE INDEX IF NOT EXISTS mbs_sub_repo_created ON mbs_submissions (repo, created_at DESC);
CREATE INDEX IF NOT EXISTS mbs_sub_head ON mbs_submissions (repo, head);
CREATE INDEX IF NOT EXISTS mbs_sub_created ON mbs_submissions (created_at DESC);
CREATE TABLE IF NOT EXISTS mbs_submission_nodes (submission_id uuid NOT NULL, key text NOT NULL, output text NOT NULL,
  name text NOT NULL, kind text NOT NULL, st text NOT NULL, secs real, PRIMARY KEY (submission_id, key));
CREATE INDEX IF NOT EXISTS mbs_subnodes_key ON mbs_submission_nodes (key);
CREATE TABLE IF NOT EXISTS mbs_jobs (id uuid PRIMARY KEY, submission_id uuid NOT NULL, secret_sha256 text NOT NULL,
  state text NOT NULL CHECK (state IN ('dispatched','running','done','failed')), attempt int NOT NULL DEFAULT 1,
  wp_number int, created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, result jsonb);
CREATE INDEX IF NOT EXISTS mbs_jobs_sub ON mbs_jobs (submission_id);
CREATE TABLE IF NOT EXISTS mbs_objects (sha256 text PRIMARY KEY, size bigint NOT NULL, stored_size bigint,
  verified boolean NOT NULL DEFAULT false, first_submission uuid, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS mbs_artifacts (repo text NOT NULL, tree text NOT NULL, kind text NOT NULL DEFAULT 'release',
  sha256 text NOT NULL, size bigint NOT NULL, path text NOT NULL, template_blob text NOT NULL,
  submission_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (repo, tree, kind));
CREATE INDEX IF NOT EXISTS mbs_artifacts_sha ON mbs_artifacts (sha256);
CREATE TABLE IF NOT EXISTS mbs_events (id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(),
  actor text NOT NULL, action text NOT NULL, repo text, submission_id uuid, detail jsonb NOT NULL DEFAULT '{}'::jsonb);
CREATE TABLE IF NOT EXISTS mbs_lease (name text PRIMARY KEY, owner text, until timestamptz);
CREATE TABLE IF NOT EXISTS mbs_signing_keys (id uuid PRIMARY KEY, login text NOT NULL, key text NOT NULL,
  key_type text NOT NULL, fingerprint text NOT NULL, title text, email text, created_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), revoked_at timestamptz, revoked_by text);
CREATE INDEX IF NOT EXISTS mbs_keys_login ON mbs_signing_keys (lower(login));
CREATE INDEX IF NOT EXISTS mbs_keys_fp ON mbs_signing_keys (fingerprint);
CREATE TABLE IF NOT EXISTS mbs_clients (login text PRIMARY KEY, email text, version text,
  first_seen timestamptz NOT NULL DEFAULT now(), last_seen timestamptz NOT NULL DEFAULT now(),
  email_checked_at timestamptz);
CREATE INDEX IF NOT EXISTS mbs_clients_email ON mbs_clients (lower(email));
-- once: upload_ms used to subtract t0_ms, but T0a runs before the row (created_at) exists; add it back
WITH once AS (INSERT INTO mbs_config (k, v) VALUES ('upload_ms_t0a_fix', '{}'::jsonb) ON CONFLICT (k) DO NOTHING
  RETURNING k)
UPDATE mbs_submissions SET upload_ms = upload_ms + COALESCE(t0_ms, 0)
  WHERE upload_ms IS NOT NULL AND EXISTS (SELECT 1 FROM once);
"""

SUB_JSON = ("token", "release", "meta")
JOB_JSON = ("result",)


def _uuid(x: Any) -> uuid.UUID:
    return x if isinstance(x, uuid.UUID) else uuid.UUID(str(x))


def _norm(row: dict | None) -> dict | None:
    if row is None:
        return None
    out = dict(row)
    for k, v in out.items():
        if isinstance(v, uuid.UUID):
            out[k] = str(v)
    return out


class PgStore:
    kind = "postgres"

    def __init__(self, dsn: str):
        self.dsn = normalise_dsn(dsn)

    # ------------------------------------------------------------------ plumbing
    @contextmanager
    def tx(self) -> Iterator[psycopg.Cursor]:
        with psycopg.connect(self.dsn, prepare_threshold=None, connect_timeout=8, row_factory=dict_row) as conn:
            with conn.transaction(), conn.cursor() as cur:
                cur.execute("SELECT set_config('statement_timeout', '20000', true)")
                yield cur

    @contextmanager
    def _c(self, tx) -> Iterator[psycopg.Cursor]:
        if tx is not None:
            yield tx
        else:
            with self.tx() as cur:
                yield cur

    def migrate(self) -> None:
        with self.tx() as cur:
            cur.execute(SCHEMA)

    # ------------------------------------------------------------------ config
    def config_get(self, k: str) -> Any:
        with self._c(None) as cur:
            cur.execute("SELECT v FROM mbs_config WHERE k = %s", (k,))
            r = cur.fetchone()
            return None if r is None else r["v"]

    def config_setdefault(self, k: str, v: Any) -> Any:
        with self._c(None) as cur:
            cur.execute("INSERT INTO mbs_config (k, v) VALUES (%s, %s) ON CONFLICT (k) DO NOTHING", (k, Jsonb(v)))
            cur.execute("SELECT v FROM mbs_config WHERE k = %s", (k,))
            return cur.fetchone()["v"]

    # ------------------------------------------------------------------ repos
    def repos(self) -> list[dict]:
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_repos ORDER BY repo")
            return [dict(r) for r in cur.fetchall()]

    def repo(self, repo: str) -> dict | None:
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_repos WHERE lower(repo) = lower(%s)", (repo,))
            r = cur.fetchone()
            return dict(r) if r else None

    def put_repo(self, repo: str, enabled: bool, base_branch: str, artifact_deploy: bool, actor: str) -> dict:
        with self._c(None) as cur:
            cur.execute("SELECT repo FROM mbs_repos WHERE lower(repo) = lower(%s)", (repo,))
            r = cur.fetchone()
            name = r["repo"] if r else repo
            cur.execute(
                """INSERT INTO mbs_repos (repo, enabled, base_branch, artifact_deploy, updated_by, updated_at)
                   VALUES (%s, %s, %s, %s, %s, now())
                   ON CONFLICT (repo) DO UPDATE SET enabled = EXCLUDED.enabled, base_branch = EXCLUDED.base_branch,
                     artifact_deploy = EXCLUDED.artifact_deploy, updated_by = EXCLUDED.updated_by, updated_at = now()
                   RETURNING *""",
                (name, enabled, base_branch, artifact_deploy, actor),
            )
            row = dict(cur.fetchone())
            self.event(
                actor,
                "repo_update",
                repo=name,
                detail={k: row[k] for k in ("enabled", "base_branch", "artifact_deploy")},
                tx=cur,
            )
            return row

    # ------------------------------------------------------------------ signing keys
    def keys_add(self, row: dict) -> tuple[dict, bool]:
        """Insert unless the same login already has this fingerprint active (then return that row, False)."""
        with self._c(None) as cur:
            cur.execute(
                """SELECT * FROM mbs_signing_keys WHERE lower(login) = lower(%s) AND fingerprint = %s
                   AND revoked_at IS NULL""",
                (row["login"], row["fingerprint"]),
            )
            hit = cur.fetchone()
            if hit:
                if row.get("email") and not hit["email"]:
                    cur.execute("UPDATE mbs_signing_keys SET email = %s WHERE id = %s", (row["email"], hit["id"]))
                    hit = dict(hit, email=row["email"])
                return _norm(hit), False
            cur.execute(
                """INSERT INTO mbs_signing_keys (id, login, key, key_type, fingerprint, title, email, created_by)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
                (
                    _uuid(row.get("id") or uuid.uuid4()),
                    row["login"],
                    row["key"],
                    row["key_type"],
                    row["fingerprint"],
                    row.get("title"),
                    row.get("email"),
                    row["created_by"],
                ),
            )
            out = _norm(cur.fetchone())
            self.event(
                row["created_by"],
                "key_register",
                detail={"login": row["login"], "fingerprint": row["fingerprint"]},
                tx=cur,
            )
            return out, True

    def keys_list(self, login: str | None = None, email: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM mbs_signing_keys", []
        conds = []
        if login is not None:
            conds.append("lower(login) = lower(%s)")
            args.append(login)
        if email is not None:
            conds.append("lower(email) = lower(%s)")
            args.append(email)
        if conds:
            q += " WHERE " + " OR ".join(conds)
        q += " ORDER BY created_at DESC, id"
        with self._c(None) as cur:
            cur.execute(q, args)
            return [_norm(r) for r in cur.fetchall()]

    def keys_active(self, login: str) -> list[dict]:
        with self._c(None) as cur:
            cur.execute(
                "SELECT * FROM mbs_signing_keys WHERE lower(login) = lower(%s) AND revoked_at IS NULL", (login,)
            )
            return [_norm(r) for r in cur.fetchall()]

    def key_active_by_fp(self, fingerprint: str) -> list[dict]:
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_signing_keys WHERE fingerprint = %s AND revoked_at IS NULL", (fingerprint,))
            return [_norm(r) for r in cur.fetchall()]

    def key_get(self, key_id: str) -> dict | None:
        try:
            kid = _uuid(key_id)
        except ValueError:
            return None
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_signing_keys WHERE id = %s", (kid,))
            return _norm(cur.fetchone())

    def key_revoke(self, key_id: str, actor: str) -> dict | None:
        with self._c(None) as cur:
            cur.execute(
                """UPDATE mbs_signing_keys SET revoked_at = COALESCE(revoked_at, now()),
                   revoked_by = COALESCE(revoked_by, %s) WHERE id = %s RETURNING *""",
                (actor, _uuid(key_id)),
            )
            r = _norm(cur.fetchone())
            if r:
                self.event(actor, "key_revoke", detail={"login": r["login"], "fingerprint": r["fingerprint"]}, tx=cur)
            return r

    # ------------------------------------------------------------------ CLI last-seen (CONTRACT-CHANGES C8)
    def client_seen(self, login: str, version: str | None) -> None:
        with self._c(None) as cur:
            cur.execute(
                """INSERT INTO mbs_clients (login, version) VALUES (lower(%s), %s)
                   ON CONFLICT (login) DO UPDATE SET last_seen = now(),
                     version = COALESCE(EXCLUDED.version, mbs_clients.version)""",
                (login, version),
            )

    def client_get(self, login: str) -> dict | None:
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_clients WHERE login = lower(%s)", (login,))
            return _norm(cur.fetchone())

    def client_by_email(self, email: str) -> dict | None:
        with self._c(None) as cur:
            cur.execute(
                "SELECT * FROM mbs_clients WHERE lower(email) = lower(%s) ORDER BY last_seen DESC LIMIT 1", (email,)
            )
            return _norm(cur.fetchone())

    def client_set_email(self, login: str, email: str | None) -> None:
        with self._c(None) as cur:
            cur.execute(
                """UPDATE mbs_clients SET email = COALESCE(%s, email), email_checked_at = now()
                   WHERE login = lower(%s)""",
                (email, login),
            )

    # ------------------------------------------------------------------ submissions
    def sub_insert(self, row: dict, tx=None) -> None:
        cols = list(row)
        vals = [Jsonb(row[c]) if c in SUB_JSON and row[c] is not None else row[c] for c in cols]
        with self._c(tx) as cur:
            cur.execute(
                f"INSERT INTO mbs_submissions ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})", vals
            )

    def sub_get(self, sub_id: str, tx=None, for_update: bool = False) -> dict | None:
        try:
            sid = _uuid(sub_id)
        except ValueError:
            return None
        with self._c(tx) as cur:
            cur.execute("SELECT * FROM mbs_submissions WHERE id = %s" + (" FOR UPDATE" if for_update else ""), (sid,))
            return _norm(cur.fetchone())

    def sub_update(self, sub_id: str, *, expect: tuple[str, ...] | None = None, tx=None, **fields: Any) -> bool:
        if not fields:
            return True
        sets = ", ".join(f"{k} = %s" for k in fields)
        vals = [Jsonb(v) if k in SUB_JSON and v is not None else v for k, v in fields.items()]
        q = f"UPDATE mbs_submissions SET {sets} WHERE id = %s"
        vals.append(_uuid(sub_id))
        if expect:
            q += " AND state = ANY(%s)"
            vals.append(list(expect))
        with self._c(tx) as cur:
            cur.execute(q, vals)
            return cur.rowcount == 1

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
        conds, args = [], []
        if repo:
            conds.append("lower(repo) = lower(%s)")
            args.append(repo)
        if signer:
            conds.append("lower(signer) = lower(%s)")
            args.append(signer)
        if pr is not None:
            conds.append("pr = %s")
            args.append(pr)
        if head:
            conds.append("head LIKE %s")
            args.append(head.lower() + "%")
        if state:
            conds.append("state = ANY(%s)")
            args.append([x.strip() for x in state.split(",") if x.strip()])
        if before is not None:
            conds.append("created_at < %s")
            args.append(before)
        if since is not None:
            conds.append("created_at >= %s")
            args.append(since)
        q = "SELECT * FROM mbs_submissions" + (" WHERE " + " AND ".join(conds) if conds else "")
        q += " ORDER BY created_at DESC, id LIMIT %s"
        args.append(limit)
        with self._c(None) as cur:
            cur.execute(q, args)
            return [_norm(r) for r in cur.fetchall()]

    def sub_supersede_older(self, repo: str, pr: int | None, ref: str | None, new_id: str, tx=None) -> list[dict]:
        """Mark this PR's (or ref's) older non-terminal submissions ``superseded``; returns them."""
        col, val = ("pr", pr) if pr is not None else ("ref", ref)
        with self._c(tx) as cur:
            cur.execute(
                f"""UPDATE mbs_submissions SET state = 'superseded', finished_at = now()
                    WHERE lower(repo) = lower(%s) AND {col} = %s AND id <> %s AND state = ANY(%s) RETURNING *""",
                (repo, val, _uuid(new_id), list(ACTIVE)),
            )
            return [_norm(r) for r in cur.fetchall()]

    def subnodes_insert(self, sub_id: str, rows: list[dict], tx=None) -> None:
        if not rows:
            return
        sid = _uuid(sub_id)
        with self._c(tx) as cur:
            cur.executemany(
                """INSERT INTO mbs_submission_nodes (submission_id, key, output, name, kind, st, secs)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (submission_id, key) DO UPDATE
                   SET name = EXCLUDED.name, kind = EXCLUDED.kind, st = EXCLUDED.st, secs = EXCLUDED.secs""",
                [(sid, r["key"], r["output"], r["name"], r["kind"], r["st"], r.get("secs")) for r in rows],
            )

    def subnodes_get(self, sub_id: str) -> list[dict]:
        with self._c(None) as cur:
            cur.execute(
                "SELECT key, output, name, kind, st, secs FROM mbs_submission_nodes WHERE submission_id = %s "
                "ORDER BY key",
                (_uuid(sub_id),),
            )
            return [dict(r) for r in cur.fetchall()]

    def subnodes_update(self, sub_id: str, updates: dict[str, tuple[str, float | None]], tx=None) -> None:
        if not updates:
            return
        sid = _uuid(sub_id)
        with self._c(tx) as cur:
            cur.executemany(
                "UPDATE mbs_submission_nodes SET st = %s, secs = %s WHERE submission_id = %s AND key = %s",
                [(st, secs, sid, k) for k, (st, secs) in updates.items()],
            )

    def subs_for_key(self, key: str, limit: int = 20) -> list[dict]:
        with self._c(None) as cur:
            cur.execute(
                """SELECT s.id, s.repo, s.pr, s.ref, n.st FROM mbs_submission_nodes n
                   JOIN mbs_submissions s ON s.id = n.submission_id WHERE n.key = %s
                   ORDER BY s.created_at DESC LIMIT %s""",
                (key, limit),
            )
            return [_norm(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------ ledger
    def log_head(self, tx=None, for_update: bool = False) -> tuple[int, str]:
        with self._c(tx) as cur:
            cur.execute("SELECT size, root FROM mbs_log_head WHERE id = 1" + (" FOR UPDATE" if for_update else ""))
            r = cur.fetchone()
            return (int(r["size"]), r["root"]) if r else (0, EMPTY_ROOT)

    def log_head_set(self, size: int, root: str, tx=None) -> None:
        with self._c(tx) as cur:
            cur.execute("UPDATE mbs_log_head SET size = %s, root = %s, updated_at = now() WHERE id = 1", (size, root))

    def leaves_lookup(self, keys: list[str], tx=None) -> dict[str, tuple[int, str, str, str]]:
        """``{key: (idx, out, kind, name)}`` for the keys present in the log."""
        if not keys:
            return {}
        with self._c(tx) as cur:
            cur.execute("SELECT idx, key, out, kind, name FROM mbs_leaves WHERE key = ANY(%s)", (list(keys),))
            return {r["key"]: (int(r["idx"]), r["out"], r["kind"], r["name"]) for r in cur.fetchall()}

    def box_facts(self, keys: list[str]) -> dict[str, dict]:
        """For ledger boxes: ``{key: {repo, submission_id, secs, local}}``. ``secs`` is the T2 duration recorded by
        the submission that appended the box (its from-scratch cost), ``local`` the developer machine's."""
        if not keys:
            return {}
        with self._c(None) as cur:
            cur.execute(
                """SELECT l.key, l.repo, l.submission_id, n.secs,
                          CASE WHEN jsonb_typeof(b.body->'secs_local') = 'number'
                               THEN (b.body->>'secs_local')::float8 END AS local
                   FROM mbs_leaves l
                   LEFT JOIN mbs_submission_nodes n ON n.submission_id = l.submission_id AND n.key = l.key
                   LEFT JOIN mbs_nodes b ON b.key = l.key
                   WHERE l.key = ANY(%s)""",
                (list(keys),),
            )
            return {
                r["key"]: {
                    "repo": r["repo"],
                    "submission_id": str(r["submission_id"]),
                    "secs": None if r["secs"] is None else float(r["secs"]),
                    "local": r["local"],
                }
                for r in cur.fetchall()
            }

    def leaves_range(self, start: int, end: int, tx=None) -> list[tuple[int, str, str]]:
        with self._c(tx) as cur:
            cur.execute("SELECT idx, key, out FROM mbs_leaves WHERE idx >= %s AND idx < %s ORDER BY idx", (start, end))
            return [(int(r["idx"]), r["key"], r["out"]) for r in cur.fetchall()]

    def leaves_page(self, start: int, limit: int) -> list[dict]:
        with self._c(None) as cur:
            cur.execute(
                """SELECT idx, key, out, kind, name, repo, submission_id, appended_at FROM mbs_leaves
                   WHERE idx >= %s ORDER BY idx LIMIT %s""",
                (start, limit),
            )
            return [_norm(r) for r in cur.fetchall()]

    def leaf_by_key(self, key: str) -> dict | None:
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_leaves WHERE key = %s", (key,))
            return _norm(cur.fetchone())

    def leaves_by_prefix(self, prefix: str, limit: int = 2) -> list[dict]:
        """Leaves whose key starts with ``prefix`` (lowercase hex, validated by the caller), by key."""
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_leaves WHERE key LIKE %s ORDER BY key LIMIT %s", (prefix + "%", limit))
            return [_norm(r) for r in cur.fetchall()]

    def leaves_insert(self, rows: list[dict], tx=None) -> None:
        if not rows:
            return
        with self._c(tx) as cur:
            cur.executemany(
                """INSERT INTO mbs_leaves (idx, key, out, kind, name, repo, submission_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                [
                    (r["idx"], r["key"], r["out"], r["kind"], r["name"], r["repo"], _uuid(r["submission_id"]))
                    for r in rows
                ],
            )

    def tree_head_insert(self, size: int, root: str, ts: datetime, sig: str, tx=None) -> None:
        with self._c(tx) as cur:
            cur.execute(
                """INSERT INTO mbs_tree_heads (size, root, ts, sig) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (size) DO NOTHING""",
                (size, root, ts, sig),
            )

    def tree_head_latest(self) -> dict | None:
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_tree_heads ORDER BY size DESC LIMIT 1")
            return _norm(cur.fetchone())

    def tree_head_at(self, size: int) -> dict | None:
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_tree_heads WHERE size = %s", (size,))
            return _norm(cur.fetchone())

    def tree_heads(self, limit: int = 50, before: int | None = None) -> list[dict]:
        with self._c(None) as cur:
            if before is None:
                cur.execute("SELECT * FROM mbs_tree_heads ORDER BY size DESC LIMIT %s", (limit,))
            else:
                cur.execute("SELECT * FROM mbs_tree_heads WHERE size < %s ORDER BY size DESC LIMIT %s", (before, limit))
            return [_norm(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------ node bodies
    def nodes_get(self, keys: list[str]) -> dict[str, tuple[dict, str]]:
        if not keys:
            return {}
        with self._c(None) as cur:
            cur.execute("SELECT key, body, output FROM mbs_nodes WHERE key = ANY(%s)", (list(keys),))
            return {r["key"]: (r["body"], r["output"]) for r in cur.fetchall()}

    def nodes_put(self, rows: list[tuple[str, dict, str]], tx=None) -> None:
        if not rows:
            return
        with self._c(tx) as cur:
            cur.executemany(
                "INSERT INTO mbs_nodes (key, body, output) VALUES (%s, %s, %s) ON CONFLICT (key) DO NOTHING",
                [(k, Jsonb(b), o) for k, b, o in rows],
            )

    # ------------------------------------------------------------------ CAS objects
    def objects_get(self, shas: list[str]) -> dict[str, dict]:
        if not shas:
            return {}
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_objects WHERE sha256 = ANY(%s)", (list(shas),))
            return {r["sha256"]: _norm(r) for r in cur.fetchall()}

    def object_put(self, sha: str, size: int, stored_size: int | None, sub_id: str | None, tx=None) -> None:
        with self._c(tx) as cur:
            cur.execute(
                """INSERT INTO mbs_objects (sha256, size, stored_size, first_submission) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (sha256) DO UPDATE SET stored_size = COALESCE(EXCLUDED.stored_size,
                   mbs_objects.stored_size)""",
                (sha, size, stored_size, _uuid(sub_id) if sub_id else None),
            )

    def objects_verify(self, shas: list[str], tx=None) -> None:
        if not shas:
            return
        with self._c(tx) as cur:
            cur.execute("UPDATE mbs_objects SET verified = true WHERE sha256 = ANY(%s)", (list(shas),))

    # ------------------------------------------------------------------ jobs
    def job_insert(self, row: dict, tx=None) -> None:
        with self._c(tx) as cur:
            cur.execute(
                """INSERT INTO mbs_jobs (id, submission_id, secret_sha256, state, attempt)
                   VALUES (%s, %s, %s, %s, %s)""",
                (_uuid(row["id"]), _uuid(row["submission_id"]), row["secret_sha256"], row["state"], row["attempt"]),
            )

    def job_get(self, job_id: str) -> dict | None:
        try:
            jid = _uuid(job_id)
        except ValueError:
            return None
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_jobs WHERE id = %s", (jid,))
            return _norm(cur.fetchone())

    def job_update(self, job_id: str, *, expect: tuple[str, ...] | None = None, tx=None, **fields: Any) -> bool:
        sets = ", ".join(f"{k} = %s" for k in fields)
        vals = [Jsonb(v) if k in JOB_JSON and v is not None else v for k, v in fields.items()]
        q = f"UPDATE mbs_jobs SET {sets} WHERE id = %s"
        vals.append(_uuid(job_id))
        if expect:
            q += " AND state = ANY(%s)"
            vals.append(list(expect))
        with self._c(tx) as cur:
            cur.execute(q, vals)
            return cur.rowcount == 1

    def jobs_active(self) -> list[dict]:
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_jobs WHERE state IN ('dispatched','running') ORDER BY created_at")
            return [_norm(r) for r in cur.fetchall()]

    def jobs_for(self, sub_id: str) -> list[dict]:
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_jobs WHERE submission_id = %s ORDER BY created_at", (_uuid(sub_id),))
            return [_norm(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------ artifacts
    def artifact_get(self, repo: str, tree: str, kind: str = "release") -> dict | None:
        with self._c(None) as cur:
            cur.execute(
                "SELECT * FROM mbs_artifacts WHERE lower(repo) = lower(%s) AND tree = %s AND kind = %s",
                (repo, tree, kind),
            )
            return _norm(cur.fetchone())

    def artifacts_by_sha(self, sha: str) -> list[dict]:
        with self._c(None) as cur:
            cur.execute("SELECT * FROM mbs_artifacts WHERE sha256 = %s", (sha,))
            return [_norm(r) for r in cur.fetchall()]

    def artifact_put(self, row: dict, tx=None) -> None:
        with self._c(tx) as cur:
            cur.execute(
                """INSERT INTO mbs_artifacts (repo, tree, kind, sha256, size, path, template_blob, submission_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (repo, tree, kind) DO UPDATE SET sha256 = EXCLUDED.sha256, size = EXCLUDED.size,
                   path = EXCLUDED.path, template_blob = EXCLUDED.template_blob,
                   submission_id = EXCLUDED.submission_id, created_at = now()""",
                (
                    row["repo"],
                    row["tree"],
                    row.get("kind", "release"),
                    row["sha256"],
                    row["size"],
                    row["path"],
                    row["template_blob"],
                    _uuid(row["submission_id"]),
                ),
            )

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
        with self._c(tx) as cur:
            cur.execute(
                "INSERT INTO mbs_events (actor, action, repo, submission_id, detail) VALUES (%s, %s, %s, %s, %s)",
                (actor, action, repo, _uuid(sub_id) if sub_id else None, Jsonb(detail or {})),
            )

    def events(self, limit: int = 100, sub_id: str | None = None) -> list[dict]:
        with self._c(None) as cur:
            if sub_id:
                cur.execute(
                    "SELECT * FROM mbs_events WHERE submission_id = %s ORDER BY id DESC LIMIT %s",
                    (_uuid(sub_id), limit),
                )
            else:
                cur.execute("SELECT * FROM mbs_events ORDER BY id DESC LIMIT %s", (limit,))
            return [_norm(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------ lease
    def lease_acquire(self, name: str, owner: str, ttl_s: float) -> bool:
        with self._c(None) as cur:
            cur.execute("INSERT INTO mbs_lease (name) VALUES (%s) ON CONFLICT (name) DO NOTHING", (name,))
            cur.execute(
                """UPDATE mbs_lease SET owner = %s, until = clock_timestamp() + make_interval(secs => %s)
                   WHERE name = %s AND (until IS NULL OR until <= clock_timestamp() OR owner = %s)""",
                (owner, float(ttl_s), name, owner),
            )
            return cur.rowcount == 1

    def lease_release(self, name: str, owner: str) -> None:
        with self._c(None) as cur:
            cur.execute("UPDATE mbs_lease SET until = NULL WHERE name = %s AND owner = %s", (name, owner))
