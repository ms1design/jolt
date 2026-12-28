# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Stable device-id resolution chain.

Chain: ``/proc/device-tree/serial-number`` → the persisted ``device-id``
file in the state dir (0600 — the *same* file the installer maintains, so
installer and agent share one source of truth) → a fresh UUIDv4 persisted
to that file → a keyed 16-hex digest of ``/etc/machine-id`` when the state
dir is not writable. The raw machine-id is never used or published (its man
page marks it confidential).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from jolt_agent.fsatomic import atomic_write_text

SERIAL_NUMBER_PATH = "/proc/device-tree/serial-number"
MACHINE_ID_PATH = "/etc/machine-id"

# Matches install.sh ``ensure_device_id`` (``${STATE_DIR}/device-id``):
# one persisted file shared by installer and agent.
DEVICE_ID_FILENAME = "device-id"
_MAX_ID_LEN = 64
_FILE_MODE = 0o600

_HASH_KEY = b"jolt-agent-device-id"

LOGGER = logging.getLogger("jolt_agent.device_id")

Reader = Callable[[], str | None]
Writer = Callable[[Path, str], None]


@dataclass(frozen=True)
class ResolvedDeviceId:
    """A resolved device id plus which chain link produced it."""

    value: str
    source: str  # "serial" | "persisted" | "generated" | "machine-id" | "volatile"


def _read_clean(path: Path) -> str | None:
    """Read a small identity file: NUL/whitespace-trimmed printable text.

    Returns None when the file is absent, empty, invalid UTF-8, or contains
    non-printable bytes — callers treat that as a missing identity source so a
    corrupt/partial file is regenerated rather than trusted.
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    cleaned = text.replace("\x00", "").strip()
    if not cleaned or not cleaned.isprintable():
        return None
    return cleaned[:_MAX_ID_LEN] or None


def read_device_tree_serial() -> str | None:
    """The L4T serial number, or None when the node is absent/empty."""
    return _read_clean(Path(SERIAL_NUMBER_PATH))


def read_machine_id() -> str | None:
    """The raw machine-id string, or None when absent."""
    return _read_clean(Path(MACHINE_ID_PATH))


def keyed_machine_id_hash(machine_id: str) -> str:
    """Keyed 16-hex digest of the machine-id — never the raw value."""
    return hmac.new(_HASH_KEY, machine_id.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def persist_device_id(state_dir: Path, value: str) -> None:
    """Write ``state_dir/device-id`` atomically (0600); raises OSError when not writable."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / DEVICE_ID_FILENAME
    atomic_write_text(path, value + "\n", mode=_FILE_MODE, encoding="ascii")


def resolve_device_id(
    state_dir: Path,
    *,
    serial_reader: Reader | None = None,
    machine_id_reader: Reader | None = None,
    writer: Writer | None = None,
) -> ResolvedDeviceId:
    """Resolve the stable device id per the contract chain.

    Readers/writer are injectable for tests; the defaults read the real
    system files. Synchronous by design — callers on an event loop should
    offload with ``asyncio.to_thread``.
    """
    serial = (serial_reader or read_device_tree_serial)()
    if serial:
        return ResolvedDeviceId(value=serial, source="serial")

    persisted = _read_clean(state_dir / DEVICE_ID_FILENAME)
    if persisted:
        return ResolvedDeviceId(value=persisted, source="persisted")

    fresh = str(uuid.uuid4())
    try:
        (writer or persist_device_id)(state_dir, fresh)
    except OSError:
        LOGGER.warning("device-id not persistable; falling back to machine-id digest")
    else:
        return ResolvedDeviceId(value=fresh, source="generated")

    machine_id = (machine_id_reader or read_machine_id)()
    if machine_id:
        return ResolvedDeviceId(value=keyed_machine_id_hash(machine_id), source="machine-id")

    # No stable source at all: a volatile id keeps the agent serving, but the
    # mDNS instance may change across restarts.
    LOGGER.warning("no stable device-id source; using a volatile id")
    return ResolvedDeviceId(value=fresh, source="volatile")
