# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Device-id chain precedence with injectable readers."""

from __future__ import annotations

import stat
import uuid
from pathlib import Path

import pytest

from jolt_agent import device_id
from jolt_agent.fsatomic import atomic_write_text as fs_atomic_write_text

FILENAME = device_id.DEVICE_ID_FILENAME


def test_serial_wins_over_persisted_file(tmp_path: Path) -> None:
    (tmp_path / FILENAME).write_text("persisted-id\n", encoding="ascii")
    resolved = device_id.resolve_device_id(tmp_path, serial_reader=lambda: "SERIAL123")
    assert resolved == device_id.ResolvedDeviceId(value="SERIAL123", source="serial")


def test_persisted_file_used_when_serial_missing(tmp_path: Path) -> None:
    (tmp_path / FILENAME).write_text("persisted-id\n", encoding="ascii")
    resolved = device_id.resolve_device_id(
        tmp_path, serial_reader=lambda: None, machine_id_reader=lambda: "mid"
    )
    assert resolved.value == "persisted-id"
    assert resolved.source == "persisted"


def test_uuid_generated_and_persisted_0600(tmp_path: Path) -> None:
    resolved = device_id.resolve_device_id(
        tmp_path, serial_reader=lambda: None, machine_id_reader=lambda: "mid"
    )
    assert resolved.source == "generated"
    parsed = uuid.UUID(resolved.value)  # raises when not a UUID
    assert parsed.version == 4
    path = tmp_path / FILENAME
    assert path.read_text(encoding="ascii").strip() == resolved.value
    assert path.stat().st_mode & 0o777 == 0o600
    # Second resolution reads the persisted file — identity is stable.
    again = device_id.resolve_device_id(tmp_path, serial_reader=lambda: None)
    assert again.value == resolved.value
    assert again.source == "persisted"


def test_empty_persisted_file_regenerates(tmp_path: Path) -> None:
    (tmp_path / FILENAME).write_text("  \n", encoding="ascii")
    resolved = device_id.resolve_device_id(tmp_path, serial_reader=lambda: None)
    assert resolved.source == "generated"
    assert (tmp_path / FILENAME).read_text(encoding="ascii").strip() == resolved.value


@pytest.mark.parametrize(
    "corrupt",
    [b"", b"  \n\t", b"\x00\x00\n", b"\xff\xfe\x00not-utf8", b"good\x01control"],
)
def test_corrupt_persisted_file_regenerates_atomically(tmp_path: Path, corrupt: bytes) -> None:
    path = tmp_path / FILENAME
    path.write_bytes(corrupt)
    path.chmod(0o644)

    resolved = device_id.resolve_device_id(
        tmp_path, serial_reader=lambda: None, machine_id_reader=lambda: "mid"
    )

    assert resolved.source == "generated"
    uuid.UUID(resolved.value)
    assert path.read_text(encoding="ascii").strip() == resolved.value
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    # A second resolution is stable, reading the repaired file.
    again = device_id.resolve_device_id(tmp_path, serial_reader=lambda: None)
    assert again.value == resolved.value
    assert again.source == "persisted"


def test_persist_device_id_uses_atomic_write_0600(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[Path, int | None]] = []
    real = fs_atomic_write_text

    def spy(
        path: Path,
        text: str,
        *,
        mode: int | None = None,
        encoding: str = "utf-8",
    ) -> None:
        calls.append((path, mode))
        real(path, text, mode=mode, encoding=encoding)

    monkeypatch.setattr(device_id, "atomic_write_text", spy)
    device_id.persist_device_id(tmp_path, "stable-id")
    assert calls == [(tmp_path / FILENAME, 0o600)]
    assert stat.S_IMODE((tmp_path / FILENAME).stat().st_mode) == 0o600


def test_machine_id_digest_when_state_dir_unwritable(tmp_path: Path) -> None:
    def failing_writer(_state_dir: Path, _value: str) -> None:
        raise OSError("read-only state dir")

    resolved = device_id.resolve_device_id(
        tmp_path,
        serial_reader=lambda: None,
        machine_id_reader=lambda: "deadbeefdeadbeef",
        writer=failing_writer,
    )
    assert resolved.source == "machine-id"
    assert resolved.value == device_id.keyed_machine_id_hash("deadbeefdeadbeef")
    # Never the raw machine-id: keyed, 16 hex chars, stable.
    assert resolved.value != "deadbeefdeadbeef"
    assert len(resolved.value) == 16
    int(resolved.value, 16)


def test_no_machine_id_either_yields_volatile_id(tmp_path: Path) -> None:
    def failing_writer(_state_dir: Path, _value: str) -> None:
        raise OSError("read-only state dir")

    resolved = device_id.resolve_device_id(
        tmp_path,
        serial_reader=lambda: None,
        machine_id_reader=lambda: None,
        writer=failing_writer,
    )
    assert resolved.source == "volatile"
    uuid.UUID(resolved.value)


def test_hash_is_stable_and_keyed() -> None:
    first = device_id.keyed_machine_id_hash("machine-1")
    second = device_id.keyed_machine_id_hash("machine-1")
    other = device_id.keyed_machine_id_hash("machine-2")
    assert first == second
    assert first != other


def test_defaults_read_real_files_without_crashing(tmp_path: Path) -> None:
    resolved = device_id.resolve_device_id(tmp_path)
    assert isinstance(resolved.value, str)
    assert resolved.value
    assert resolved.source in {"serial", "generated"}


@pytest.mark.parametrize("content", ["", "\x00", "   \n\x00  "])
def test_blank_serial_is_ignored(tmp_path: Path, content: str) -> None:
    serial_file = tmp_path / "serial-number"
    serial_file.write_text(content, encoding="utf-8")
    resolved = device_id.resolve_device_id(
        tmp_path, serial_reader=lambda: device_id._read_clean(serial_file)
    )
    assert resolved.source == "generated"
