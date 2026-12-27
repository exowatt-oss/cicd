"""Touching a clone the LMNOP worker can write to, from a process that holds the app's credentials.

The CLI (``./bin/lmnop``) runs as the app user with the app's env file; the clone under
/var/tmp/lmnop is group-shared with the sandboxed ``lmnop`` worker user, which can edit anything
in it, ``.git/config`` included, and swap files for symlinks. So every git this process runs there
overrides the config keys that make git execute something or send things elsewhere, and every
file it reads there is opened component by component without following a symlink.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

# Command-line `-c` beats .git/config and anything it includes.
GIT_HARDEN: tuple[str, ...] = (
    "-c", "safe.directory=*",
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.sshCommand=false",
    "-c", "core.askPass=",
    "-c", "core.pager=cat",
    "-c", "core.alternateRefsCommand=",
    "-c", "core.untrackedCache=false",
    "-c", "credential.helper=",
    "-c", "diff.external=",
    "-c", "protocol.allow=never",
    "-c", "protocol.https.allow=always",
    "-c", "http.proxy=",
)  # fmt: skip


class Unsafe(Exception):
    pass


def open_beneath(root: Path, rel: str) -> int:
    """An O_RDONLY fd for ``root/rel``, refusing a symlink (or ``..``) at every component: what is
    read is always inside ``root``, whatever the worker swaps in meanwhile. Caller closes it."""
    parts = [x for x in rel.split("/") if x not in ("", ".")]
    if not parts or ".." in parts:
        raise Unsafe(f"{rel!r}: not a path inside the tree")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        out = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except OSError as e:
        raise Unsafe(f"{rel!r}: {e.strerror}") from None
    finally:
        os.close(fd)
    if not stat.S_ISREG(os.fstat(out).st_mode):
        os.close(out)
        raise Unsafe(f"{rel!r}: not a regular file")
    return out
