# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Shared fixtures: aiohttp TestClient over the real app, no network."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientResponse, web
from aiohttp.test_utils import TestClient, TestServer

from jolt_agent.app import create_app
from jolt_agent.auth import ENV_TOKEN, generate_token
from jolt_agent.config import AgentConfig
from jolt_agent.providers import ProviderRegistry, StubProvider
from jolt_agent.providers.base import ProviderError

# Fully-parameterized client type: satisfies mypy strict ``disallow_any_generics``
# (aiohttp's TestClient is ``Generic[Request, Application]``).
AppClient = TestClient[web.Request, web.Application]


class CountingStubProvider(StubProvider):
    """Stub that counts identity calls for cache assertions."""

    def __init__(self, provider_name: str) -> None:
        super().__init__(provider_name)
        self.identity_calls = 0

    async def identity(self) -> dict[str, Any] | None:
        self.identity_calls += 1
        return await super().identity()


class FailingProvider(StubProvider):
    """Stub whose ``snapshot`` raises ``ProviderError`` for given sections."""

    def __init__(self, provider_name: str, fail_sections: Sequence[str]) -> None:
        super().__init__(provider_name)
        self._fail = set(fail_sections)

    async def snapshot(self, sections: Sequence[str]) -> dict[str, Any]:
        for name in sections:
            if name in self._fail:
                raise ProviderError(f"section {name} unavailable", code="provider_down")
        return await super().snapshot(sections)


@pytest.fixture(autouse=True)
def _clear_token_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a stray ambient env token from shadowing fixture tokens."""
    monkeypatch.delenv(ENV_TOKEN, raising=False)


@pytest.fixture
def token() -> str:
    return generate_token()


@pytest.fixture
def state_dir(tmp_path: Path) -> Path:
    return tmp_path / "state"


@pytest.fixture
def config(state_dir: Path) -> AgentConfig:
    return AgentConfig(state_dir=state_dir)


@pytest.fixture
def registry() -> ProviderRegistry:
    return ProviderRegistry([StubProvider("stub-jtop"), StubProvider("stub-spark")])


@pytest.fixture
def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def write_token_file(state_dir: Path, token: str) -> None:
    """Pre-seed the token file so ``load_token`` picks up the fixture token."""
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "token").write_text(token + "\n", encoding="ascii")


@pytest.fixture
async def client(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> AsyncIterator[AppClient]:
    """Default app under test (stub registry), pre-seeded token."""
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry)
    async with TestClient(TestServer(app)) as test_client:
        yield test_client


@asynccontextmanager
async def make_client(
    config: AgentConfig, token: str, registry: ProviderRegistry | None = None
) -> AsyncIterator[AppClient]:
    """Factory-style client for tests that inject custom registries."""
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry)
    async with TestClient(TestServer(app)) as test_client:
        yield test_client


async def api_get(
    client: AppClient, path: str, headers: dict[str, str] | None = None
) -> ClientResponse:
    """GET ``path`` from the test client and return the response."""
    return await client.session.get(client.make_url(path), headers=headers)
