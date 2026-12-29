# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""CLI: argparse surface, serve wiring (no real bind), token grace window."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from conftest import write_token_file

from jolt_agent import cli
from jolt_agent.app import create_app
from jolt_agent.auth import generate_token
from jolt_agent.cli import (
    GRACE_SECONDS,
    load_tokens,
    tokens_match_any,
)
from jolt_agent.config import AgentConfig
from jolt_agent.providers import ProviderRegistry, StubProvider
from jolt_agent.services.probe import ServicesProber


class FakeAdvertiser:
    """Records lifecycle calls without touching the network."""

    def __init__(self) -> None:
        self.start = AsyncMock()
        self.stop = AsyncMock()


@pytest.fixture
def fake_advertiser(monkeypatch: pytest.MonkeyPatch) -> FakeAdvertiser:
    advertiser = FakeAdvertiser()
    built: list[AgentConfig] = []

    async def build(config: AgentConfig) -> FakeAdvertiser:
        built.append(config)
        await advertiser.start()
        return advertiser

    monkeypatch.setattr(cli, "_start_advertiser", build)
    return advertiser


# ---------------------------------------------------------------- parser


def test_parser_serve_flags(tmp_path: Path) -> None:
    args = cli.build_parser().parse_args(
        ["serve", "--port", "9000", "--interval", "2.5", "--dev", "--state-dir", str(tmp_path)]
    )
    assert args.command == "serve"
    assert args.port == 9000
    assert args.interval == 2.5
    assert args.dev is True
    assert args.state_dir == tmp_path
    assert args.include_processes is False


def test_parser_include_processes_opt_in(tmp_path: Path) -> None:
    args = cli.build_parser().parse_args(
        ["serve", "--state-dir", str(tmp_path), "--include-processes"]
    )
    assert args.include_processes is True


def test_parser_defaults() -> None:
    args = cli.build_parser().parse_args(["serve"])
    assert args.port == 8720
    assert args.interval == 2.0
    assert args.dev is False
    assert args.state_dir is None
    # A bare invocation (systemd ExecStart) carries serve defaults.
    bare = cli.build_parser().parse_args([])
    assert bare.command is None
    assert bare.port == 8720
    assert bare.dev is False


def test_parser_token_requires_exactly_one_mode() -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["token"])
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["token", "--show", "--rotate"])
    args = cli.build_parser().parse_args(["token", "--rotate"])
    assert args.rotate is True


# ---------------------------------------------------------------- serve wiring


