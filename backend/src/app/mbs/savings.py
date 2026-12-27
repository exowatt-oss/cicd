"""Time saved by one MBS (Merkle Build Service) submission, measured from Roadrunner history (CONTRACT-CHANGES C9).

Read-only. Every number is a duration Roadrunner recorded (``an_pipelines``, the analytics collector) or MBS
recorded (the submission rows); nothing is modelled. The UI labels a figure MEASURED when it is this run's own
code and ESTIMATED when it is a median of other runs.

* ``ci.mbs``: the PR's Roadrunner pipeline at the signed head (the steps MBS covers are skipped there).
* ``ci.full``: the first base-branch push whose commit has the same git tree, i.e. the same code with every check.
* ``ci.typical``: no same-tree push yet: the repo's base-branch pushes that ran at least the steps ``ci.mbs`` ran.
* ``deploy``: a deploy "pulled" when a verified release for its commit's tree existed before it started (the
  deploy then installs that binary instead of compiling); otherwise it compiled. Medians cover the repo's deploys
  since its first MBS submission, so both sides use the same build.
* ``full_rebuild``: the repo's first verification with an empty ledger, where every node re-ran.
* ``deploy.cadence`` (C10): successful deploys in the history window read, for a labelled per-week estimate.
* ``work`` (C10): the run's DAG priced from scratch, i.e. the sum of each box's T2 seconds recorded when the box
  entered the ledger, per node kind, next to what this run re-ran; plus which submissions verified the reused boxes.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import structlog

from app.mbs import schemas as S

log = structlog.get_logger(__name__)

WINDOW_DAYS = 90  # never read more Roadrunner history than this
PR_EVENTS = ("pull_request", "pull_request_metadata")
_TTL_S = 60.0

_trees: dict[tuple[str, str], str] = {}  # (repo, commit) → tree; a commit's tree never changes
_memo: dict[str, tuple[float, S.SavingsOut]] = {}
_lock = threading.Lock()


def _iso(d: datetime | None) -> str | None:
    return d.astimezone(UTC).isoformat().replace("+00:00", "Z") if d else None


def _ok(r: dict) -> bool:
    return str(r.get("status") or "") == "success"


def _deploy_wfs(r: dict) -> list[dict]:
    return [w for w in r.get("workflows") or [] if "deploy" in str(w.get("n") or "").lower()]


def _steps(r: dict, deploy: bool) -> list[S.SavedStep]:
    out = []
    for w in r.get("workflows") or []:
        if ("deploy" in str(w.get("n") or "").lower()) != deploy:
            continue
        for s in w.get("steps") or []:
            if str(s.get("s") or "") in ("skipped", "blocked", "declined"):
                continue
            a, f = s.get("a"), s.get("f")
            secs = float(f - a) if a and f and f >= a else None
            out.append(S.SavedStep(name=str(s.get("n") or "step"), secs=secs))
    return out


def _step_names(r: dict) -> set[str]:
    return {s.name for s in _steps(r, deploy=False) if s.name != "clone"}


def _run(r: dict, secs: float, base_url: str, deploy: bool = False) -> S.RrRun:
    return S.RrRun(
        number=int(r.get("number") or 0),
        event=r.get("event"),
        commit=r.get("commit"),
        secs=round(float(secs), 1),
        steps=_steps(r, deploy),
        url=f"{base_url}/pipelines/{r['repo_id']}/{r['number']}" if r.get("repo_id") and r.get("number") else None,
        at=_iso(r.get("created")),
    )


def _nearest_rank(xs: list[float], p: float) -> float:
    k = max(1, -(-len(xs) * p // 1))  # ceil(n·p), 1-based
    return xs[int(k) - 1]


def spread(runs: Iterable[tuple[int, float]]) -> S.Spread | None:
    """Median (and p90 once there are 5+ runs) of (pipeline number, seconds)."""
    pairs = sorted(runs, key=lambda x: x[1])
    if not pairs:
        return None
    xs = [s for _, s in pairs]
    n = len(xs)
    med = xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2
    return S.Spread(
        n=n,
        median_s=round(med, 1),
        p90_s=round(_nearest_rank(xs, 0.9), 1) if n >= 5 else None,
        runs=sorted(num for num, _ in pairs),
    )


def compute(
    sub: dict,
    rows: list[dict] | None,
    *,
    tree_of: Callable[[str], str | None],
    artifact_of: Callable[[str], dict | None],
    era_start: datetime | None,
    full_rebuild: dict | None = None,
    base_url: str = "",
    window_start: datetime | None = None,
    now: datetime | None = None,
) -> S.SavingsOut:
    """The pure part: ``rows`` are this repo's ``an_pipelines`` rows (oldest first), ``tree_of(commit)`` the git
    tree of a commit, ``artifact_of(tree)`` the verified release row for a tree (with ``created_at``)."""
    out = S.SavingsOut(submission=str(sub["id"]), repo=sub["repo"], available=rows is not None)
    if full_rebuild:
        out.full_rebuild = S.FullRebuild(
            submission=str(full_rebuild["id"]),
            nodes=int(full_rebuild["nodes"]),
            t2_wall_ms=full_rebuild.get("t2_wall_ms"),
            t2_sum_ms=full_rebuild.get("t2_sum_ms"),
        )
    if rows is None:
        out.problem = "No Roadrunner history on this server."
        return out
    repo = sub["repo"].lower()
    rows = sorted(
        (r for r in rows if str(r.get("repo") or "").lower() == repo),
        key=lambda r: r.get("created") or datetime.min.replace(tzinfo=UTC),
    )
    base = sub.get("base_ref") or "main"
    head, tree = str(sub["head"]).lower(), sub["tree"]

    # ---- the PR's own Roadrunner run (the steps MBS covers were skipped)
    if sub.get("pr") is not None:
        mine = [
            r
            for r in rows
            if r.get("event") in PR_EVENTS and str(r.get("commit") or "").lower() == head and r.get("ci_s") is not None
        ]
        done = [r for r in mine if _ok(r)] or mine
        if done:
            out.ci.mbs = _run(done[-1], done[-1]["ci_s"], base_url)

    # ---- the same code with every check: the push of the same tree to the base branch
    pushes = [r for r in rows if r.get("event") == "push" and r.get("branch") == base and r.get("commit")]
    for r in pushes:
        if _ok(r) and r.get("ci_s") is not None and tree_of(r["commit"]) == tree:
            out.ci.full = _run(r, r["ci_s"], base_url)
            break
    if out.ci.full is None and out.ci.mbs is not None:
        ran = {s.name for s in out.ci.mbs.steps if s.name != "clone"}
        era = [r for r in pushes if not era_start or (r.get("created") and r["created"] >= era_start)]
        wider = [
            (int(r["number"]), float(r["ci_s"]))
            for r in era
            if _ok(r) and r.get("ci_s") is not None and _step_names(r) > ran
        ]
        out.ci.typical = spread(wider)

    # ---- deploys: compiled vs installed the verified binary
    compile_, pull = [], []
    deploys = 0
    for r in rows:
        if not r.get("commit") or r.get("deploy_s") is None or not _ok(r):
            continue
        if not _deploy_wfs(r) or any(str(w.get("s") or "") != "success" for w in _deploy_wfs(r)):
            continue
        if window_start and r.get("created") and r["created"] >= window_start:
            deploys += 1
        if era_start and (not r.get("created") or r["created"] < era_start):
            continue
        t = tree_of(r["commit"])
        if t is None:
            continue
        art = artifact_of(t)
        starts = [w["a"] for w in _deploy_wfs(r) if w.get("a")]
        started = datetime.fromtimestamp(min(starts), UTC) if starts else (r.get("started") or r.get("created"))
        pulled = bool(art and art.get("created_at") and started and art["created_at"] <= started)
        (pull if pulled else compile_).append((int(r["number"]), float(r["deploy_s"])))
        if t == tree and sub.get("state") == "accepted" and out.deploy.this is None:
            out.deploy.this = _run(r, r["deploy_s"], base_url, deploy=True)
            out.deploy.pulled = pulled
    out.deploy.compile = spread(compile_)
    out.deploy.pull = spread(pull)
    if window_start:
        days = ((now or datetime.now(UTC)) - window_start).total_seconds() / 86400
        if days > 0:
            out.deploy.cadence = S.Cadence(deploys=deploys, days=round(days, 2))
    out.since = _iso(era_start)
    return out


# ------------------------------------------------------------------ the cold cost (CONTRACT-CHANGES C10)
RAN = ("ok", "mismatch", "error")


def work(sub: dict, nodes: list[dict], facts: dict[str, dict], sub_of: Callable[[str], dict | None]) -> S.Work | None:
    """The run's DAG priced from scratch: each box at the T2 seconds recorded when it entered the ledger (``facts``
    from ``store.box_facts``), or at this run's own T2 seconds for a box it re-ran that is not in the ledger (a
    rejected run). ``origins`` counts the ledger boxes by the submission that verified them."""
    if not nodes:
        return None
    kinds: dict[str, dict] = {}
    by_origin: dict[str, int] = {}
    for n in nodes:
        f = facts.get(n["key"]) or {}
        ran = n.get("st") in RAN
        own = n.get("secs")
        cold = f.get("secs") if f.get("secs") is not None else (own if ran else None)
        w = kinds.setdefault(
            n.get("kind") or "?",
            {"boxes": 0, "timed": 0, "secs": 0.0, "rerun": 0, "rerun_secs": 0.0, "local": 0.0, "local_n": 0},
        )
        w["boxes"] += 1
        if cold is not None:
            w["timed"] += 1
            w["secs"] += float(cold)
        if ran:
            w["rerun"] += 1
            w["rerun_secs"] += float(own or 0.0)
        if f.get("local") is not None:
            w["local"] += float(f["local"])
            w["local_n"] += 1
        if f.get("submission_id"):
            by_origin[f["submission_id"]] = by_origin.get(f["submission_id"], 0) + 1
    out_kinds = [
        S.WorkKind(
            kind=k,
            boxes=w["boxes"],
            timed=w["timed"],
            secs=round(w["secs"], 3),
            rerun=w["rerun"],
            rerun_secs=round(w["rerun_secs"], 3),
            local_secs=round(w["local"], 3) if w["local_n"] else None,
        )
        for k, w in sorted(kinds.items(), key=lambda kv: -kv[1]["secs"])
    ]
    origins = []
    for sid, count in by_origin.items():
        s = sub_of(sid) or {}
        origins.append(
            S.WorkOrigin(
                submission=sid,
                repo=s.get("repo") or "",
                pr=s.get("pr"),
                ref=s.get("ref"),
                signer=s.get("signer"),
                at=_iso(s.get("created_at")),
                boxes=count,
            )
        )
    origins.sort(key=lambda o: (o.at or "", o.submission))
    local_n = sum(w["local_n"] for w in kinds.values())
    return S.Work(
        boxes=len(nodes),
        timed=sum(k.timed for k in out_kinds),
        secs=round(sum(k.secs for k in out_kinds), 3),
        rerun=sum(k.rerun for k in out_kinds),
        rerun_secs=round(sum(k.rerun_secs for k in out_kinds), 3),
        local_secs=round(sum(w["local"] for w in kinds.values()), 3) if local_n else None,
        kinds=out_kinds,
        origins=origins,
    )


def work_for(mbs, sub: dict) -> S.Work | None:
    """``work`` from the store; None (never an error) when anything is missing, so the page still renders."""
    try:
        nodes = mbs.store.subnodes_get(str(sub["id"]))
        facts = mbs.store.box_facts([n["key"] for n in nodes]) if nodes else {}
        seen: dict[str, dict | None] = {str(sub["id"]): sub}

        def sub_of(sid: str) -> dict | None:
            if sid not in seen:
                seen[sid] = mbs.store.sub_get(sid)
            return seen[sid]

        return work(sub, nodes, facts, sub_of)
    except Exception as e:  # noqa: BLE001 — an enhancement; the rest of the savings view must still answer
        log.warning("mbs.savings.work_failed", error=str(e))
        return None


# ------------------------------------------------------------------ wiring (history, trees, memo)
def history(settings, since: datetime) -> list[dict] | None:
    """``an_pipelines`` rows since ``since``, or None when the app has no analytics database."""
    from app.routers.analytics import _maybe_store

    store = _maybe_store(settings)
    if store is None:
        return None
    try:
        return store.pipelines(since)
    except Exception as e:  # noqa: BLE001 — history is an enhancement; the page must still render
        log.warning("mbs.savings.history_failed", error=str(e))
        return None


def _tree_lookup(mbs, repo: str, rows: list[dict]) -> Callable[[str], str | None]:
    """commit → tree, from MBS's own submissions first, then GitHub (cached for the process)."""
    known: dict[str, str] = {}
    for s in mbs.store.sub_list(repo=repo, limit=200):
        known[str(s["head"]).lower()] = s["tree"]
    want = sorted(
        {
            str(r["commit"]).lower()
            for r in rows
            if r.get("commit") and r.get("event") not in PR_EVENTS and str(r.get("repo") or "").lower() == repo.lower()
        }
    )
    missing = [c for c in want if c not in known and (repo.lower(), c) not in _trees]

    def fetch(c: str) -> tuple[str, str | None]:
        try:
            return c, mbs.gh.commit_tree(repo, c) if mbs.gh else None
        except Exception:  # noqa: BLE001 — one unknown tree only drops that run
            return c, None

    if missing:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for c, t in ex.map(fetch, missing[:200]):
                if t:
                    with _lock:
                        if len(_trees) > 20_000:
                            _trees.clear()
                        _trees[(repo.lower(), c)] = t

    def tree_of(commit: str) -> str | None:
        c = commit.lower()
        return known.get(c) or _trees.get((repo.lower(), c))

    return tree_of


