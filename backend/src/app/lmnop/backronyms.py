"""The recursive backronyms (``backronyms.json``; the first word is always LMNOP)."""

from __future__ import annotations

import json
import random
from functools import lru_cache
from pathlib import Path
from typing import Any

PATH = Path(__file__).with_name("backronyms.json")


@lru_cache
def entries() -> tuple[dict[str, Any], ...]:
    return tuple(json.loads(PATH.read_text(encoding="utf-8")))


def get(index: int) -> dict[str, Any]:
    e = entries()[index]
    return {"index": index, "text": e["text"], "words": list(e["words"])}


def pick(not_: int | None = None, *, rng: random.Random | None = None) -> dict[str, Any]:
    """A random entry, never the one at ``not_`` (when there is more than one)."""
    n = len(entries())
    choices = [i for i in range(n) if i != not_] or list(range(n))
    return get((rng or random).choice(choices))
