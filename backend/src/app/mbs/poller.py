"""MBS (Merkle Build Service) T2 result poller: an asyncio task in the cicd process (CONTRACT §8.4).

One replica works at a time (``mbs_lease`` row ``t2-poller``, TTL 30 s). Each tick runs
:func:`app.mbs.t2.poll_once` in a worker thread. Errors are logged and the loop keeps going.
"""

from __future__ import annotations

import asyncio
import os
import socket

import structlog

log = structlog.get_logger("mbs.poller")
LEASE = "t2-poller"


async def run(app, interval_s: float) -> None:
    from app.mbs import t2

    owner = f"{socket.gethostname()}:{os.getpid()}"
    while True:
        try:
            mbs = getattr(app.state, "mbs", None)
            if mbs is not None and mbs.wp is not None:
                got = await asyncio.to_thread(mbs.store.lease_acquire, LEASE, owner, max(30.0, interval_s * 5))
                if got:
                    stats = await asyncio.to_thread(t2.poll_once, mbs)
                    if stats.get("finished"):
                        log.info("t2_poll", **stats)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - keep polling
            log.warning("t2_poll_failed", error=type(e).__name__, detail=str(e)[:300])
        await asyncio.sleep(interval_s)


def start(app, settings) -> asyncio.Task | None:
    if not settings.mbs_enabled:
        return None
    try:
        from app.mbs.wiring import build_mbs

        app.state.mbs = build_mbs(settings)
    except Exception as e:  # noqa: BLE001 - MBS must never stop cicd from starting
        log.error("mbs_init_failed", error=type(e).__name__, detail=str(e)[:300])
        return None
    return asyncio.create_task(run(app, float(settings.mbs_poll_interval_s)), name="mbs-t2-poller")


async def stop(app, task: asyncio.Task | None) -> None:
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
    mbs = getattr(app.state, "mbs", None)
    if mbs is not None:
        try:
            mbs.close()
        except Exception:  # noqa: BLE001
            pass
