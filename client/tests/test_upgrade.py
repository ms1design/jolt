# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Upgrade tests: staged swap with synthetic tarballs, no real network.

Everything runs against local fixtures: test tarballs are synthesized in
memory or written to tmp by the release packer (round-trip test), then served
by a loopback aiohttp server (never the internet); restarts go through a
recording fake executor (the control.py seam pattern), and the boot handshake
is driven directly with injected version/verifier seams.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from conftest import write_token_file

from jolt_agent import upgrade as upgrade_module
from jolt_agent.app import create_app
from jolt_agent.binaries import SYSTEMCTL_BIN
from jolt_agent.config import AgentConfig
from jolt_agent.control import EXEC_TIMEOUT, ExecResult
from jolt_agent.providers import ProviderRegistry
from jolt_agent.upgrade import (
    PHASE_FAILED,
    PHASE_OK,
    PHASE_PENDING,
    PHASE_ROLLBACK_COMPLETE,
    PHASE_ROLLING_BACK,
    ROLLBACK_MAX_ATTEMPTS,
    UpgradeError,
    UpgradeManager,
    _write_state_sync,
    atomic_flip,
    code_digest,
    extract_tarball,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ci.build_manifest import (  # noqa: E402
    build_manifest,
    pack_release_tarball,
    write_release_manifest,
)

UPGRADE = "/api/v1/upgrade"
STATUS = f"{UPGRADE}/status"


# --------------------------------------------------------------------------
# Seams (self-contained; control.py pattern)
# --------------------------------------------------------------------------


class FakeExecutor:
    """Recording executor; ``fail`` scripts failures by substring of the command."""

    def __init__(self, fail: Callable[[str], ExecResult | None] | None = None) -> None:
        self.runs: list[tuple[list[str], str | None, float]] = []
        self._fail = fail
        self.watched_at_restart: bool | None = None
        self.watch_path: Path | None = None
        self.restarts = 0

    async def run(
        self, command: Sequence[str], *, stdin: str | None = None, timeout: float = EXEC_TIMEOUT
    ) -> ExecResult:
        self.runs.append((list(command), stdin, timeout))
        if self._fail is not None:
            result = self._fail(" ".join(command))
            if result is not None:
                return result
        return ExecResult(0)

    def request_restart(self) -> None:
        if self.watch_path is not None:
            self.watched_at_restart = self.watch_path.exists()
        if self._fail is not None:
            result = self._fail("restart jolt-agent.service")
            if result is not None and result.returncode != 0:
                raise RuntimeError(result.stderr or "restart failed")
        self.restarts += 1

    def commands(self) -> list[list[str]]:
        return [command for command, _, _ in self.runs]

    def restarted(self) -> bool:
        return self.restarts > 0


def fail_on(needle: str, message: str = "fake failure") -> Callable[[str], ExecResult | None]:
    def _fail(joined: str) -> ExecResult | None:
        if needle in joined:
            return ExecResult(1, stderr=message)
        return None

    return _fail


# --------------------------------------------------------------------------
# Fixture builders
# --------------------------------------------------------------------------


def pack_release_bytes(
    version: str, *, manifest: dict[str, Any] | None = None
) -> tuple[bytes, str]:
    """A release tarball + tarball SHA-256 produced through the real packer.

    ``write_release_manifest`` writes the embedded code-digest manifest and
    ``pack_release_tarball`` packs the exact tree and returns its SHA-256 —
    the same two-step contract the release workflow runs. ``manifest``
    overrides the embedded manifest for mismatch tests.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "release"
        (tree / "wheelhouse").mkdir(parents=True)
        (tree / "wheelhouse" / "jolt_agent-0.0.0-py3-none-any.whl").write_bytes(b"whl")
        (tree / "NOTICE").write_text("fake release\n")
        if manifest is not None:
            (tree / "manifest.json").write_text(json.dumps(manifest))
        else:
            write_release_manifest(tree, version=version)
        tarball = Path(tmp) / "dist" / f"jolt-agent-{version}.tar.gz"
        tarball_sha256 = pack_release_tarball(tree, tarball)
        return tarball.read_bytes(), tarball_sha256


def build_evil_tarball_bytes(member_name: str, *, symlink_to: str | None = None) -> bytes:
    """A tarball with exactly one unsafe member (traversal/absolute/symlink)."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        info = tarfile.TarInfo(member_name)
        if symlink_to is not None:
            info.type = tarfile.SYMTYPE
            info.linkname = symlink_to
            tf.addfile(info)
        else:
            payload = b"evil"
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


@asynccontextmanager
async def release_server(
    body: bytes, *, delay: float = 0.0, hits: list[int] | None = None
) -> AsyncIterator[str]:
    """Loopback file server for release tarballs — never real network."""

    async def handler(_request: web.Request) -> web.Response:
        if hits is not None:
            hits.append(1)
        if delay:
            await asyncio.sleep(delay)
        return web.Response(body=body)

    app = web.Application()
    app.router.add_get("/releases/{name}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        port = runner.addresses[0][1]
        yield f"http://127.0.0.1:{port}/releases/test.tar.gz"
    finally:
        await runner.cleanup()


def seed_release(root: Path, version: str) -> Path:
    """A planted release directory with a readable manifest."""
    release = root / "releases" / version
    release.mkdir(parents=True, exist_ok=True)
    (release / "manifest.json").write_text(json.dumps({"version": version, "sha256": "0" * 64}))
    return release


def write_upgrade_state(state_dir: Path, state: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "upgrade-state.json").write_text(json.dumps(state))


def read_upgrade_state(state_dir: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        (state_dir / "upgrade-state.json").read_text(encoding="utf-8")
    )
    return data


def pending_state(root: Path, target: str, previous: str) -> dict[str, Any]:
    return {
        "phase": PHASE_PENDING,
        "target": {"version": target, "path": str(root / "releases" / target)},
        "previous": {"path": str(root / "releases" / previous), "version": previous},
        "started": "2026-12-12T00:00:00+00:00",
        "reason": None,
    }


async def wait_idle(manager: UpgradeManager, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while manager.busy:
        if time.monotonic() > deadline:  # pragma: no cover — regression guard
            raise AssertionError("upgrade never went idle")
        await asyncio.sleep(0.05)


# --------------------------------------------------------------------------
# Staged swap: success
# --------------------------------------------------------------------------


async def test_staged_swap_success(
    state_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("jolt_agent.upgrade._installed_jetson_stats_version", lambda: "7.2.2")
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    atomic_flip(root / "current", old)
    token_path = state_dir / "token"
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text("t1\n")
    token_before = token_path.read_text()

    body, sha = pack_release_bytes("1.0.0")
    executor = FakeExecutor()
    async with release_server(body) as url:
        manager = UpgradeManager(state_dir, releases_root=root, executor=executor)
        task = manager.start("1.0.0", url, sha)
        assert task is not None
        await task

    # Atomic flip landed: current resolves to the new release, no tmp litter.
    current = root / "current"
    assert current.is_symlink()
    assert current.resolve() == (root / "releases" / "1.0.0").resolve()
    assert not (root / "current.tmp").exists()

    # Handshake state written pre-restart with the rollback contract.
    state = read_upgrade_state(state_dir)
    assert state["phase"] == PHASE_PENDING
    assert state["target"] == {"version": "1.0.0", "path": str(root / "releases" / "1.0.0")}
    assert state["previous"]["path"] == str(old)
    assert state["previous"]["version"] == "0.9.0"

    # Restart via the systemd Restart=on-failure self-exit (no systemctl in
    # the service cgroup); agent deps strictly offline, then jetson-stats
    # pinned to the version already paired with jtop.service.
    assert executor.restarted()
    assert not any(call[0] == SYSTEMCTL_BIN for call in executor.commands())
    joined = [" ".join(call) for call in executor.commands()]
    venv_call = next(call for call in executor.commands() if call[1:3] == ["-m", "venv"])
    assert Path(venv_call[0]).is_absolute()
    pip_calls = [call for call in joined if "-m pip" in call]
    assert len(pip_calls) == 2
    assert "--no-index" in pip_calls[0]
    assert "--find-links" in pip_calls[0]
    assert "jetson-stats==7.2.2" in pip_calls[1]

    # Token file untouched and the staging tarball cleaned up.
    assert token_path.read_text() == token_before
    assert not (state_dir / "staging" / "1.0.0.tar.gz").exists()
    assert not manager.busy

    # The NEW process handshake: version match ⇒ ok.
    verifier = UpgradeManager(
        state_dir, releases_root=root, executor=FakeExecutor(), version_provider=lambda: "1.0.0"
    )
    assert await verifier.boot_handshake() == PHASE_OK
    assert read_upgrade_state(state_dir)["phase"] == PHASE_OK
    assert (await verifier.status())["result"] == "ok"


async def test_staged_swap_jetson_stats_fallback_when_current_missing(
    state_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("jolt_agent.upgrade._installed_jetson_stats_version", lambda: None)
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    atomic_flip(root / "current", old)
    body, sha = pack_release_bytes("1.0.0")
    executor = FakeExecutor()
    async with release_server(body) as url:
        manager = UpgradeManager(state_dir, releases_root=root, executor=executor)
        task = manager.start("1.0.0", url, sha)
        assert task is not None
        await task
    joined = [" ".join(call) for call in executor.commands()]
    assert any("jetson-stats>=7.2.0" in call for call in joined)


async def test_handshake_ok_marks_state(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    seed_release(root, "1.0.0")
    write_upgrade_state(state_dir, pending_state(root, "1.0.0", "0.9.0"))
    executor = FakeExecutor()
    manager = UpgradeManager(
        state_dir, releases_root=root, executor=executor, version_provider=lambda: "1.0.0"
    )
    await manager.boot_handshake()
    assert read_upgrade_state(state_dir)["phase"] == PHASE_OK
    assert not executor.restarted()


async def test_boot_handshake_normal_boot_returns_none(state_dir: Path, tmp_path: Path) -> None:
    """No state file (or a terminal phase) is a NORMAL boot: ``None`` — the
    app arms no identity notice (only a post-upgrade boot arms one)."""
    root = tmp_path / "opt"
    manager = UpgradeManager(state_dir, releases_root=root, executor=FakeExecutor())
    assert await manager.boot_handshake() is None
    write_upgrade_state(state_dir, {**pending_state(root, "1.0.0", "0.9.0"), "phase": PHASE_OK})
    again = UpgradeManager(
        state_dir, releases_root=root, executor=FakeExecutor(), version_provider=lambda: "1.0.0"
    )
    assert await again.boot_handshake() is None


async def test_boot_handshake_rollback_impossible_returns_failed(
    state_dir: Path, tmp_path: Path
) -> None:
    """Verification fails with no previous release recorded: the state flips
    to ``failed`` and the handshake reports it (nothing to roll back to)."""
    root = tmp_path / "opt"
    seed_release(root, "1.0.0")
    state = pending_state(root, "1.0.0", "0.9.0")
    state["previous"] = {}
    write_upgrade_state(state_dir, state)

    async def failing_verify(_state: dict[str, Any]) -> None:
        raise UpgradeError(500, "verify_health", "identity smoke failed")

    manager = UpgradeManager(
        state_dir,
        releases_root=root,
        executor=FakeExecutor(),
        boot_verifier=failing_verify,
        version_provider=lambda: "0.9.0",
    )
    assert await manager.boot_handshake() == PHASE_FAILED
    recorded = read_upgrade_state(state_dir)
    assert recorded["phase"] == PHASE_FAILED
    assert recorded["error"]["code"] == "rollback_impossible"


# --------------------------------------------------------------------------
# Staged swap: failures abort before cutover (old release keeps serving)
# --------------------------------------------------------------------------


async def test_sha_mismatch_aborts_before_cutover(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    atomic_flip(root / "current", old)
    body, _sha = pack_release_bytes("1.0.0")
    executor = FakeExecutor()
    async with release_server(body) as url:
        manager = UpgradeManager(state_dir, releases_root=root, executor=executor)
        task = manager.start("1.0.0", url, "0" * 64)
        assert task is not None
        await task

    assert not executor.restarted()
    assert (root / "current").resolve() == old.resolve()
    assert not (root / "releases" / "1.0.0").exists()
    assert not (state_dir / "staging" / "1.0.0.tar.gz").exists()
    state = read_upgrade_state(state_dir)
    assert state["phase"] == PHASE_FAILED
    assert state["error"]["code"] == "sha256_mismatch"
    status = await manager.status()
    assert status["result"] == "failed"
    assert "sha256_mismatch" in str(status["error"])


async def test_manifest_digest_mismatch_aborts(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    atomic_flip(root / "current", old)
    body, sha = pack_release_bytes("1.0.0", manifest={"version": "1.0.0", "sha256": "f" * 64})
    executor = FakeExecutor()
    async with release_server(body) as url:
        manager = UpgradeManager(state_dir, releases_root=root, executor=executor)
        task = manager.start("1.0.0", url, sha)
        assert task is not None
        await task
    assert not executor.restarted()
    assert read_upgrade_state(state_dir)["error"]["code"] == "manifest_sha_mismatch"
    assert not (root / "releases" / "1.0.0").exists()


@pytest.mark.parametrize(
    ("needle", "code"),
    [
        ("-m venv", "venv_create_failed"),
        ("-m pip", "venv_build_failed"),
        ("jetson-stats", "venv_build_failed"),
        ("import asyncio", "selfcheck_failed"),  # SELFCHECK_SOURCE marker
    ],
)
async def test_broken_release_aborts_and_cleans(
    state_dir: Path, tmp_path: Path, needle: str, code: str
) -> None:
    """Broken venv / failed selfcheck ⇒ pre-cutover abort (rollback proven:
    the old release keeps the symlink, the staged release is removed)."""
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    atomic_flip(root / "current", old)
    body, sha = pack_release_bytes("1.0.0")
    executor = FakeExecutor(fail_on(needle))
    async with release_server(body) as url:
        manager = UpgradeManager(state_dir, releases_root=root, executor=executor)
        task = manager.start("1.0.0", url, sha)
        assert task is not None
        await task
    assert not executor.restarted()
    assert (root / "current").resolve() == old.resolve()
    assert not (root / "releases" / "1.0.0").exists()
    assert read_upgrade_state(state_dir)["error"]["code"] == code


# --------------------------------------------------------------------------
# Post-start handshake: verify / self-rollback / timeout
# --------------------------------------------------------------------------


async def test_handshake_verification_failure_self_rollbacks(
    state_dir: Path, tmp_path: Path
) -> None:
    """The NEW release booted but verification fails ⇒ it flips back and
    restarts into the previous release (rollback survives the restart)."""
    root = tmp_path / "opt"
    seed_release(root, "0.9.0")
    seed_release(root, "1.0.0")
    atomic_flip(root / "current", root / "releases" / "1.0.0")
    write_upgrade_state(state_dir, pending_state(root, "1.0.0", "0.9.0"))

    async def failing_verify(_state: dict[str, Any]) -> None:
        raise UpgradeError(500, "verify_health", "identity smoke failed in the new release")

    executor = FakeExecutor()
    manager = UpgradeManager(
        state_dir,
        releases_root=root,
        executor=executor,
        boot_verifier=failing_verify,
        version_provider=lambda: "1.0.0",
    )
    # Bounce into the previous release: the restart is issued, the NEXT boot
    # completes the mark — this boot reports None (no notice armed yet).
    assert await manager.boot_handshake() is None
    # Symlink restored to previous; restart issued; state stays rolling_back
    # for the next boot to complete (self-healing across restarts).
    assert (root / "current").resolve() == (root / "releases" / "0.9.0").resolve()
    assert executor.restarted()
    state = read_upgrade_state(state_dir)
    assert state["phase"] == PHASE_ROLLING_BACK
    assert "identity smoke" in str(state["reason"])


async def test_handshake_version_mismatch_completes_on_old_release(
    state_dir: Path, tmp_path: Path
) -> None:
    """Powerloss before the flip took effect: the OLD release boots while the
    state says pending ⇒ verification mismatches, rollback needs no restart."""
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    seed_release(root, "1.0.0")
    atomic_flip(root / "current", root / "releases" / "0.9.0")
    write_upgrade_state(state_dir, pending_state(root, "1.0.0", "0.9.0"))
    executor = FakeExecutor()
    manager = UpgradeManager(
        state_dir, releases_root=root, executor=executor, version_provider=lambda: "0.9.0"
    )
    assert await manager.boot_handshake() == PHASE_ROLLBACK_COMPLETE
    # Already running the previous release: mark complete, no restart issued.
    assert read_upgrade_state(state_dir)["phase"] == PHASE_ROLLBACK_COMPLETE
    assert not executor.restarted()
    assert (root / "current").resolve() == old.resolve()


async def test_handshake_rollback_completes_on_old_release(state_dir: Path, tmp_path: Path) -> None:
    """After the rollback restart the OLD release boots: mark complete, no loop."""
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    seed_release(root, "1.0.0")
    atomic_flip(root / "current", old)
    write_upgrade_state(
        state_dir,
        {**pending_state(root, "1.0.0", "0.9.0"), "phase": PHASE_ROLLING_BACK, "reason": "x"},
    )
    executor = FakeExecutor()
    manager = UpgradeManager(
        state_dir, releases_root=root, executor=executor, version_provider=lambda: "0.9.0"
    )
    assert await manager.boot_handshake() == PHASE_ROLLBACK_COMPLETE
    assert read_upgrade_state(state_dir)["phase"] == PHASE_ROLLBACK_COMPLETE
    assert not executor.restarted()
    assert (root / "current").resolve() == old.resolve()


async def test_handshake_timeout_rolls_back(state_dir: Path, tmp_path: Path) -> None:
    """A hung verification burns the 30 s budget ⇒ rollback with reason."""
    root = tmp_path / "opt"
    seed_release(root, "0.9.0")
    seed_release(root, "1.0.0")
    atomic_flip(root / "current", root / "releases" / "1.0.0")
    write_upgrade_state(state_dir, pending_state(root, "1.0.0", "0.9.0"))

    async def hanging_verify(_state: dict[str, Any]) -> None:
        await asyncio.sleep(30)

    manager = UpgradeManager(
        state_dir,
        releases_root=root,
        executor=FakeExecutor(),
        boot_verifier=hanging_verify,
        verify_budget=0.05,
        version_provider=lambda: "1.0.0",
    )
    started = time.monotonic()
    # Verify timeout ⇒ rollback bounce (restart issued; state stays
    # rolling_back for the next boot) — reported as None, not a terminal.
    assert await manager.boot_handshake() is None
    assert time.monotonic() - started < 5.0
    state = read_upgrade_state(state_dir)
    assert state["phase"] == PHASE_ROLLING_BACK
    assert state["reason"] == "verify_timeout"
    assert (root / "current").resolve() == (root / "releases" / "0.9.0").resolve()


async def test_status_maps_state_file_phases(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    manager = UpgradeManager(state_dir, releases_root=root, executor=FakeExecutor())
    write_upgrade_state(state_dir, pending_state(root, "1.0.0", "0.9.0"))
    assert (await manager.status())["state"] == "upgrading"
    write_upgrade_state(state_dir, {**pending_state(root, "1.0.0", "0.9.0"), "phase": PHASE_OK})
    ok_status = await manager.status()
    assert ok_status["result"] == "ok"
    assert ok_status["version"] == "1.0.0"
    write_upgrade_state(
        state_dir, {**pending_state(root, "1.0.0", "0.9.0"), "phase": PHASE_ROLLBACK_COMPLETE}
    )
    assert (await manager.status())["result"] == "rolled_back"
    write_upgrade_state(
        state_dir,
        {
            "phase": PHASE_FAILED,
            "error": {"code": "sha256_mismatch", "message": "bad hash"},
        },
    )
    failed = await manager.status()
    assert failed["result"] == "failed"
    assert "sha256_mismatch" in str(failed["error"])


# --------------------------------------------------------------------------
# Tar sanitization
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("member_name", "symlink_to"),
    [
        ("../evil", None),
        ("a/../../evil", None),
        ("/etc/evil", None),
        ("link", "/etc"),
        ("link", "../../outside"),
    ],
)
def test_extract_rejects_unsafe_members(
    tmp_path: Path, member_name: str, symlink_to: str | None
) -> None:
    tarball = tmp_path / "evil.tar.gz"
    tarball.write_bytes(build_evil_tarball_bytes(member_name, symlink_to=symlink_to))
    dest = tmp_path / "release"
    with pytest.raises(UpgradeError) as exc_info:
        extract_tarball(tarball, dest)
    assert exc_info.value.code == "unsafe_tar_member"
    # Nothing escaped the destination directory.
    assert not (tmp_path / "evil").exists()
    assert not (tmp_path / "outside").exists()


# --------------------------------------------------------------------------
# Atomicity: the symlink never dangles (powerloss simulation)
# --------------------------------------------------------------------------


def test_atomic_flip_never_dangles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    new = seed_release(root, "1.0.0")
    link = root / "current"
    atomic_flip(link, old)

    fsyncs: list[int] = []
    monkeypatch.setattr(os, "fsync", lambda fd: fsyncs.append(fd))
    observations: list[bool] = []
    real_rename = os.rename

    def spy_rename(src: Path | str, dst: Path | str) -> None:
        # Mid-flight the old link must still exist AND resolve — the rename
        # is the only mutation, so there is no window where current dangles.
        observations.append(bool(Path(dst).exists()) and Path(dst).readlink() == old)
        real_rename(src, dst)

    monkeypatch.setattr(os, "rename", spy_rename)
    atomic_flip(link, new)

    assert observations == [True]
    assert fsyncs  # the directory was fsynced (pre-flip fsync)
    assert link.readlink() == new
    assert link.resolve() == new
    assert not (root / "current.tmp").exists()


# --------------------------------------------------------------------------
# Prune: keep the last 2 releases
# --------------------------------------------------------------------------


async def test_prune_keeps_current_and_previous(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    seed_release(root, "0.8.0")
    atomic_flip(root / "current", seed_release(root, "0.9.0"))
    body, sha = pack_release_bytes("1.0.0")
    async with release_server(body) as url:
        manager = UpgradeManager(state_dir, releases_root=root, executor=FakeExecutor())
        task = manager.start("1.0.0", url, sha)
        assert task is not None
        await task
    remaining = sorted(entry.name for entry in (root / "releases").iterdir())
    assert remaining == ["0.9.0", "1.0.0"]


# --------------------------------------------------------------------------
# HTTP contract: 202 / 409 / 400 / gate 503 / progress / idempotency
# --------------------------------------------------------------------------


def build_app(
    config: AgentConfig, registry: ProviderRegistry, root: Path, state_dir: Path
) -> tuple[Any, UpgradeManager]:
    manager = UpgradeManager(state_dir, releases_root=root, executor=FakeExecutor())
    return create_app(config, registry=registry, upgrade=manager), manager


async def test_upgrade_accepted_and_gate_503(
    config: AgentConfig, token: str, registry: ProviderRegistry, tmp_path: Path
) -> None:
    """202 ack, 503 ``upgrading`` gate with progress, status stays pollable."""
    root = tmp_path / "opt"
    atomic_flip(root / "current", seed_release(root, "0.9.0"))
    write_token_file(config.state_dir, token)
    body, sha = pack_release_bytes("1.0.0")
    app, manager = build_app(config, registry, root, config.state_dir)
    headers = {"Authorization": f"Bearer {token}"}
    async with release_server(body, delay=0.5) as url, TestClient(TestServer(app)) as client:
        resp = await client.session.post(
            client.make_url(UPGRADE),
            json={"version": "1.0.0", "url": url, "sha256": sha},
            headers=headers,
        )
        assert resp.status == 202
        ack = await resp.json()
        assert ack["accepted"] is True
        await asyncio.sleep(0.1)
        assert manager.busy
        ping = await client.session.get(client.make_url("/api/v1/ping"), headers=headers)
        assert ping.status == 503
        gate = await ping.json()
        assert gate["code"] == "upgrading"
        assert gate["progress"]["state"] == "downloading"
        status = await client.session.get(client.make_url(STATUS), headers=headers)
        assert status.status == 200
        assert (await status.json())["state"] == "downloading"
        await wait_idle(manager)
        ping2 = await client.session.get(client.make_url("/api/v1/ping"), headers=headers)
        assert ping2.status == 200


async def test_concurrent_upgrade_conflicts_409(
    config: AgentConfig, token: str, registry: ProviderRegistry, tmp_path: Path
) -> None:
    root = tmp_path / "opt"
    atomic_flip(root / "current", seed_release(root, "0.9.0"))
    write_token_file(config.state_dir, token)
    body, sha = pack_release_bytes("1.0.0")
    app, manager = build_app(config, registry, root, config.state_dir)
    headers = {"Authorization": f"Bearer {token}"}
    async with release_server(body, delay=0.5) as url, TestClient(TestServer(app)) as client:
        payload = {"version": "1.0.0", "url": url, "sha256": sha}
        first = await client.session.post(client.make_url(UPGRADE), json=payload, headers=headers)
        assert first.status == 202
        second = await client.session.post(client.make_url(UPGRADE), json=payload, headers=headers)
        assert second.status == 409
        conflict = await second.json()
        assert conflict["code"] == "state_conflict"
        await wait_idle(manager)


async def test_bad_upgrade_requests_400(
    config: AgentConfig, token: str, registry: ProviderRegistry, tmp_path: Path
) -> None:
    root = tmp_path / "opt"
    write_token_file(config.state_dir, token)
    app, manager = build_app(config, registry, root, config.state_dir)
    headers = {"Authorization": f"Bearer {token}"}
    bad_payloads: list[dict[str, Any]] = [
        {},
        {"version": "../evil", "url": "http://x/y", "sha256": "0" * 64},
        {"version": "1.0.0", "url": "ftp://x/y", "sha256": "0" * 64},
        {"version": "1.0.0", "url": "http://x/y", "sha256": "nothex"},
    ]
    async with TestClient(TestServer(app)) as client:
        for payload in bad_payloads:
            resp = await client.session.post(
                client.make_url(UPGRADE), json=payload, headers=headers
            )
            assert resp.status == 400, payload
            assert resp.content_type == "application/problem+json"
    assert not manager.busy


async def test_idempotent_replay_served_from_cache(
    config: AgentConfig, token: str, registry: ProviderRegistry, tmp_path: Path
) -> None:
    """X-Request-Id dedupe: the replay returns the original ack, no re-download."""
    root = tmp_path / "opt"
    atomic_flip(root / "current", seed_release(root, "0.9.0"))
    write_token_file(config.state_dir, token)
    body, sha = pack_release_bytes("1.0.0")
    app, manager = build_app(config, registry, root, config.state_dir)
    hits: list[int] = []
    headers = {"Authorization": f"Bearer {token}", "X-Request-Id": "req-1"}
    async with release_server(body, hits=hits) as url, TestClient(TestServer(app)) as client:
        payload = {"version": "1.0.0", "url": url, "sha256": sha}
        first = await client.session.post(client.make_url(UPGRADE), json=payload, headers=headers)
        assert first.status == 202
        ack = await first.json()
        await wait_idle(manager)
        replay = await client.session.post(client.make_url(UPGRADE), json=payload, headers=headers)
        assert replay.status == 202
        assert await replay.json() == ack
        assert len(hits) == 1  # the server was hit exactly once


# --------------------------------------------------------------------------
# T14: integrity contract, staging lifecycle, same-version, rollback bounds
# --------------------------------------------------------------------------


class PartialDownloader:
    """Downloader that leaves a partial tarball then fails (H9 regression)."""

    async def download(self, _url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"partial-release")
        raise UpgradeError(502, "download_failed", "simulated download failure", retryable=True)


async def test_download_failure_cleans_tarball(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    atomic_flip(root / "current", old)
    manager = UpgradeManager(
        state_dir,
        releases_root=root,
        executor=FakeExecutor(),
        downloader=PartialDownloader(),
    )
    task = manager.start("1.0.0", "http://example.test/release.tar.gz", "0" * 64)
    assert task is not None
    await task
    assert not (state_dir / "staging" / "1.0.0.tar.gz").exists()
    assert (root / "current").resolve() == old.resolve()
    assert read_upgrade_state(state_dir)["error"]["code"] == "download_failed"


class _PermissionDeniedDownloader:
    """Downloader whose open/write fails like a root-owned staging dir."""

    async def download(self, _url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        raise PermissionError(13, "Permission denied", str(dest))


async def test_download_failure_surfaces_underlying_cause(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    atomic_flip(root / "current", old)
    manager = UpgradeManager(
        state_dir,
        releases_root=root,
        executor=FakeExecutor(),
        downloader=_PermissionDeniedDownloader(),
    )
    task = manager.start("1.0.0", "http://example.test/release.tar.gz", "0" * 64)
    assert task is not None
    await task
    error = read_upgrade_state(state_dir)["error"]
    assert error["code"] == "download_failed"
    assert "Permission denied" in error["message"]
    assert str(state_dir / "staging" / "1.0.0.tar.gz") in error["message"]


async def test_tarball_removed_before_restart(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    atomic_flip(root / "current", old)
    body, sha = pack_release_bytes("1.0.0")
    executor = FakeExecutor()
    watched = state_dir / "staging" / "1.0.0.tar.gz"
    executor.watch_path = watched
    async with release_server(body) as url:
        manager = UpgradeManager(state_dir, releases_root=root, executor=executor)
        task = manager.start("1.0.0", url, sha)
        assert task is not None
        await task
    assert executor.restarted()
    assert executor.watched_at_restart is False
    assert not watched.exists()


async def test_boot_handshake_sweeps_stale_staging_tarballs(
    state_dir: Path, tmp_path: Path
) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    atomic_flip(root / "current", old)
    staging = state_dir / "staging"
    staging.mkdir(parents=True)
    stale = staging / "0.1.0.tar.gz"
    stale.write_bytes(b"stale")
    keep = staging / "notes.txt"
    keep.write_text("keep\n")
    manager = UpgradeManager(state_dir, releases_root=root, executor=FakeExecutor())
    assert await manager.boot_handshake() is None
    assert not stale.exists()
    assert keep.exists()


async def test_same_version_reinstall_failure_preserves_live_current(
    state_dir: Path, tmp_path: Path
) -> None:
    root = tmp_path / "opt"
    live = seed_release(root, "1.0.0")
    marker = live / "LIVE_MARKER"
    marker.write_text("still here\n")
    atomic_flip(root / "current", live)
    body, sha = pack_release_bytes("1.0.0")
    executor = FakeExecutor(fail_on("-m pip"))
    async with release_server(body) as url:
        manager = UpgradeManager(state_dir, releases_root=root, executor=executor)
        task = manager.start("1.0.0", url, sha)
        assert task is not None
        await task
    assert not executor.restarted()
    assert (root / "current").resolve() == live.resolve()
    assert marker.read_text() == "still here\n"
    assert not list((root / "releases").glob(".1.0.0.staging-*"))
    assert read_upgrade_state(state_dir)["error"]["code"] == "venv_build_failed"


async def test_same_version_reinstall_success_uses_canonical_layout(
    state_dir: Path, tmp_path: Path
) -> None:
    root = tmp_path / "opt"
    live = seed_release(root, "1.0.0")
    marker = live / "LIVE_MARKER"
    marker.write_text("previous release\n")
    atomic_flip(root / "current", live)
    body, sha = pack_release_bytes("1.0.0")
    executor = FakeExecutor()
    async with release_server(body) as url:
        manager = UpgradeManager(state_dir, releases_root=root, executor=executor)
        task = manager.start("1.0.0", url, sha)
        assert task is not None
        await task
    assert executor.restarted()
    # Live current stays canonical releases/<version>, now carrying the new tree.
    canonical = (root / "releases" / "1.0.0").resolve()
    assert (root / "current").resolve() == canonical
    assert canonical == live.resolve()
    assert not marker.exists()
    assert (canonical / "wheelhouse" / "jolt_agent-0.0.0-py3-none-any.whl").is_file()
    assert not list((root / "releases").glob(".1.0.0.staging-*"))
    # Old tree is preserved as the previous release for rollback.
    state = read_upgrade_state(state_dir)
    assert state["phase"] == PHASE_PENDING
    assert state["target"] == {"version": "1.0.0", "path": str(canonical)}
    previous_path = Path(str(state["previous"]["path"]))
    assert previous_path != canonical
    assert (previous_path / "LIVE_MARKER").read_text() == "previous release\n"
    assert state["previous"]["version"] == "1.0.0"


def test_same_version_swap_relocates_venv_shebangs(tmp_path: Path) -> None:
    releases = tmp_path / "opt" / "releases"
    canonical = releases / "1.0.0"
    backup = releases / "1.0.0.prev-abc123"
    staged = releases / ".1.0.0.staging-def456"
    canonical.mkdir(parents=True)
    (canonical / "OLD").write_text("old\n")
    (staged / "venv" / "bin").mkdir(parents=True)
    script = staged / "venv" / "bin" / "jolt-agent"
    script.write_text(f"#!{staged}/venv/bin/python\nprint('ok')\n")
    cfg = staged / "venv" / "pyvenv.cfg"
    cfg.write_text(f"command = /usr/bin/python3 -m venv {staged}/venv\n")
    upgrade_module._swap_canonical_release_sync(canonical, staged, backup)
    assert (
        (canonical / "venv" / "bin" / "jolt-agent")
        .read_text()
        .startswith(f"#!{canonical}/venv/bin/python")
    )
    assert (
        f"command = /usr/bin/python3 -m venv {canonical}/venv"
        in (canonical / "venv" / "pyvenv.cfg").read_text()
    )
    assert (backup / "OLD").read_text() == "old\n"


async def test_same_version_restart_failure_restores_canonical_release(
    state_dir: Path, tmp_path: Path
) -> None:
    root = tmp_path / "opt"
    live = seed_release(root, "1.0.0")
    marker = live / "LIVE_MARKER"
    marker.write_text("previous release\n")
    atomic_flip(root / "current", live)
    body, sha = pack_release_bytes("1.0.0")
    executor = FakeExecutor(fail_on("restart jolt-agent.service"))
    async with release_server(body) as url:
        manager = UpgradeManager(state_dir, releases_root=root, executor=executor)
        task = manager.start("1.0.0", url, sha)
        assert task is not None
        await task
    assert (root / "current").resolve() == live.resolve()
    assert marker.read_text() == "previous release\n"
    assert not list((root / "releases").glob(".1.0.0.staging-*"))
    assert not list((root / "releases").glob("1.0.0.prev-*"))
    assert read_upgrade_state(state_dir)["error"]["code"] == "restart_failed"


async def test_rollback_unknown_previous_version_completes_without_loop(
    state_dir: Path, tmp_path: Path
) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    (old / "manifest.json").unlink()  # unreadable/missing previous manifest
    new = seed_release(root, "1.0.0")
    atomic_flip(root / "current", new)
    state = pending_state(root, "1.0.0", "0.9.0")
    state["previous"]["version"] = None
    write_upgrade_state(state_dir, state)

    async def failing_verify(_state: dict[str, Any]) -> None:
        raise UpgradeError(500, "verify_health", "failed in new release")

    executor = FakeExecutor()
    manager = UpgradeManager(
        state_dir,
        releases_root=root,
        executor=executor,
        boot_verifier=failing_verify,
        version_provider=lambda: "1.0.0",
    )
    # First boot flips current back and asks for a restart (bounded).
    assert await manager.boot_handshake() is None
    assert (root / "current").resolve() == old.resolve()
    assert executor.restarted()
    recorded = read_upgrade_state(state_dir)
    assert recorded["phase"] == PHASE_ROLLING_BACK
    assert recorded["rollback_attempts"] == 1

    # Next boot: current already resolves to previous; version unknown must
    # mark complete instead of bouncing forever.
    second_executor = FakeExecutor()
    second = UpgradeManager(
        state_dir,
        releases_root=root,
        executor=second_executor,
        version_provider=lambda: "0.9.0",
    )
    assert await second.boot_handshake() == PHASE_ROLLBACK_COMPLETE
    assert not second_executor.restarted()
    assert read_upgrade_state(state_dir)["phase"] == PHASE_ROLLBACK_COMPLETE


async def test_rollback_missing_previous_dir_fails_closed(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    new = seed_release(root, "1.0.0")
    atomic_flip(root / "current", new)
    state = pending_state(root, "1.0.0", "0.9.0")
    state["previous"] = {"path": str(root / "releases" / "0.9.0"), "version": None}
    write_upgrade_state(state_dir, state)

    async def failing_verify(_state: dict[str, Any]) -> None:
        raise UpgradeError(500, "verify_health", "failed in new release")

    executor = FakeExecutor()
    manager = UpgradeManager(
        state_dir,
        releases_root=root,
        executor=executor,
        boot_verifier=failing_verify,
        version_provider=lambda: "1.0.0",
    )
    assert await manager.boot_handshake() == PHASE_FAILED
    assert not executor.restarted()
    assert (root / "current").resolve() == new.resolve()
    recorded = read_upgrade_state(state_dir)
    assert recorded["error"]["code"] == "rollback_impossible"


def test_atomic_flip_rejects_missing_target(tmp_path: Path) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    link = root / "current"
    atomic_flip(link, old)
    missing = root / "releases" / "missing"
    with pytest.raises(UpgradeError, match="missing directory"):
        atomic_flip(link, missing)
    assert link.resolve() == old.resolve()


async def test_rollback_retries_are_bounded(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    seed_release(root, "1.0.0")
    atomic_flip(root / "current", old)
    write_upgrade_state(
        state_dir,
        {**pending_state(root, "1.0.0", "0.9.0"), "phase": PHASE_ROLLING_BACK, "reason": "x"},
    )
    executor = FakeExecutor()
    manager = UpgradeManager(
        state_dir,
        releases_root=root,
        executor=executor,
        # Never matches the previous version — forces the restart path.
        version_provider=lambda: "9.9.9",
    )
    for _ in range(ROLLBACK_MAX_ATTEMPTS):
        assert await manager.boot_handshake() is None
    assert await manager.boot_handshake() == PHASE_FAILED
    assert executor.restarts == ROLLBACK_MAX_ATTEMPTS
    assert read_upgrade_state(state_dir)["error"]["code"] == "rollback_retry_limit"


def test_exit_for_restart_exits_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    exited: list[int] = []
    monkeypatch.setattr(upgrade_module.os, "_exit", exited.append)
    upgrade_module._exit_for_restart()
    assert exited == [1]


def test_code_digest_covers_nested_manifest(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "wheelhouse").mkdir(parents=True)
    (tree / "wheelhouse" / "a.whl").write_bytes(b"wheel")
    (tree / "nested").mkdir()
    nested = tree / "nested" / "manifest.json"
    nested.write_text('{"version": "1"}')
    (tree / "manifest.json").write_text('{"version": "1.0.0"}')
    before = code_digest(tree)
    nested.write_text('{"version": "2"}')
    assert code_digest(tree) != before


def test_write_state_sync_handles_partial_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state" / "upgrade-state.json"
    real_write = os.write

    def partial_write(fd: int, data: bytes | bytearray | memoryview) -> int:
        return real_write(fd, bytes(data[:2]))

    monkeypatch.setattr(os, "write", partial_write)
    payload = {"phase": PHASE_OK, "value": "x" * 64}
    _write_state_sync(path, payload)
    assert json.loads(path.read_text(encoding="utf-8")) == payload


def _make_release_tree(tmp_path: Path, version: str) -> Path:
    tree = tmp_path / "release-tree"
    (tree / "wheelhouse").mkdir(parents=True)
    (tree / "wheelhouse" / "jolt_agent-0.0.0-py3-none-any.whl").write_bytes(b"whl")
    (tree / "unit").mkdir()
    (tree / "unit" / "jolt-agent.service.in").write_text("[Unit]\n")
    (tree / "data" / "polkit").mkdir(parents=True)
    (tree / "data" / "polkit" / "50-jolt-agent.rules").write_text("polkit\n")
    write_release_manifest(tree, version=version)
    return tree


async def test_packer_to_agent_round_trip(state_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "opt"
    old = seed_release(root, "0.9.0")
    atomic_flip(root / "current", old)

    tree = _make_release_tree(tmp_path, "1.0.0")
    embedded = json.loads((tree / "manifest.json").read_text(encoding="utf-8"))
    assert embedded == {"version": "1.0.0", "sha256": code_digest(tree)}

    tarball = tmp_path / "dist" / "jolt-agent-1.0.0.tar.gz"
    tarball_sha256 = pack_release_tarball(tree, tarball)
    body = tarball.read_bytes()
    assert tarball_sha256 == hashlib.sha256(body).hexdigest()

    async with release_server(body) as url:
        channel = build_manifest(version="1.0.0", url=url, tarball_sha256=tarball_sha256)
        assert channel["sha256"] == tarball_sha256
        manager = UpgradeManager(state_dir, releases_root=root, executor=FakeExecutor())
        task = manager.start(str(channel["version"]), str(channel["url"]), str(channel["sha256"]))
        assert task is not None
        await task

    new = root / "releases" / "1.0.0"
    assert new.is_dir()
    assert (new / "unit" / "jolt-agent.service.in").is_file()
    assert (new / "data" / "polkit" / "50-jolt-agent.rules").is_file()
    assert (root / "current").resolve() == new.resolve()
    state = read_upgrade_state(state_dir)
    assert state["phase"] == PHASE_PENDING
    assert state["target"] == {"version": "1.0.0", "path": str(new)}
    assert state["previous"]["path"] == str(old)
    assert state["previous"]["version"] == "0.9.0"