def for_submission(mbs, sub: dict, *, settings=None, rows_for: Callable[[datetime], list[dict] | None] | None = None):
    key = str(sub["id"])
    now = time.monotonic()
    with _lock:
        hit = _memo.get(key)
        if hit and hit[0] > now:
            return hit[1]
    repo = sub["repo"]
    subs = mbs.store.sub_list(repo=repo, limit=200)
    era_start = min((s["created_at"] for s in subs), default=sub["created_at"])
    since = max(era_start - timedelta(days=1), datetime.now(UTC) - timedelta(days=WINDOW_DAYS))
    rows = rows_for(since) if rows_for else history(settings, since)
    seed = [s for s in subs if s["state"] == "accepted" and s["nodes"] and s["frontier"] >= s["nodes"] * 0.9]
    full_rebuild = min(seed, key=lambda s: s["created_at"]) if seed else None
    if rows is not None:
        tree_of = _tree_lookup(mbs, repo, rows)
    else:
        tree_of = lambda _c: None  # noqa: E731
    out = compute(
        sub,
        rows,
        tree_of=tree_of,
        artifact_of=lambda t: mbs.store.artifact_get(repo, t),
        era_start=era_start,
        full_rebuild=full_rebuild,
        base_url=mbs.public_url,
        window_start=since,
    )
    out.work = work_for(mbs, sub)
    with _lock:
        if len(_memo) > 256:
            _memo.clear()
        _memo[key] = (now + _TTL_S, out)
    return out
