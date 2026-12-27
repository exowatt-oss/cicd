"""``GET /skill`` (MBS, Merkle Build Service; CONTRACT §17): the canonical ``use-mbs`` SKILL.md + setup prompt."""

from __future__ import annotations

from pathlib import Path

FALLBACK = """---
name: use-mbs
description: >-
  Use MBS (Merkle Build Service) to verify Rust CI locally and submit a signed proof. Triggers on
  "use MBS", "/use-mbs", "verify locally", "mbs submit", "Merkle Build Service".
---
# use-mbs

The canonical skill file (`mbs/skill/use-mbs/SKILL.md`) is not available on this server. Install the CLI with
`gh api repos/Exowatt-Labs/mbs/contents/install.sh -H 'Accept: application/vnd.github.raw' | sh`
and run `mbs setup`.
"""


def skill_path(settings) -> Path:
    p = Path(settings.mbs_skill_path)
    if not p.is_absolute():
        p = (Path(__file__).resolve().parents[3] / p).resolve()
    return p


def skill_md(settings) -> str:
    try:
        return skill_path(settings).read_text(encoding="utf-8")
    except OSError:
        return FALLBACK


INSTALL_MBS = "gh api repos/Exowatt-Labs/mbs/contents/install.sh -H 'Accept: application/vnd.github.raw' | sh"


def setup_prompt(md: str, install: str | None = None) -> str:
    """The copy-paste prompt on cicd → MBS: install the skill, then the CLI, then ``mbs setup``."""
    install = install or install_cmd("https://cicd.apps.exowatt.com")
    return (
        "Set up the `use-mbs` skill (MBS = Merkle Build Service) for yourself, then get this machine ready.\n"
        '1. If you have a tool named `hub_install` (phi), call it with ref "exowatt/use-mbs" and go to step 3.\n'
        "2. Otherwise write the SKILL.md below, byte for byte, to your skills directory:\n"
        "   - Claude Code: ~/.claude/skills/use-mbs/SKILL.md\n"
        "   - Codex CLI: ~/.codex/skills/use-mbs/SKILL.md ; "
        "Cursor: .cursor/rules/use-mbs.mdc (as an always-apply rule)\n"
        "   - anything else: your agent's skills/instructions directory, or keep it in AGENTS.md.\n"
        "   Do not fetch anything from the network to do this; the full text is embedded here.\n"
        "3. Install mbs and run setup (bounded, non-interactive; setup never prompts and is safe to re-run):\n"
        f'   timeout 180 sh -c "{INSTALL_MBS}"\n'
        f"   (Python-only fallback: timeout 180 sh -c '{install}')\n"
        "   timeout 300 mbs setup\n"
        "   Fix every ✗ line it prints (each shows the exact command), then run `mbs setup` again.\n"
        "4. Report in two lines: where the skill went, and the `mbs setup` verdict (ready, or what is left).\n"
        "----- BEGIN SKILL.md -----\n"
        f"{md}{'' if md.endswith(chr(10)) else chr(10)}"
        "----- END SKILL.md -----\n"
    )


def install_cmd(public_url: str) -> str:
    base = public_url.rstrip("/")
    return f'curl -fsSL -H "Authorization: Bearer $(gh auth token)" {base}/api/mbs/v1/cli/install.sh | sh'