def test_bare_invocation_serves(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_advertiser: FakeAdvertiser,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``jolt-agent`` with no arguments must run serve, not exit."""
    ran: list[tuple[AgentConfig, bool, ServicesProber | None]] = []

    async def fake_run(
        config: AgentConfig,
        *,
        dev: bool = False,
        services: ServicesProber | None = None,
        on_serving: object = None,
    ) -> None:
        if callable(on_serving):
            await on_serving()
        ran.append((config, dev, services))

    monkeypatch.setattr(cli, "run_agent", fake_run)
    monkeypatch.setattr(cli, "default_state_dir", lambda: tmp_path)

    assert cli.main([]) == 0
    assert len(ran) == 1
    config, dev, _services = ran[0]
    assert config.port == 8720
    assert dev is False
    assert (tmp_path / "token").is_file()  # ensure_token_file ran
    assert fake_advertiser.start.await_count == 1
    assert fake_advertiser.stop.await_count == 1
    # Nothing but logs on stdout for a non-dev serve.
    assert capsys.readouterr().out == ""


def test_serve_passes_flags_to_run_agent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_advertiser: FakeAdvertiser,
) -> None:
    ran: list[tuple[AgentConfig, bool, ServicesProber | None]] = []

    async def fake_run(
        config: AgentConfig,
        *,
        dev: bool = False,
        services: ServicesProber | None = None,
        on_serving: object = None,
    ) -> None:
        if callable(on_serving):
            await on_serving()
        ran.append((config, dev, services))

    monkeypatch.setattr(cli, "run_agent", fake_run)
    code = cli.main(
        [
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "9100",
            "--interval",
            "3",
            "--dev",
            "--state-dir",
            str(tmp_path),
        ]
    )
    assert code == 0
    config, dev, _services = ran[0]
    assert config.port == 9100
    assert config.interval == 3.0
    assert config.host == "127.0.0.1"  # the --host override landed (default 0.0.0.0)
    assert dev is True
    assert fake_advertiser.start.await_count == 1
    assert fake_advertiser.stop.await_count == 1


def test_serve_bind_failure_exits_1(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_advertiser: FakeAdvertiser,
) -> None:
    failures: list[tuple[AgentConfig, bool, ServicesProber | None]] = []

    async def bind_fail(
        config: AgentConfig,
        *,
        dev: bool = False,
        services: ServicesProber | None = None,
        on_serving: object = None,
    ) -> None:
        del on_serving
        failures.append((config, dev, services))
        raise OSError("address already in use")

    monkeypatch.setattr(cli, "run_agent", bind_fail)
    code = cli.main(["serve", "--state-dir", str(tmp_path)])
    assert code == 1
    # Bind failed before the serving hook: mDNS never started, nothing to stop.
    assert fake_advertiser.start.await_count == 0
    assert fake_advertiser.stop.await_count == 0


def test_main_module_exports_main() -> None:
    from jolt_agent.__main__ import main as entry_main

    assert entry_main is cli.main


# ---------------------------------------------------------------- prober wiring


def test_serve_constructs_autostart_prober(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_advertiser: FakeAdvertiser,
) -> None:
    """production wiring: serve always constructs the auto_start prober."""
    seen: list[tuple[AgentConfig, bool, ServicesProber | None]] = []

    async def fake_run(
        config: AgentConfig,
        *,
        dev: bool = False,
        services: ServicesProber | None = None,
        on_serving: object = None,
    ) -> None:
        if callable(on_serving):
            await on_serving()
        seen.append((config, dev, services))

    monkeypatch.setattr(cli, "run_agent", fake_run)
    assert cli.main(["serve", "--state-dir", str(tmp_path)]) == 0
    config, dev, prober = seen[0]
    assert config.port == 8720
    assert dev is False
    assert isinstance(prober, ServicesProber)
    assert prober.auto_start is True
    # The advertiser still got its clean shutdown through the new finally.
    assert fake_advertiser.stop.await_count == 1


async def test_prober_lifecycle_stops_on_shutdown(tmp_path: Path) -> None:
    """The auto_start prober is started by app startup and stopped by cleanup."""
    state_dir = tmp_path / "state"
    token = generate_token()
    write_token_file(state_dir, token)
    config = AgentConfig(state_dir=state_dir)
    registry = ProviderRegistry([StubProvider("stub")])
    prober = ServicesProber(auto_start=True)
    app = create_app(config, registry=registry, services=prober)
    headers = {"Authorization": f"Bearer {token}"}
    async with TestClient(TestServer(app)) as client:
        assert prober.running is True
        resp = await client.session.get(client.make_url("/api/v1/ping"), headers=headers)
        assert resp.status == 200
    assert prober.running is False


# ---------------------------------------------------------------- token commands


def test_token_show_prints_existing_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "token").write_text("old-token\n", encoding="ascii")
    code = cli.main(["token", "--show", "--state-dir", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.strip() == "old-token"
    assert (tmp_path / "token").read_text(encoding="ascii").strip() == "old-token"


def test_token_show_generates_missing_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["token", "--show", "--state-dir", str(tmp_path)])
    token = capsys.readouterr().out.strip()
    assert code == 0
    assert token
    path = tmp_path / "token"
    assert path.read_text(encoding="ascii").strip() == token
    assert path.stat().st_mode & 0o777 == 0o600


def test_token_rotate_writes_prev_and_stamp(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "token").write_text("old-token\n", encoding="ascii")
    code = cli.main(["token", "--rotate", "--state-dir", str(tmp_path)])
    new = capsys.readouterr().out.strip()
    assert code == 0
    assert new and new != "old-token"
    assert (tmp_path / "token").read_text(encoding="ascii").strip() == new
    assert (tmp_path / "token.prev").read_text(encoding="ascii").strip() == "old-token"
    stamp = float((tmp_path / "token.rotating").read_text(encoding="ascii").strip())
    assert abs(stamp - time.time()) < 5
    for name in ("token", "token.prev", "token.rotating"):
        assert (tmp_path / name).stat().st_mode & 0o777 == 0o600


def test_token_rotate_without_previous_has_no_grace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["token", "--rotate", "--state-dir", str(tmp_path)])
    new = capsys.readouterr().out.strip()
    assert code == 0
    assert (tmp_path / "token").read_text(encoding="ascii").strip() == new
    assert not (tmp_path / "token.prev").exists()
    assert load_tokens(tmp_path) == [new]


@pytest.mark.parametrize("corrupt", [b"", b"\xff\xfe\x00not-ascii", b"good\x01control"])
def test_token_rotate_heals_corrupt_primary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], corrupt: bytes
) -> None:
    path = tmp_path / "token"
    path.write_bytes(corrupt)
    code = cli.main(["token", "--rotate", "--state-dir", str(tmp_path)])
    new = capsys.readouterr().out.strip()
    assert code == 0
    assert new
    assert path.read_text(encoding="ascii").strip() == new
    assert path.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "token.prev").exists()
    assert load_tokens(tmp_path) == [new]


@pytest.mark.parametrize("corrupt", [b"", b"\xff\xfe\x00not-ascii", b"good\x01control"])
def test_token_rotate_corrupt_primary_prunes_stale_prev(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], corrupt: bytes
) -> None:
    (tmp_path / "token").write_bytes(corrupt)
    (tmp_path / "token.prev").write_text("stale-token\n", encoding="ascii")
    (tmp_path / "token.rotating").write_text(f"{time.time() - 10_000:.3f}\n", encoding="ascii")
    code = cli.main(["token", "--rotate", "--state-dir", str(tmp_path)])
    new = capsys.readouterr().out.strip()
    assert code == 0
    assert new
    assert not (tmp_path / "token.prev").exists()
    assert load_tokens(tmp_path) == [new]


def test_token_rotate_corrupt_primary_prune_failure_does_not_regrace_stale_prev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "token").write_bytes(b"\xff\xfe\x00not-ascii")
    (tmp_path / "token.prev").write_text("stale-token\n", encoding="ascii")
    stale_stamp = f"{time.time() - 10_000:.3f}\n"
    (tmp_path / "token.rotating").write_text(stale_stamp, encoding="ascii")

    def deny_unlink(self: Path, missing_ok: bool = False) -> None:
        _ = (self, missing_ok)
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "unlink", deny_unlink)
    old, new = cli.rotate_token(tmp_path)
    assert old == ""
    assert (tmp_path / "token").read_text(encoding="ascii").strip() == new
    assert (tmp_path / "token.prev").read_text(encoding="ascii").strip() == "stale-token"
    assert (tmp_path / "token.rotating").read_text(encoding="ascii") == stale_stamp
    assert load_tokens(tmp_path) == [new]


# ---------------------------------------------------------------- grace window


def test_grace_window_honored_then_pruned(tmp_path: Path) -> None:
    old, new = cli.rotate_token(tmp_path)
    assert old == ""
    stamp = float((tmp_path / "token.rotating").read_text(encoding="ascii").strip())

    # Second rotation: old token moves to token.prev with a fresh stamp.
    old2, new2 = cli.rotate_token(tmp_path)
    assert old2 == new
    stamp = float((tmp_path / "token.rotating").read_text(encoding="ascii").strip())

    # Inside the window: both tokens accepted, old second.
    inside = load_tokens(tmp_path, now=stamp + GRACE_SECONDS - 1)
    assert inside == [new2, new]
    assert tokens_match_any("old-token", []) is False
    assert tokens_match_any(new2, inside)
    assert tokens_match_any(new, inside)

    # Past the window: prev is self-cleaned, only the new token remains.
    expired = load_tokens(tmp_path, now=stamp + GRACE_SECONDS + 1)
    assert expired == [new2]
    assert not (tmp_path / "token.prev").exists()


def test_grace_window_missing_stamp_expires_immediately(tmp_path: Path) -> None:
    (tmp_path / "token").write_text("current\n", encoding="ascii")
    (tmp_path / "token.prev").write_text("stale\n", encoding="ascii")
    tokens = load_tokens(tmp_path)
    assert tokens == ["current"]
    assert not (tmp_path / "token.prev").exists()


def test_load_tokens_env_override_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jolt_agent.auth import ENV_TOKEN

    (tmp_path / "token").write_text("file-token\n", encoding="ascii")
    monkeypatch.setenv(ENV_TOKEN, "env-token")
    assert load_tokens(tmp_path) == ["env-token"]


# ------------------------------------------------- services tunables


def test_parser_serve_services_flags() -> None:
    args = cli.build_parser().parse_args(
        [
            "serve",
            "--services-interval",
            "45",
            "--services-probe",
            "ollama2:11435",
            "--services-probe",
            "llamacpp:8080:/health",
        ]
    )
    assert args.services_interval == 45.0
    assert args.services_probe == ["ollama2:11435", "llamacpp:8080:/health"]


def test_parse_probe_specs_shapes() -> None:
    entries = cli._parse_probe_specs(["a:1", "b:2:/x", "c:3:"])
    assert entries == [
        {"name": "a", "port": 1},
        {"name": "b", "port": 2, "path": "/x"},
        {"name": "c", "port": 3},
    ]


@pytest.mark.parametrize(
    "bad",
    ["", "nopath:", "name:notaport", "name:70000", ":80", "name:80:v1/models"],
)
def test_parse_probe_specs_rejects_malformed(bad: str) -> None:
    with pytest.raises(ValueError, match="NAME:PORT"):
        cli._parse_probe_specs([bad])


def test_serve_applies_services_options(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_advertiser: FakeAdvertiser,
) -> None:
    """The CLI tunables ride ``apply_options`` — one implementation."""
    seen: list[tuple[AgentConfig, bool, ServicesProber | None]] = []

    async def fake_run(
        config: AgentConfig,
        *,
        dev: bool = False,
        services: ServicesProber | None = None,
        on_serving: object = None,
    ) -> None:
        if callable(on_serving):
            await on_serving()
        seen.append((config, dev, services))

    monkeypatch.setattr(cli, "run_agent", fake_run)
    code = cli.main(
        [
            "serve",
            "--state-dir",
            str(tmp_path),
            "--services-interval",
            "45",
            "--services-probe",
            "ollama2:11435:/v1/models",
        ]
    )
    assert code == 0
    assert fake_advertiser.start.await_count == 1
    _config, _dev, prober = seen[0]
    assert prober is not None
    assert prober.interval == 45.0
    probes = {(p.name, p.port): p.path for p in prober.custom_probes}
    assert probes == {("ollama2", 11435): "/v1/models"}


def test_serve_bad_probe_spec_exits_2(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_advertiser: FakeAdvertiser,
) -> None:
    """A malformed tunable fails loudly at start — never a silent ignore."""
    ran: list[tuple[AgentConfig, bool, ServicesProber | None]] = []

    async def fake_run(
        config: AgentConfig,
        *,
        dev: bool = False,
        services: ServicesProber | None = None,
        on_serving: object = None,
    ) -> None:
        if callable(on_serving):
            await on_serving()
        ran.append((config, dev, services))

    monkeypatch.setattr(cli, "run_agent", fake_run)
    assert cli.main(["serve", "--state-dir", str(tmp_path), "--services-probe", "bogus"]) == 2
    assert ran == []  # the agent never came up
    # Fail-fast: a malformed tunable stops serve BEFORE any side effect.
    assert fake_advertiser.start.await_count == 0


# ---------------------------------------------------------------- doctor


def _seed_state(state_dir: Path, *, token_mode: int | None = None) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "device-id").write_text("doctor-id-123\n", encoding="ascii")
    (state_dir / "token").write_text("tok\n", encoding="ascii")
    if token_mode is not None:
        (state_dir / "token").chmod(token_mode)


def test_doctor_healthy_exit_0(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _seed_state(tmp_path, token_mode=0o600)
    code = cli.main(["doctor", "--state-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert "doctor: OK" in out
    assert "token     : present, mode 0600 — ok" in out
    assert "mdns      :" in out  # informational line always present


def test_doctor_missing_token_exit_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _seed_state(tmp_path, token_mode=0o600)
    (tmp_path / "token").unlink()
    code = cli.main(["doctor", "--state-dir", str(tmp_path)])
    assert code == 1
    assert "MISSING" in capsys.readouterr().out


def test_doctor_loose_token_warns_but_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Loose perms are VISIBLE (warn) — serve heals them; doctor never fails on them."""
    _seed_state(tmp_path, token_mode=0o644)
    code = cli.main(["doctor", "--state-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert "WARNING: loose permissions" in out
    # Doctor reports; it does not heal — the mode is untouched.
    assert (tmp_path / "token").stat().st_mode & 0o777 == 0o644


def test_doctor_missing_state_dir_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "nowhere"
    code = cli.main(["doctor", "--state-dir", str(missing)])
    assert code == 1
    assert "MISSING" in capsys.readouterr().out
