"""fsatomic: the power-cut-safe write primitive."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from jolt_agent.fsatomic import atomic_write_text


def test_write_then_reread_and_overwrite(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    atomic_write_text(path, '{"a": 1}\n')
    assert path.read_text(encoding="utf-8") == '{"a": 1}\n'

    atomic_write_text(path, '{"a": 2}\n')
    assert path.read_text(encoding="utf-8") == '{"a": 2}\n'
    assert not path.with_name("state.json.tmp").exists()  # no temp litter
    assert not list(tmp_path.glob(".*.tmp"))


def test_mode_applies_atomically(tmp_path: Path) -> None:
    path = tmp_path / "token"
    atomic_write_text(path, "secret\n", mode=0o600)
    assert (path.stat().st_mode & 0o777) == 0o600


def test_temp_file_mode_is_restrictive_during_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "token"
    observed: list[int] = []
    real_fsync = os.fsync

    def spy_fsync(fd: int) -> None:
        temps = list(tmp_path.glob(".token.*.tmp"))
        if temps:
            observed.append(stat.S_IMODE(temps[0].stat().st_mode))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    atomic_write_text(path, "secret\n", mode=0o600)

    assert observed == [0o600]
    assert not list(tmp_path.glob(".token.*.tmp"))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_failure_keeps_previous_contents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing write leaves the old file intact and no temp litter."""
    path = tmp_path / "state"
    atomic_write_text(path, "old")
    real_fsync = os.fsync

    def failing_fsync(_fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", failing_fsync)
    with pytest.raises(OSError):
        atomic_write_text(path, "new")
    monkeypatch.setattr(os, "fsync", real_fsync)
    assert path.read_text(encoding="utf-8") == "old"
    assert not list(tmp_path.glob(".state.*.tmp"))


def test_unique_temp_names_for_concurrent_writers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two writes with interleaved fsync never share/truncate one temp inode."""
    path = tmp_path / "state.json"
    atomic_write_text(path, '{"a": 0}\n')
    observed: list[set[str]] = []
    real_fsync = os.fsync

    def spy_fsync(fd: int) -> None:
        temps = {p.name for p in tmp_path.glob(".state.json.*.tmp")}
        if temps:
            observed.append(temps)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    atomic_write_text(path, '{"a": 1}\n')
    atomic_write_text(path, '{"a": 2}\n')
    assert len(observed) >= 2
    assert observed[0] != observed[1]


def test_parent_dir_fsync_does_not_raise(tmp_path: Path) -> None:
    # exercised implicitly by every write; here as an explicit contract
    atomic_write_text(tmp_path / "x", "x")
    assert (tmp_path / "x").exists()
