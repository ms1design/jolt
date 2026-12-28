# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Section-failure isolation and the problem+json error envelope."""

from __future__ import annotations

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from conftest import FailingProvider, api_get, make_client, write_token_file

from jolt_agent.app import REQUEST_ID_HEADER, create_app
from jolt_agent.config import AgentConfig
from jolt_agent.providers import ProviderRegistry, StubProvider
from jolt_agent.providers.base import ProviderError


def test_provider_error_maps_to_problem() -> None:
    problem = ProviderError("jtop socket down", code="provider_down", retryable=False).as_problem()
    assert problem == {
        "code": "provider_down",
        "message": "jtop socket down",
        "retryable": False,
    }


async def test_failing_provider_nulls_only_its_section(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    registry = ProviderRegistry([FailingProvider("stub-bad", ["cpu", "gpu"])])
    async with make_client(config, token, registry) as client:
        response = await api_get(client, "/api/v1/status", headers=auth_headers)

    assert response.status == 200  # isolation: never a 500
    body = await response.json()
    assert body["sections"]["cpu"] is None
    assert body["sections"]["gpu"] is None
    assert body["sections"]["memory"] is not None
    assert set(body["errors"]) == {"cpu", "gpu"}
    assert body["errors"]["cpu"]["code"] == "provider_down"
    assert body["errors"]["cpu"]["retryable"] is True


async def test_next_provider_fills_failed_section(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    registry = ProviderRegistry([FailingProvider("stub-bad", ["cpu"]), StubProvider("stub-good")])
    async with make_client(config, token, registry) as client:
        response = await api_get(client, "/api/v1/status?sections=cpu,memory", headers=auth_headers)

    body = await response.json()
    assert response.status == 200
    assert body["sections"]["cpu"] is not None  # fallback provider answered
    assert body["errors"] == {}


async def test_unhandled_exception_is_500_problem_envelope(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    async def boom(_: web.Request) -> web.Response:
        raise RuntimeError("boom")

    write_token_file(config.state_dir, token)
    app = create_app(config)
    app.router.add_get("/api/v1/boom", boom)
    async with TestClient(TestServer(app)) as client:
        response = await api_get(client, "/api/v1/boom", headers=auth_headers)

    assert response.status == 500
    assert response.content_type == "application/problem+json"
    body = await response.json()
    assert body == {"code": "internal_error", "message": "internal agent error", "retryable": True}
    assert REQUEST_ID_HEADER in response.headers
