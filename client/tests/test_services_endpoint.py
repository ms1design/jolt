# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Endpoint behaviour of ``GET /api/v1/services``: auth gate, empty
default, cached-scan serving, custom-probe entries. Self-contained fakes
(no conftest edits)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from conftest import AppClient, api_get, write_token_file

from jolt_agent.app import REQUEST_ID_HEADER, create_app
from jolt_agent.config import AgentConfig
from jolt_agent.services.probe import (
    LOOPBACK_HOST,
    LOOPBACK_HOSTS,
    CustomProbe,
    ScanTarget,
    ServicesProber,
)

OLLAMA_VERSION = {"version": "0.14.5"}
OLLAMA_TAGS = {
    "models": [
        {
            "name": "llama3:8b",
            "model": "llama3:8b",
            "details": {
                "format": "gguf",
                "family": "llama",
                "parameter_size": "8.0B",
                "quantization_level": "Q4_0",
            },
        }
    ]
}
OLLAMA_PS: dict[str, Any] = {"models": []}

OPENAI_MODELS = {
    "object": "list",
    "data": [{"id": "jan-tiny", "object": "model", "owned_by": "custom"}],
}


async def _serve(app: web.Application) -> tuple[web.AppRunner, int]:
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, LOOPBACK_HOST, 0)
    await site.start()
    return runner, int(runner.addresses[0][1])


def _ollama_app() -> web.Application:
    async def version(_request: web.Request) -> web.Response:
        return web.json_response(OLLAMA_VERSION)

    async def tags(_request: web.Request) -> web.Response:
        return web.json_response(OLLAMA_TAGS)

    async def ps(_request: web.Request) -> web.Response:
        return web.json_response(OLLAMA_PS)

    app = web.Application()
    app.router.add_get("/api/version", version)
    app.router.add_get("/api/tags", tags)
    app.router.add_get("/api/ps", ps)
    return app


def _openai_app() -> web.Application:
    async def models(_request: web.Request) -> web.Response:
        return web.json_response(OPENAI_MODELS)

    app = web.Application()
    app.router.add_get("/v1/models", models)
    return app


async def _serve_cached(
    client: AppClient, path: str, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, Any], str]:
    """GET ``path`` once; return (status, json body, request-id header)."""
    response = await api_get(client, path, headers=headers)
    body: dict[str, Any] = await response.json()
    return response.status, body, response.headers.get(REQUEST_ID_HEADER, "")


async def test_services_empty_by_default(client: AppClient, auth_headers: dict[str, str]) -> None:
    status, body, _ = await _serve_cached(client, "/api/v1/services", headers=auth_headers)
    assert status == 200
    assert body["servers"] == []
    assert body["meta"]["last_scan"] is None
    assert body["meta"]["changes"] == 0


async def test_services_requires_auth(client: AppClient) -> None:
    status, body, _ = await _serve_cached(client, "/api/v1/services")
    assert status == 401
    assert body["code"] == "unauthorized"


