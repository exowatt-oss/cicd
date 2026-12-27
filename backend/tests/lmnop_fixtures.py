"""Woodpecker-shaped pipeline fixtures for the LMNOP tests (real field names)."""

from __future__ import annotations

from typing import Any

from app.lmnop.model import Pipeline, from_woodpecker

T0 = 1_792_000_000  # 2026-10-15-ish, epoch seconds
_ids = iter(range(10_000, 10_000_000))


def step(
    name: str,
    state: str = "success",
    *,
    dur: float = 60,
    start: float = 0,
    exit_code: int | None = None,
    type_: str = "commands",
    error: str = "",
) -> dict[str, Any]:
    return {
        "id": next(_ids),
        "pid": next(_ids),
        "name": name,
        "state": state,
        "type": type_,
        "exit_code": exit_code if exit_code is not None else (0 if state == "success" else 1),
        "started": int(start),
        "finished": int(start + dur) if state not in ("pending", "running") else 0,
        "error": error,
    }


def pipeline(
    number: int,
    status: str,
    *,
    commit: str = "",
    event: str = "push",
    branch: str = "main",
    at: float = 0,
    ci: float = 300,
    queue: float = 5,
    failing_step: str = "test",
    clone_fail: bool = False,
    deploy: str | None = "success",
    refspec: str = "",
    parent: int = 0,
    finished_zero: bool = False,
) -> dict[str, Any]:
    created = T0 + at
    started = created + queue
    steps = [
        step(
            "clone",
            "failure" if clone_fail else "success",
            dur=3,
            start=started,
            type_="clone",
            exit_code=128 if clone_fail else 0,
        )
    ]
    if not clone_fail:
        ok = status == "success" or failing_step == ""
        steps.append(step(failing_step or "test", "success" if ok else "failure", dur=ci - 3, start=started + 3))
    wfs = [
        {
            "id": next(_ids),
            "name": "ci",
            "state": "success" if status == "success" else status,
            "started": int(started),
            "finished": int(started + ci),
            "children": steps,
        }
    ]
    end = started + ci
    if deploy:
        dstate = deploy if status == "success" or deploy == "failure" else "skipped"
        if dstate == "skipped":
            wfs.append({"id": next(_ids), "name": "deploy", "state": "skipped", "children": []})
        else:
            wfs.append(
                {
                    "id": next(_ids),
                    "name": "deploy",
                    "state": dstate,
                    "started": int(end),
                    "finished": int(end + 60),
                    "children": [step("failsafe-deploy", dstate, dur=60, start=end)],
                }
            )
            end += 60
    return {
        "number": number,
        "status": status,
        "event": event,
        "branch": branch,
        "commit": commit or f"{number:040x}",
        "ref": "refs/heads/" + branch if event != "pull_request" else f"refs/pull/{number}/merge",
        "refspec": refspec,
        "created": int(created),
        "started": int(started),
        "finished": 0 if finished_zero else int(end),
        "parent": parent,
        "workflows": wfs,
    }


# Real ``errors`` of pipelines that ended ``error`` before any workflow existed (Woodpecker 3.18,
# 2026-11-09..11): Exowatt-Labs/share-api #49, app-platform #141 (fetch blips; the same commits
# passed later); project-kepler #1, project-emu #7, PhiFactory #186, unifi-control-plane #13.
FORGE_502 = (
    "could not load config from forge: failed to fetch config via http (status: 502): "
    "backoff: retries exhausted (last error: response: 502)"
)
NO_DEFINITION = "pipeline definition not found"
FORGE_DEADLINE = "could not load config from forge: context deadline exceeded"
YAML_ERROR = (
    "compiler",
    "yaml: construct errors: line 40: cannot unmarshal 'map[git lfs ls-files]' into a string value",
)
GO_YAML_ERROR = (
    "compiler",
    "go-yaml load error in parser (while parsing a block mapping) at L10.C9-L10.C9: did not find",
)
MISSING_SECRET = ("generic", 'secret "quest_keystore_b64" not found')
NO_CONFIG = ("generic", "could not load config from forge: configFetcher: fallback did not find config: .woodpecker")


def errored(
    number: int,
    *errors: str | tuple[str, str],
    commit: str = "",
    event: str = "push",
    branch: str = "main",
    at: float = 0,
    warnings: tuple[str, ...] = (),
) -> dict[str, Any]:
    """A pipeline Woodpecker ended ``error`` while loading its config: no ``workflows`` key at all,
    started == finished, one ``errors`` entry per message (``(type, message)`` or a generic message)."""
    created = T0 + at
    errs = [
        {"type": e[0] if isinstance(e, tuple) else "generic", "message": e[1] if isinstance(e, tuple) else e}
        | {"is_warning": False, "data": None}
        for e in errors
    ] + [{"type": "deprecation", "message": w, "is_warning": True, "data": None} for w in warnings]
    return {
        "number": number,
        "status": "error",
        "errors": errs,
        "event": event,
        "branch": branch,
        "commit": commit or f"{number:040x}",
        "ref": "refs/heads/" + branch,
        "refspec": "",
        "created": int(created),
        "started": int(created + 2),
        "finished": int(created + 2),
        "parent": 0,
    }


def P(repo: str, raw: dict[str, Any], repo_id: int = 7) -> Pipeline:
    return from_woodpecker(repo_id, repo, raw)


def insert_run(
    store, *, now, trigger: str = "manual", status: str = "running", model: str | None = "claude-opus"
) -> dict:
    """A run row as the tick gate / run-start would open it, at ``now`` (no schedule logic)."""
    from app.lmnop.store import RUN_COLS

    with store.tx() as cur:
        cur.execute(
            f"""INSERT INTO lmnop_runs (day, trigger, status, window_days, model, started_at)
                VALUES (%s, %s, %s, 7, %s, %s) RETURNING {RUN_COLS}""",
            (now.date(), trigger, status, model, now),
        )
        return dict(cur.fetchone())
