"""Demo PR reviewer stats API (local dev / visual QA only; never prod).

Speaks the gh-pr-reviewer ``/api/v1/stats/{summary,reviews}`` contract. Reviews are
generated per day from a seed, so a past day always holds the same reviews and the
summary is computed from the same rows the feed pages through.
"""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

HISTORY_DAYS = 38  # the demo reviewer went live this long ago
V2_DAYS = 21  # Wingman v2 replaced the single-model Sol-high reviewer this many days ago
ROUTE_TELEMETRY_H = 52  # reviews finished this recently carry per-PR route telemetry
REPOS = [
    ("exowatt-oss/cicd", 5),
    ("Exowatt-Labs/feads", 5),
    ("Exowatt-Labs/bingo", 3),
    ("Exowatt-Labs/legal-tracker", 3),
    ("Exowatt-Labs/fluxbots", 4),
    ("Exowatt-Labs/app-platform", 3),
    ("Exowatt-Labs/inventory-management", 2),
    ("Exowatt-Labs/hypergoose", 2),
    ("Exowatt-Labs/Forge", 2),
    ("Exowatt-Labs/lightspeed", 1),
    ("Exowatt-EMS/cloud-ems-ui", 4),
    ("Exowatt-EMS/cloud-ems-api", 3),
    ("Exowatt-EMS/site-controller", 3),
    ("Exowatt-EMS/site-ems-ui", 2),
    ("Exowatt-EMS/deployments", 1),
    ("Exowatt-PhysicalAI/orb-sim", 3),
    ("Exowatt-PhysicalAI/vla-train", 2),
    ("Exowatt-PhysicalAI/robot-description", 1),
]
# Wingman v2 gateway rates, USD per 1M tokens: (fresh input, cached input, output).
MODEL_RATES = {"sol": (2.20, 0.11, 11.00), "terra": (1.10, 0.055, 5.50), "luna": (0.11, 0.011, 0.55)}
ENGINE = {
    "name": "v2_a57",
    "label": "Wingman v2 (A57)",
    "router": "Graft v2 L14 CPU",
    "router_status": "active",
    "models": ["sol", "terra", "luna"],
    "kv_stagger_s": 1.5,
    "graft_load_ms": 412.7,
}
LANE = {"fast": "T0", "balanced": "T1", "squad": "T2"}
FALLBACKS = [("fallback_no_hunks", 5), ("fallback_unavailable", 1), ("fallback_error", 1)]
AUTHORS = ["astherath", "tchild", "rinfante", "mpatel-exo", "jlee-exo", "skhan", "dnguyen-exo", "agarcia-exo"]
TITLES = [
    "Add retry with jitter to the upstream client",
    "Fix timezone drift in the daily rollup",
    "Bump pydantic and regenerate the API schema",
    "Paginate the history endpoint by cursor",
    "Show deploy freshness on the status card",
    "Guard against empty manifests in the validator",
    "Move secrets loading into settings",
    "Cache the roster lookup for 60 s",
    "Split the poller into its own task",
    "Add an index on (repo, created_at)",
    "Handle 409 from the provisioning API",
    "Tighten CSP headers on the SPA",
    "Refactor site topology parsing",
    "Add Modbus timeout to the inverter driver",
    "Make the BESS SOC chart readable in dark mode",
    "Drop the legacy /v0 routes",
]
SKIP_WEIGHTS = [
    ("draft", 30),
    ("bot", 26),
    ("lockfile_only", 9),
    ("merged_during_wait", 12),
    ("closed", 3),
    ("opted_out", 5),
    ("daily_cap", 2),
    ("unchanged_diff", 6),
    ("max_rounds", 4),
]


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _day0(now: float) -> int:
    return int(now // 86400)


def _reviews_for_day(day: int, legacy: bool = False) -> list[dict[str, Any]]:
    """Every review event of one UTC day (unix day number), deterministic.

    `legacy` days ran the single-model Sol-high reviewer (engine ``sol_prod``, no routing);
    later days run Wingman v2 (``v2_a57``) with a Graft route per review."""
    rnd = random.Random(f"prr-demo-{day}")
    start = datetime.fromtimestamp(day * 86400, tz=UTC)
    weekend = start.weekday() >= 5
    n = rnd.randint(1, 4) if weekend else rnd.randint(9, 24)
    out = []
    names = [r for r, _ in REPOS]
    weights = [w for _, w in REPOS]
    for i in range(n):
        repo = rnd.choices(names, weights)[0]
        pr = 40 + (day % 1000) % 300 + rnd.randint(0, 60)
        ready = start + timedelta(hours=rnd.uniform(13, 24) if not weekend else rnd.uniform(14, 22), seconds=i)
        roll = rnd.random()
        status = "posted" if roll < 0.8 else "skipped" if roll < 0.975 else "failed"
        kind = rnd.choices(["full", "on_demand"], [93, 7])[0]
        title = rnd.choice(TITLES)
        sha = f"{rnd.getrandbits(160):040x}"
        row: dict[str, Any] = {
            "id": f"r{day}-{i}",
            "repo": repo,
            "pr": pr,
            "pr_title": title,
            "pr_url": f"https://github.com/{repo}/pull/{pr}",
            "author": rnd.choice(AUTHORS),
            "kind": kind,
            "head_sha": sha,
            "ready_at": _iso(ready),
            "started_at": None,
            "finished_at": None,
            "wait_s": None,
            "latency_s": None,
            "cost_usd": None,
            "tokens_in": None,
            "tokens_out": None,
            "tokens_cached": None,
            "findings": None,
            "status": status,
            "skip_reason": None,
            "review_url": None,
            "engine": "sol_prod" if legacy else "v2_a57",
            "route": None,
        }
        if status == "skipped":
            reason = rnd.choices([r for r, _ in SKIP_WEIGHTS], [w for _, w in SKIP_WEIGHTS])[0]
            row.update(skip_reason=reason, finished_at=_iso(ready), wait_s=0.0, latency_s=0.0, cost_usd=0.0)
            if reason in ("bot", "draft"):
                row["author"] = "exowatt-renovate[bot]" if reason == "bot" else row["author"]
        else:
            wait = rnd.uniform(4, 40)
            started = ready + timedelta(seconds=wait)
            # Graft routes the diff: fast lane (Terra), balanced lane (Sol), or the squad
            # (code-first Sol-medium workers sharing a KV-cache prefix + a Luna second pass).
            tier = rnd.choices(["fast", "balanced", "squad"], [30, 45, 25])[0]
            fallback = None
            if not legacy and rnd.random() < 0.12:  # Graft unsure, offline or no hunks: Sol lanes
                fallback = rnd.choices([f for f, _ in FALLBACKS], [w for _, w in FALLBACKS])[0]
            if legacy or fallback:
                tier = "balanced"  # the Sol lanes take the whole diff
            base = {"fast": 70, "balanced": 240 if legacy else 120, "squad": 160}[tier]
            latency = rnd.lognormvariate(math.log(base), 0.4)
            tin = int(rnd.lognormvariate(math.log({"fast": 14_000, "balanced": 30_000, "squad": 60_000}[tier]), 0.55))
            tout = int(rnd.lognormvariate(math.log({"fast": 1_800, "balanced": 3_400, "squad": 5_200}[tier]), 0.35))
            cached = int(tin * rnd.uniform(0.3, 0.7 if tier == "squad" else 0.5))
            sol_workers = rnd.choice([2, 3])
            if tier == "fast":
                shares = [("terra", 1.0, 1)]
            elif tier == "balanced":
                shares = [("sol", 1.0, 1)]
            else:
                shares = [("sol", 0.8, sol_workers), ("luna", 0.2, 1)]
            if not legacy:
                row["route"] = _route(rnd, tier, fallback, sol_workers)
            calls = []
            for model, share, n_calls in shares:
                fresh_r, cached_r, out_r = MODEL_RATES[model]
                m_in, m_c, m_out = int(tin * share), int(cached * share), int(tout * share)
                c = ((m_in - m_c) * fresh_r + m_c * cached_r + m_out * out_r) / 1e6
                calls.append({"model": model, "calls": n_calls, "cost_usd": c, "tokens_in": m_in,
                              "tokens_out": m_out, "tokens_cached": m_c})  # fmt: skip
            cost = sum(c["cost_usd"] for c in calls)
            row["_calls"] = calls
            row.update(
                started_at=_iso(started),
                finished_at=_iso(started + timedelta(seconds=latency)),
                wait_s=round(wait, 1),
                latency_s=round(latency, 1),
                tokens_in=tin,
                tokens_out=tout,
                tokens_cached=cached,
            )
            if status == "posted":
                crit = 1 if rnd.random() < 0.08 else 0
                row.update(
                    cost_usd=round(cost, 4),
                    findings={
                        "critical": crit,
                        "major": rnd.choices([0, 1, 2, 3], [45, 30, 17, 8])[0],
                        "minor": rnd.choices([0, 1, 2, 3, 4], [25, 25, 25, 15, 10])[0],
                        "suggestions": rnd.randint(0, 5),
                    },
                    review_url=f"https://github.com/{repo}/pull/{pr}#pullrequestreview-{rnd.randint(2, 3) * 10**9 + i}",
                )
            else:
                partial = started + timedelta(seconds=latency / 3)
                frac = rnd.uniform(0.1, 0.6)
                for c in calls:
                    c["cost_usd"] *= frac
                row.update(cost_usd=round(cost * frac, 4), finished_at=_iso(partial))
                if rnd.random() < 0.4:
                    row["route"] = None  # failed while fetching the diff, before Graft saw it
        out.append(row)
    return out


def _route(rnd: random.Random, tier: str, fallback: str | None, sol_workers: int) -> dict[str, Any]:
    """Graft's decision for one review, rolled up like the reviewer does across chunks."""
    if fallback:
        hunks = 0 if fallback == "fallback_no_hunks" else rnd.randint(2, 12)
        return {"tier": "T1", "source": fallback, "p_chunk": None, "hunks": hunks, "cpu_ms": None,
                "workers": 1, "models": ["sol"]}  # fmt: skip
    hunks = {"fast": rnd.randint(1, 5), "balanced": rnd.randint(3, 14), "squad": rnd.randint(8, 28)}[tier]
    lo, hi = {"fast": (0.04, 0.32), "balanced": (0.33, 0.66), "squad": (0.67, 0.97)}[tier]
    models = {"fast": ["terra"], "balanced": ["sol"], "squad": ["sol", "luna"]}[tier]
    return {
        "tier": LANE[tier],
        "source": "graft_v2",
        "p_chunk": round(rnd.uniform(lo, hi), 2),
        "hunks": hunks,
        "cpu_ms": round(rnd.lognormvariate(math.log(14 + 1.1 * hunks), 0.3), 1),
        "workers": sol_workers + 1 if tier == "squad" else 1,
        "models": models,
    }


def _q(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(q * (len(s) - 1) + 0.5))], 1)


