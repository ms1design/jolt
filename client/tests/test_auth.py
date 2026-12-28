# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Bearer-token auth: 401/200 paths, token file semantics, env priority."""

from __future__ import annotations

import base64
import logging
import stat
import time
from pathlib import Path

import pytest
from conftest import AppClient, api_get

from jolt_agent import auth as auth_module
from jolt_agent.auth import (
    ENV_TOKEN,
    TOKEN_FILENAME,
    TOKEN_PREV_FILENAME,
    TOKEN_ROTATED_FILENAME,
    ensure_token_file,
    generate_token,
    load_token,
    load_tokens,
    tokens_match,
)
from jolt_agent.fsatomic import atomic_write_text as fs_atomic_write_text

ENDPOINTS = ("/api/v1/ping", "/api/v1/identity", "/api/v1/status")


async def test_missing_header_is_401_problem(client: AppClient) -> None:
    response = await api_get(client, "/api/v1/ping")
    assert response.status == 401
    assert response.content_type == "application/problem+json"
    body = await response.json()
    assert body == {"code": "unauthorized", "message": body["message"], "retryable": False}


async def test_wrong_token_is_401(client: AppClient) -> None:
    response = await api_get(client, "/api/v1/ping", headers={"Authorization": "Bearer nope"})
    assert response.status == 401


async def test_malformed_scheme_is_401(client: AppClient) -> None:
    response = await api_get(client, "/api/v1/ping", headers={"Authorization": "Basic abc"})
    assert response.status == 401


@pytest.mark.parametrize("endpoint", ENDPOINTS)
async def test_valid_token_returns_200(
    client: AppClient, auth_headers: dict[str, str], endpoint: str
) -> None:
    response = await api_get(client, endpoint, headers=auth_headers)
    assert response.status == 200


def test_generate_token_is_32_byte_urlsafe() -> None:
    token = generate_token()
    raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    assert len(raw) >= 32


def test_tokens_match() -> None:
    assert tokens_match("abc123", "abc123")
    assert not tokens_match("abc123", "abc124")
    assert not tokens_match("", "abc123")


def test_ensure_token_file_creates_0600(tmp_path: Path) -> None:
    path = ensure_token_file(tmp_path / "state")
    assert path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(load_token(tmp_path / "state")) > 0


def test_load_token_heals_loose_permissions(tmp_path: Path) -> None:
    path = tmp_path / "state" / TOKEN_FILENAME
    path.parent.mkdir(parents=True)
    path.write_text("sometoken\n", encoding="ascii")
    path.chmod(0o644)
    ensure_token_file(tmp_path / "state")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_token(tmp_path / "state") == "sometoken"


def test_ensure_token_file_logs_loose_permissions_heal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The heal is WARNED, never silent — a loose token file is
    an operator-visible fact(warn + diagnostic)."""
    import logging

    path = tmp_path / "state" / TOKEN_FILENAME
    path.parent.mkdir(parents=True)
    path.write_text("sometoken\n", encoding="ascii")
    path.chmod(0o644)
    with caplog.at_level(logging.WARNING, logger="jolt_agent.auth"):
        ensure_token_file(tmp_path / "state")
    warns = [r for r in caplog.records if "loose permissions" in r.getMessage()]
    assert len(warns) == 1
    assert warns[0].__dict__["previous_mode"] == "0644"  # extra={} field survives

    # A clean 0600 file re-checks silently — no warning spam on every start.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="jolt_agent.auth"):
        ensure_token_file(tmp_path / "state")
    assert [r for r in caplog.records if "loose permissions" in r.getMessage()] == []


def test_load_token_env_wins_over_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / TOKEN_FILENAME).write_text("filetoken\n", encoding="ascii")
    monkeypatch.setenv(ENV_TOKEN, "envtoken")
    assert load_token(state) == "envtoken"


def test_load_token_generates_when_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_TOKEN, raising=False)
    state = tmp_path / "state"
    token = load_token(state)
    assert token
    assert (state / TOKEN_FILENAME).is_file()
    assert stat.S_IMODE((state / TOKEN_FILENAME).stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "corrupt",
    [b"", b"   \n\t\n", b"\x00\x00\n", b"good\x01control", b"\xff\xfe\x00not-ascii"],
)
def test_load_token_heals_empty_or_corrupt_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corrupt: bytes
) -> None:
    monkeypatch.delenv(ENV_TOKEN, raising=False)
    state = tmp_path / "state"
    state.mkdir()
    path = state / TOKEN_FILENAME
    path.write_bytes(corrupt)
    path.chmod(0o644)

    token = load_token(state)

    assert token
    assert path.read_text(encoding="ascii").strip() == token
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_empty_token_heal_does_not_log_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(ENV_TOKEN, raising=False)
    state = tmp_path / "state"
    state.mkdir()
    (state / TOKEN_FILENAME).write_bytes(b"")
    with caplog.at_level(logging.WARNING, logger="jolt_agent.auth"):
        token = load_token(state)
    assert token
    assert "empty or corrupt" in caplog.text
    assert token not in caplog.text


def test_ensure_token_file_writes_atomically_0600(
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

    monkeypatch.setattr(auth_module, "atomic_write_text", spy)
    path = ensure_token_file(tmp_path / "state")
    assert calls == [(path, 0o600)]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_load_token_raises_when_read_back_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_TOKEN, raising=False)
    state = tmp_path / "state"
    state.mkdir()
    path = state / TOKEN_FILENAME
    path.write_bytes(b"")
    monkeypatch.setattr(auth_module, "ensure_token_file", lambda _state_dir: path)
    with pytest.raises(OSError, match="token"):
        load_token(state)


@pytest.mark.parametrize(
    "corrupt",
    [b"\xff\xfe\x00not-ascii", b"good\x01control", b"", b"   \n"],
)
def test_load_tokens_skips_invalid_prev_during_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corrupt: bytes
) -> None:
    monkeypatch.delenv(ENV_TOKEN, raising=False)
    (tmp_path / TOKEN_FILENAME).write_text("primary\n", encoding="ascii")
    (tmp_path / TOKEN_PREV_FILENAME).write_bytes(corrupt)
    (tmp_path / TOKEN_ROTATED_FILENAME).write_text(f"{time.time():.3f}\n", encoding="ascii")

    assert load_tokens(tmp_path) == ["primary"]


def test_load_tokens_expired_prev_unlink_failure_is_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_TOKEN, raising=False)
    (tmp_path / TOKEN_FILENAME).write_text("primary\n", encoding="ascii")
    (tmp_path / TOKEN_PREV_FILENAME).write_text("stale\n", encoding="ascii")

    def deny_unlink(self: Path, missing_ok: bool = False) -> None:
        _ = (self, missing_ok)
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "unlink", deny_unlink)
    assert load_tokens(tmp_path) == ["primary"]
