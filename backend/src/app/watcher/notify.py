"""Slack notifier (Slack app "CICD App", bot token, chat:write + chat:write.public).

Three modes, decided by settings — never by the caller:

* ``disabled`` — no token, no channel, or ``SLACK_ENABLED=false`` (the default
  until #ci-alerts exists and Felipe approves posting). Nothing is sent.
* ``dry_run``  — ``SLACK_DRY_RUN=true``: the exact message is rendered and
  returned (the tick stores it on the event) but never sent.
* ``enabled``  — ``chat.postMessage`` to ``SLACK_CHANNEL``.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from app.config import Settings


@dataclass(frozen=True)
class Notice:
    title: str
    body: str
    level: str = "info"  # info | warn | ok

    def text(self) -> str:
        icon = {"warn": ":rotating_light:", "ok": ":white_check_mark:"}.get(self.level, ":information_source:")
        return f"{icon} *{self.title}*\n{self.body}"


def mode(settings: Settings) -> str:
    if not settings.slack_enabled or not settings.slack_channel or not settings.slack_bot_token.get_secret_value():
        return "disabled"
    return "dry_run" if settings.slack_dry_run else "enabled"


def send(settings: Settings, notice: Notice, *, base_url: str = "https://slack.com/api") -> dict:
    """Returns {"mode": ..., "text": ..., "ok": bool|None, "error": str|None}. Never raises."""
    m = mode(settings)
    out: dict = {"mode": m, "text": notice.text(), "ok": None, "error": None}
    if m != "enabled":
        return out
    try:
        r = httpx.post(
            f"{base_url}/chat.postMessage",
            headers={"Authorization": f"Bearer {settings.slack_bot_token.get_secret_value()}"},
            json={"channel": settings.slack_channel, "text": notice.text(), "unfurl_links": False},
            timeout=8,
        )
        body = r.json()
        out["ok"] = bool(body.get("ok"))
        out["error"] = body.get("error")
    except (httpx.HTTPError, ValueError) as e:
        out["ok"], out["error"] = False, type(e).__name__
    return out