def _time(r: dict[str, Any]) -> str:
    return r.get("finished_at") or r.get("started_at") or r.get("ready_at") or ""


def all_reviews(now: float) -> list[dict[str, Any]]:
    """Finished reviews up to `now`, newest first."""
    today = _day0(now)
    rows: list[dict[str, Any]] = []
    for day in range(today - HISTORY_DAYS, today + 1):
        rows.extend(_reviews_for_day(day, legacy=today - day > V2_DAYS))
    cut = _iso(datetime.fromtimestamp(now, tz=UTC))
    rows = [r for r in rows if _time(r) and _time(r) <= cut]
    # Route telemetry shipped recently: older Wingman v2 reviews carry no route.
    telemetry = _iso(datetime.fromtimestamp(now, tz=UTC) - timedelta(hours=ROUTE_TELEMETRY_H))
    for r in rows:
        if _time(r) < telemetry:
            r["route"] = None
    rows.sort(key=_time, reverse=True)
    return rows


def reviews_page(now: float, limit: int, before: str | None, repo: str | None) -> dict[str, Any]:
    rows = all_reviews(now)
    if repo:
        rows = [r for r in rows if r["repo"] == repo]
    if before:
        rows = [r for r in rows if _time(r) < before]
    page = [{k: v for k, v in r.items() if k != "_calls"} for r in rows[:limit]]
    more = len(rows) > limit
    return {"reviews": page, "next_before": _time(page[-1]) if more and page else None}


