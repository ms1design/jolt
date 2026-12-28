# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Async filesystem and subprocess seams shared by the agent's probes."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping, Sequence
from pathlib import Path


async def read_text_file(path: str) -> str | None:
    """Read a small sysfs/proc/device-tree file off the event loop.

    Device-tree strings are NUL-terminated and sysfs files end in newlines:
    NULs are dropped and outer whitespace trimmed. Returns ``None`` when the
    file is absent or empty.
    """

    def _read() -> str | None:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        cleaned = text.replace("\x00", "").strip()
        return cleaned or None

    return await asyncio.to_thread(_read)


async def read_text_file_raw(path: str) -> str | None:
    """Read a small file verbatim off the event loop; ``None`` when absent."""
    return await asyncio.to_thread(_read_raw, path)


def _read_raw(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


async def list_dir(path: str) -> list[str] | None:
    """Sorted directory entry names; ``None`` when the directory is absent."""

    def _list() -> list[str] | None:
        try:
            return sorted(entry.name for entry in Path(path).iterdir())
        except OSError:
            return None

    return await asyncio.to_thread(_list)


async def run_command(
    command: Sequence[str],
    timeout: float,
    *,
    env: Mapping[str, str] | None = None,
    check_returncode: bool = True,
) -> str | None:
    """Run a subprocess via ``asyncio.create_subprocess_exec``; stripped stdout.

    Returns ``None`` when the binary is missing, the timeout budget expires
    (the process is killed), or — with ``check_returncode`` — the command
    exits non-zero. Never blocks the loop. ``env`` overlays the inherited
    environment when supplied.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={**os.environ, **env} if env else None,
        )
    except OSError:
        return None
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (TimeoutError, asyncio.TimeoutError):  # distinct classes on py3.10
        proc.kill()
        await proc.wait()
        return None
    if check_returncode and proc.returncode != 0:
        return None
    if stdout is None:
        return None
    output = stdout.decode("utf-8", errors="replace").strip()
    return output or None


__all__ = ["list_dir", "read_text_file", "read_text_file_raw", "run_command"]