async def test_services_serves_cached_scan(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    fake_runner, port = await _serve(_ollama_app())
    prober = ServicesProber(targets=(ScanTarget(port=port, kinds=("ollama",)),))
    try:
        payload = await prober.scan_once()
        write_token_file(config.state_dir, token)
        app = create_app(config, services=prober)
        async with TestClient(TestServer(app)) as client:
            status, body, _ = await _serve_cached(client, "/api/v1/services", headers=auth_headers)
            assert status == 200
            assert body == payload
            (record,) = body["servers"]
            assert record["kind"] == "ollama"
            assert record["models"][0]["details"]["quant"] == "Q4_0"
            assert body["meta"]["last_scan"] is not None
            # second call serves the identical cached scan
            _, again, _ = await _serve_cached(client, "/api/v1/services", headers=auth_headers)
            assert again == body
    finally:
        await prober.stop()
        await fake_runner.cleanup()


async def test_services_custom_probe_entry(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    assert LOOPBACK_HOST in LOOPBACK_HOSTS
    fake_runner, port = await _serve(_openai_app())
    prober = ServicesProber(targets=())
    try:
        prober.apply_options(
            {"services": {"probes": [{"name": "jan", "port": port, "path": "/v1/models"}]}}
        )
        await prober.scan_once()
        write_token_file(config.state_dir, token)
        app = create_app(config, services=prober)
        async with TestClient(TestServer(app)) as client:
            status, body, _ = await _serve_cached(client, "/api/v1/services", headers=auth_headers)
            assert status == 200
            (record,) = body["servers"]
            assert record["kind"] == "jan"
            assert record["port"] == port
            assert record["api"] == "openai"
            assert record["auth_required"] is False
            assert record["models"] == [{"id": "jan-tiny"}]
    finally:
        await prober.stop()
        await fake_runner.cleanup()


async def test_services_401_probe_reports_auth_required(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    async def guarded(_request: web.Request) -> web.Response:
        return web.json_response({"error": "auth"}, status=401)

    fake_app = web.Application()
    fake_app.router.add_get("/v1/models", guarded)
    fake_runner, port = await _serve(fake_app)
    prober = ServicesProber(targets=(), custom_probes=[CustomProbe(name="jan", port=port)])
    try:
        await prober.scan_once()
        write_token_file(config.state_dir, token)
        app = create_app(config, services=prober)
        async with TestClient(TestServer(app)) as client:
            _, body, _ = await _serve_cached(client, "/api/v1/services", headers=auth_headers)
            (record,) = body["servers"]
            assert record["kind"] == "jan"
            assert record["auth_required"] is True
            assert record["models"] == []
    finally:
        await prober.stop()
        await fake_runner.cleanup()


# --------------------------------------------------------------------------
# POST /api/v1/services/options — the HA options-push route
# --------------------------------------------------------------------------


async def test_services_options_requires_auth(client: AppClient) -> None:
    response = await client.post("/api/v1/services/options", json={"services": {}})
    assert response.status == 401


async def test_services_options_push_extra_ports_rescans(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    # A vLLM-shaped fake on an operator port: the push must fingerprint it
    # with the full matrix and answer with the fresh scan.
    async def server_info(_request: web.Request) -> web.Response:
        return web.json_response({"vllm_version": "0.6.4"})

    async def models(_request: web.Request) -> web.Response:
        return web.json_response({"data": [{"id": "extra-model"}]})

    fake_app = web.Application()
    fake_app.router.add_get("/server_info", server_info)
    fake_app.router.add_get("/v1/models", models)
    fake_runner, port = await _serve(fake_app)

    prober = ServicesProber(targets=())
    try:
        write_token_file(config.state_dir, token)
        app = create_app(config, services=prober)
        async with TestClient(TestServer(app)) as client:
            response = await client.post(
                "/api/v1/services/options",
                json={"services": {"extra_ports": [port]}},
                headers=auth_headers,
            )
            assert response.status == 200
            body: dict[str, Any] = await response.json()
            (record,) = body["servers"]
            assert record["kind"] == "vllm"
            assert record["port"] == port
            assert record["models"] == [{"id": "extra-model"}]
            # The push stuck: a later cached GET serves the same scan.
            _, cached, _ = await _serve_cached(client, "/api/v1/services", headers=auth_headers)
            assert cached["servers"] == body["servers"]
    finally:
        await prober.stop()
        await fake_runner.cleanup()


async def test_services_options_malformed_body_is_400(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    write_token_file(config.state_dir, token)
    app = create_app(config, services=ServicesProber(targets=()))
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/v1/services/options",
            data="not json",
            headers={**auth_headers, "Content-Type": "application/json"},
        )
        assert response.status == 400
        # problem+json, the house envelope — never a bare {"error": …}
        assert response.content_type == "application/problem+json"
        body: dict[str, Any] = await response.json()
        assert body["code"] == "invalid_json"
        assert isinstance(body["message"], str) and body["message"]
        assert body["retryable"] is False


async def test_services_options_non_object_body_is_400_problem(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    write_token_file(config.state_dir, token)
    app = create_app(config, services=ServicesProber(targets=()))
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/v1/services/options",
            json=["a list, not an object"],
            headers=auth_headers,
        )
        assert response.status == 400
        assert response.content_type == "application/problem+json"
        body: dict[str, Any] = await response.json()
        assert body["code"] == "invalid_body"


async def test_services_options_without_engine_is_503_problem() -> None:
    """No services engine mounted: 503 problem+json, retryable.

    `create_app` always installs a prober, so the guard is exercised at the
    handler level with a bare app (no KEY_SERVICES).
    """
    from jolt_agent.services.probe import handle_services_options

    app = web.Application()
    app.router.add_post("/options", handle_services_options)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/options", json={"services": {}})
        assert response.status == 503
        assert response.content_type == "application/problem+json"
        body: dict[str, Any] = await response.json()
        assert body["code"] == "services_unavailable"
        assert body["retryable"] is True


@pytest.mark.parametrize(
    ("block", "fragment"),
    [
        ({"interval": True}, "interval"),
        ({"interval": 10**400}, "interval"),
        ({"metrics_interval": True}, "metrics_interval"),
        ({"metrics_interval": "10"}, "metrics_interval"),
        ({"metrics_interval": 10**400}, "metrics_interval"),
        ({"probes": [{"name": "x", "port": True}]}, "port"),
        ({"probes": [{"name": "x", "port": 0}]}, "between 1 and 65535"),
        ({"probes": [{"name": "x", "port": 80, "path": "v1/models"}]}, "start with '/'"),
        ({"probes": [{"port": 80}]}, "name"),
        ({"probes": [{"name": "", "port": 80}]}, "name"),
        ({"probes": ["garbage"]}, "objects"),
    ],
)
async def test_services_options_invalid_rejected_without_corruption(
    config: AgentConfig,
    token: str,
    auth_headers: dict[str, str],
    block: dict[str, Any],
    fragment: str,
) -> None:
    prober = ServicesProber(targets=())
    try:
        write_token_file(config.state_dir, token)
        app = create_app(config, services=prober)
        async with TestClient(TestServer(app)) as client:
            ok = await client.post(
                "/api/v1/services/options",
                json={"services": {"extra_ports": [6001]}},
                headers=auth_headers,
            )
            assert ok.status == 200
            response = await client.post(
                "/api/v1/services/options",
                json={"services": block},
                headers=auth_headers,
            )
            assert response.status == 400
            assert response.content_type == "application/problem+json"
            body: dict[str, Any] = await response.json()
            assert body["code"] == "invalid_options"
            assert fragment in body["message"]
            # Rejected options never corrupt the active target set.
            assert prober.interval == 60.0
            assert [target.port for target in prober.extra_targets] == [6001]
            assert prober.custom_probes == ()
    finally:
        await prober.stop()


async def test_services_options_malformed_probes_do_not_clear_existing(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    prober = ServicesProber(targets=())
    try:
        write_token_file(config.state_dir, token)
        app = create_app(config, services=prober)
        async with TestClient(TestServer(app)) as client:
            valid = await client.post(
                "/api/v1/services/options",
                json={"services": {"probes": [{"name": "keep", "port": 6001}]}},
                headers=auth_headers,
            )
            assert valid.status == 200
            existing = prober.custom_probes
            for block in (
                {"services": {"probes": [{"port": 80}]}},
                {"services": {"probes": [{"name": "", "port": 80}]}},
                {"services": {"probes": ["garbage"]}},
            ):
                response = await client.post(
                    "/api/v1/services/options",
                    json=block,
                    headers=auth_headers,
                )
                assert response.status == 400
                body: dict[str, Any] = await response.json()
                assert body["code"] == "invalid_options"
                assert prober.custom_probes == existing
    finally:
        await prober.stop()


async def test_services_options_survive_app_restart(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    prober1 = ServicesProber(targets=())
    try:
        write_token_file(config.state_dir, token)
        app1 = create_app(config, services=prober1)
        async with TestClient(TestServer(app1)) as client:
            response = await client.post(
                "/api/v1/services/options",
                json={
                    "services": {
                        "interval": 30,
                        "metrics_interval": 15,
                        "litellm_key": "sk-secret",
                        "litellm_port": 4000,
                        "extra_ports": [6001],
                    }
                },
                headers=auth_headers,
            )
            assert response.status == 200
    finally:
        await prober1.stop()

    prober2 = ServicesProber(targets=())
    try:
        app2 = create_app(config, services=prober2)
        assert app2 is not None
        assert prober2.interval == 30.0
        assert prober2.metrics_interval == 15.0
        assert prober2.litellm_key == "sk-secret"
        assert prober2.litellm_port == 4000
        assert [target.port for target in prober2.extra_targets] == [6001]
    finally:
        await prober2.stop()


async def test_services_payload_json_cache_invalidates_on_scan() -> None:
    """GET /services serves cached serialized bytes; a scan invalidates."""
    prober = ServicesProber(targets=())
    try:
        first = prober.payload_json()
        assert prober.payload_json() is first  # same bytes object on cache hit
        await prober.scan_once()
        assert prober.payload_json() is not first
    finally:
        await prober.stop()


class _FakeMetrics:
    """Minimal metrics scraper returning one deterministic block."""

    async def collect(
        self,
        ctx: object,
        kind: str,
        port: int,
        *,
        model_ids: Sequence[str] = (),
        auth_headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        _ = (ctx, kind, port, model_ids, auth_headers)
        return {"prompt_tokens": 1234.0, "completion_tokens": 56.0}

    def outcome(self, kind: str, port: int) -> str | None:
        _ = (kind, port)
        return None


async def test_services_payload_json_cache_invalidates_on_metrics_refresh() -> None:
    """``_refresh_record`` mutates the record in place; serialized bytes refresh."""
    prober = ServicesProber(targets=(), metrics=_FakeMetrics())
    try:
        prober._payload = {
            "servers": [{"kind": "vllm", "port": 6001, "models": []}],
            "meta": {"interval": 60.0, "last_scan": None},
        }
        first = prober.payload_json()
        assert b"prompt_tokens" not in first
        await prober._refresh_record(
            "vllm",
            6001,
            [],
            session=None,
            semaphore=asyncio.Semaphore(1),  # type: ignore[arg-type]
        )
        second = prober.payload_json()
        assert second is not first
        assert b'"prompt_tokens":1234.0' in second
    finally:
        await prober.stop()


async def test_services_metrics_projection_endpoint(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    """``?metrics=1`` serves only kind/port/metrics on the hot feed."""
    prober = ServicesProber(targets=())
    prober._payload = {
        "servers": [
            {
                "kind": "vllm",
                "port": 6001,
                "version": "1",
                "models": [{"id": "m"}],
                "api": "openai",
                "metrics": {"prompt_tokens": 10.0},
            },
            {"kind": "ollama", "port": 11434, "models": []},
        ],
        "meta": {"interval": 60.0, "last_scan": "x"},
    }
    write_token_file(config.state_dir, token)
    app = create_app(config, services=prober)
    async with TestClient(TestServer(app)) as client:
        status, body, _ = await _serve_cached(
            client, "/api/v1/services?metrics=1", headers=auth_headers
        )
        assert status == 200
        assert body == {
            "servers": [
                {
                    "kind": "vllm",
                    "port": 6001,
                    "metrics": {"prompt_tokens": 10.0},
                },
                {"kind": "ollama", "port": 11434},
            ]
        }
        assert "meta" not in body
        # Full payload still carries metadata + models.
        _, full, _ = await _serve_cached(client, "/api/v1/services", headers=auth_headers)
        assert full["meta"]["last_scan"] == "x"
        assert full["servers"][0]["models"] == [{"id": "m"}]


async def test_services_metrics_projection_empty_by_default(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    prober = ServicesProber(targets=())
    write_token_file(config.state_dir, token)
    app = create_app(config, services=prober)
    async with TestClient(TestServer(app)) as client:
        _, body, _ = await _serve_cached(client, "/api/v1/services?metrics=1", headers=auth_headers)
    assert body == {"servers": []}