def summary(now: float, days: int) -> dict[str, Any]:
    days = max(1, min(90, days))
    t_now = datetime.fromtimestamp(now, tz=UTC)
    since = _iso(t_now - timedelta(days=days))
    rows = [r for r in all_reviews(now) if _time(r) >= since]
    posted = [r for r in rows if r["status"] == "posted"]
    billed = [r for r in rows if (r.get("cost_usd") or 0) > 0]
    skipped = Counter(r["skip_reason"] for r in rows if r["status"] == "skipped")

    daily: dict[str, dict[str, Any]] = {}
    for k in range(days - 1, -1, -1):
        d = (t_now - timedelta(days=k)).date().isoformat()
        daily[d] = {"date": d, "reviews": 0, "cost_usd": 0.0, "skipped": 0}
    by_repo: dict[str, dict[str, Any]] = defaultdict(lambda: {"reviews": 0, "cost_usd": 0.0, "last_review_at": None})
    for r in rows:
        d = _time(r)[:10]
        if d not in daily:
            continue
        daily[d]["cost_usd"] += r.get("cost_usd") or 0.0
        if r["status"] == "posted":
            daily[d]["reviews"] += 1
            b = by_repo[r["repo"]]
            b["reviews"] += 1
            b["last_review_at"] = max(b["last_review_at"] or "", _time(r))
        if r["status"] == "skipped":
            daily[d]["skipped"] += 1
        if (r.get("cost_usd") or 0) > 0:
            by_repo[r["repo"]]["cost_usd"] += r["cost_usd"]

    models: dict[str, dict[str, Any]] = {}
    for r in rows:
        for c in r.get("_calls") or []:
            m = models.setdefault(c["model"], {"model": c["model"], "calls": 0, "cost_usd": 0.0,
                                               "tokens_in": 0, "tokens_out": 0, "tokens_cached": 0})  # fmt: skip
            for k in ("calls", "cost_usd", "tokens_in", "tokens_out", "tokens_cached"):
                m[k] += c[k]
    by_model = sorted(
        ({**m, "cost_usd": round(m["cost_usd"], 4)} for m in models.values()),
        key=lambda m: (-m["cost_usd"], -m["calls"], m["model"]),
    )

    # Live: one review running, one waiting out its 5-minute window (cycles every 7 min).
    phase = now % 420
    rnd = random.Random(f"prr-live-{int(now // 420)}")
    names = [r for r, _ in REPOS]
    running = [
        {
            "repo": rnd.choice(names),
            "pr": rnd.randint(100, 400),
            "kind": rnd.choice(["full", "on_demand"]),
            "started_at": _iso(t_now - timedelta(seconds=phase)),
        }
    ]
    ready = t_now + timedelta(seconds=300 - phase % 300)
    queued = [{"repo": rnd.choice(names), "pr": rnd.randint(100, 400), "ready_at": _iso(ready)}]

    month_start = t_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    mtd = sum((r.get("cost_usd") or 0.0) for r in all_reviews(now) if _time(r) >= _iso(month_start))
    live_since = (t_now - timedelta(days=HISTORY_DAYS)).replace(hour=14, minute=0, second=0, microsecond=0)

    routed = [r["route"] for r in rows if r.get("route")]
    graft = [x for x in routed if x["source"] == "graft_v2"]
    cpu = [x["cpu_ms"] for x in graft if x["cpu_ms"] is not None]
    routing = {
        "classified_reviews": len(routed),
        "graft_classified": len(graft),
        "fallback_reviews": len(routed) - len(graft),
        "tiers": {t: sum(1 for x in routed if x["tier"] == t) for t in ("T0", "T1", "T2")},
        "graft_cpu_ms_p50": _q(cpu, 0.5),
        "graft_cpu_ms_p95": _q(cpu, 0.95),
        "graft_cpu_ms_avg": round(sum(cpu) / len(cpu), 1) if cpu else None,
        "total_hunks": sum(x["hunks"] or 0 for x in routed),
    }

    return {
        "generated_at": _iso(t_now),
        "version": "2.0.0",
        "model": "Wingman v2 (A57)",
        "effort": "medium",
        "engine": dict(ENGINE),
        "orgs": [
            {"org": "Exowatt-Labs", "installation_id": 87_123_456, "repos_covered": 96, "cutoff": _iso(live_since)},
            {
                "org": "Exowatt-EMS",
                "installation_id": 87_123_789,
                "repos_covered": 23,
                "cutoff": _iso(live_since + timedelta(days=9)),
            },
            {
                "org": "Exowatt-PhysicalAI",
                "installation_id": 87_124_011,
                "repos_covered": 14,
                "cutoff": _iso(live_since + timedelta(days=24)),
            },
            # The rename placeholder: listed by the reviewer, no app installed, nothing covered.
            {"org": "Exowatt-ExoDyne", "installation_id": None, "repos_covered": None, "cutoff": None},
        ],
        "poller": {
            "state": "running",
            "last_poll_at": _iso(t_now - timedelta(seconds=now % 60)),
            # A past GitHub hiccup the poller has since recovered from (polls after it succeeded).
            "last_error": "GitHub 502: Bad Gateway (GET /installation/repositories)",
            "last_error_at": _iso(t_now - timedelta(minutes=28)),
            "running": running,
            "queued": queued,
        },
        "budget": {
            "monthly_cap_usd": 1500.0,
            "spend_usd": round(mtd, 2),
            "window_reset_at": _iso(next_month),
            "guard": "ok",
        },
        "totals": {
            "reviews_posted": len(posted),
            "billed_reviews": len(billed),
            "cost_usd": round(sum(r.get("cost_usd") or 0.0 for r in rows), 4),
            "tokens_in": sum(r.get("tokens_in") or 0 for r in rows),
            "tokens_out": sum(r.get("tokens_out") or 0 for r in rows),
            "tokens_cached": sum(r.get("tokens_cached") or 0 for r in rows),
            "inline_comments": sum(f["critical"] + f["major"] + f["minor"] for r in posted if (f := r.get("findings"))),
            "skipped": {k: skipped.get(k, 0) for k, _ in SKIP_WEIGHTS},
        },
        "daily": [{**d, "cost_usd": round(d["cost_usd"], 4)} for d in daily.values()],
        "by_repo": [{"repo": k, **v, "cost_usd": round(v["cost_usd"], 4)} for k, v in by_repo.items()],
        "by_model": by_model,
        "routing": routing,
        "copilot_baseline": {"usd_per_review": 1.26},
    }
