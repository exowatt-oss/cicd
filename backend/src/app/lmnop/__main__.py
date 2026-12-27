"""``python -m app.lmnop <cmd>`` (see :mod:`app.lmnop.cli`)."""

from __future__ import annotations

import sys

from app.lmnop.cli import main

if __name__ == "__main__":
    sys.exit(main())
