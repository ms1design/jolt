"""Atomic small-state writes — a power cut never halves a state file.

``Path.write_text`` truncates-then-writes: the lights-out mid-write case
leaves a zero-byte or partial control-state / token file (the boot flag,
the pairing secret). Every persisted-once-read-often artifact goes through
:func:`atomic_write_text`: unique temp file + fsync + ``rename(2)`` + dir
fsync — the same discipline the upgrade path applies to the ``current``
symlink.
"""

from __future__ import annotations

import os
import tempfile
from contextlib import suppress
from pathlib import Path

__all__ = ["atomic_write_text"]


def atomic_write_text(
    path: Path, text: str, *, mode: int | None = None, encoding: str = "utf-8"
) -> None:
    """Write ``text`` to ``path``; readers see old-or-new, never partial.

    A UNIQUE temp file per write (``mkstemp`` in the target directory) keeps
    concurrent writers from truncating/removing each other's inode.
    ``mode`` (e.g. ``0o600`` for the token) is applied to the descriptor
    before the first byte is written — never a default-umask window. The
    directory fsync makes the rename itself survive powerloss. On failure
    the temp file is best-effort removed and the previous contents stand.
    """
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            fd = -1
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)
    except BaseException:
        if fd >= 0:
            with suppress(OSError):
                os.close(fd)
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(path.parent)


def _fsync_dir(path: Path) -> None:
    """fsync a directory so a rename inside it survives powerloss."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:  # best effort — the rename already happened
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
