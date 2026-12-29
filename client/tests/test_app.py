# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Endpoint behaviour: ping/identity/status shapes, caching, request-id, 404.

Plus the identity re-resolution lifecycle: the periodic tick
recovers a late provider, survives failing ticks, and stops with the app.
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from conftest import AppClient, CountingStubProvider, api_get, make_client, write_token_file

from jolt_agent import __version__
from jolt_agent import app as app_module
from jolt_agent.app import KEY_REFRESH_TASK, REQUEST_ID_HEADER, create_app
from jolt_agent.config import AgentConfig, clamp_interval
from jolt_agent.device_id import ResolvedDeviceId
from jolt_agent.identity import IdentityResolver
from jolt_agent.providers import ProviderRegistry, StubProvider
from jolt_agent.providers.base import DEFAULT_SECTIONS


async def test_ping_payload(client: AppClient, auth_headers: dict[str, str]) -> None:
    response = await api_get(client, "/api/v1/ping", headers=auth_headers)
    assert response.status == 200
    body = await response.json()
    assert body["ok"] is True
    assert body["agent"] == __version__
    assert isinstance(body["device_id"], str) and body["device_id"]


async def test_identity_payload_and_caching(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    provider = CountingStubProvider("stub-jtop")
    registry = ProviderRegistry([provider])
    async with make_client(config, token, registry) as client:
        first = await (await api_get(client, "/api/v1/identity", headers=auth_headers)).json()
        second = await (await api_get(client, "/api/v1/identity", headers=auth_headers)).json()

    assert first == second
    assert provider.identity_calls == 1  # cached across requests
    caps = first["capabilities"]
    assert set(caps) == {"providers", "controls", "nvpmodel_models"}
    assert "stub-jtop" in caps["providers"]


async def test_status_payload_shape(
    client: AppClient, auth_headers: dict[str, str], config: AgentConfig
) -> None:
    response = await api_get(client, "/api/v1/status", headers=auth_headers)
    assert response.status == 200
    body = await response.json()
    # The diagnostics block rides every status payload.
    assert set(body) == {"meta", "sections", "errors", "diagnostics"}
    meta = body["meta"]
    assert meta["agent"] == __version__
    assert meta["device_id"]
    assert meta["capabilities"]["providers"]
    assert set(body["sections"]) == set(DEFAULT_SECTIONS)
    assert body["errors"] == {}
    assert all(value is not None for value in body["sections"].values())
    diagnostics = body["diagnostics"]
    assert set(diagnostics) == {"mdns", "token_mode"}
    assert set(diagnostics["mdns"]) == {"backend", "enabled", "detail"}
    token_path = config.state_dir / "token"
    token_path.chmod(0o600)
    response = await api_get(client, "/api/v1/status", headers=auth_headers)
    body = await response.json()
    assert body["diagnostics"]["token_mode"] == "0600"


async def test_status_sections_filter(client: AppClient, auth_headers: dict[str, str]) -> None:
    response = await api_get(client, "/api/v1/status?sections=cpu,gpu", headers=auth_headers)
    body = await response.json()
    assert set(body["sections"]) == {"cpu", "gpu"}


async def test_status_unknown_section_is_null_without_error(
    client: AppClient, auth_headers: dict[str, str]
) -> None:
    response = await api_get(client, "/api/v1/status?sections=nonexistent", headers=auth_headers)
    body = await response.json()
    assert body["sections"]["nonexistent"] is None
    assert body["errors"] == {}


async def test_request_id_echoed(client: AppClient, auth_headers: dict[str, str]) -> None:
    response = await api_get(
        client, "/api/v1/ping", headers={**auth_headers, REQUEST_ID_HEADER: "req-42"}
    )
    assert response.headers[REQUEST_ID_HEADER] == "req-42"


async def test_request_id_generated_when_absent(
    client: AppClient, auth_headers: dict[str, str]
) -> None:
    response = await api_get(client, "/api/v1/ping", headers=auth_headers)
    request_id = response.headers.get(REQUEST_ID_HEADER)
    assert request_id and len(request_id) == 32


async def test_unknown_route_problem_envelope(
    client: AppClient, auth_headers: dict[str, str]
) -> None:
    response = await api_get(client, "/api/v1/nope", headers=auth_headers)
    assert response.status == 404
    assert response.content_type == "application/problem+json"
    body = await response.json()
    assert body["code"] == "not_found"
    assert body["retryable"] is False
    assert REQUEST_ID_HEADER in response.headers


@pytest.mark.parametrize(
    ("requested", "expected"),
    [(0.01, 1.0), (100.0, 60.0), (5.0, 5.0), (0.5, 1.0), (1.0, 1.0), (60.0, 60.0)],
)
def test_interval_clamp(requested: float, expected: float) -> None:
    assert clamp_interval(requested) == expected
    assert AgentConfig(interval=requested).interval == expected


async def test_identity_resolver_rev_is_stable(registry: ProviderRegistry) -> None:
    identity = IdentityResolver(registry)
    first = await identity.get()
    second = await identity.get()
    assert first == second
    assert identity.rev == 1
    await identity.refresh()  # unchanged -> rev stays
    assert identity.rev == 1


# ---------------------------------------------------------------------------
# Identity re-resolution lifecycle
# ---------------------------------------------------------------------------


class LateReadyProvider(StubProvider):
    """Identity arrives late: empty until ``ready`` flips (slow jtop start)."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.ready = False

    async def identity(self) -> dict[str, Any] | None:
        if not self.ready:
            return {}
        return await super().identity()


class FailingRefreshResolver(IdentityResolver):
    """``refresh()`` raises after the first (successful) resolution."""

    def __init__(self, registry: ProviderRegistry) -> None:
        super().__init__(registry)
        self.refresh_calls = 0

    async def refresh(self) -> dict[str, Any]:
        self.refresh_calls += 1
        if self.refresh_calls > 1:
            raise RuntimeError("simulated resolve failure")
        return await super().refresh()


class AlwaysFailingRefreshResolver(IdentityResolver):
    """``refresh()`` always raises — startup must still serve."""

    async def refresh(self) -> dict[str, Any]:
        raise RuntimeError("simulated resolve failure")


async def test_startup_and_ping_survive_identity_refresh_failure(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    registry = ProviderRegistry([StubProvider("stub-jtop")])
    resolver = AlwaysFailingRefreshResolver(registry)
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry, identity=resolver, identity_refresh_interval=0)
    async with TestClient(TestServer(app)) as client:
        ping = await api_get(client, "/api/v1/ping", headers=auth_headers)
        assert ping.status == 200
        body = await ping.json()
        assert body["ok"] is True
        assert isinstance(body["device_id"], str) and body["device_id"]

        ident_resp = await api_get(client, "/api/v1/identity", headers=auth_headers)
        assert ident_resp.status == 200
        ident = await ident_resp.json()
        assert isinstance(ident["device_id"], str) and ident["device_id"]
        assert ident["agent"] == __version__


async def test_fallback_identity_retries_device_id_after_transient_failure(
    config: AgentConfig, registry: ProviderRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(config, registry=registry, identity_refresh_interval=0)
    calls = {"count": 0}

    def flaky_resolve(_state_dir: Any) -> ResolvedDeviceId:  # noqa: ANN401
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("simulated transient failure")
        return ResolvedDeviceId(value="retry-device-id", source="persisted")

    monkeypatch.setattr(app_module, "resolve_device_id", flaky_resolve)
    first = await app_module._fallback_identity_for(app)
    second = await app_module._fallback_identity_for(app)
    third = await app_module._fallback_identity_for(app)

    assert first["device_id"] != "retry-device-id"
    assert second["device_id"] == "retry-device-id"
    assert third["device_id"] == "retry-device-id"
    assert calls["count"] == 2  # successful resolution cached


async def test_identity_re_resolve_tick_recovers_late_provider(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    """A degraded resolve-once identity recovers when the provider appears."""
    provider = LateReadyProvider("stub-jtop")
    registry = ProviderRegistry([provider])
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry, identity_refresh_interval=0.05)
    async with TestClient(TestServer(app)) as client:
        identity = await (await api_get(client, "/api/v1/identity", headers=auth_headers)).json()
        assert identity["rev"] == 1
        assert identity["serial"] is None  # degraded, pinned by resolve-once
        provider.ready = True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.0
        while identity["rev"] == 1:
            assert loop.time() < deadline, "the re-resolve tick never fired"
            await asyncio.sleep(0.05)
            identity = await (
                await api_get(client, "/api/v1/identity", headers=auth_headers)
            ).json()
    assert identity["serial"] == "STUB-SERIAL"
    assert identity["module"] == "Jetson Orin Nano Developer Kit"


async def test_refresh_loop_survives_failures_and_stops_on_shutdown(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    """Failing ticks are logged and skipped; the task is cancelled with the app."""
    registry = ProviderRegistry([StubProvider("stub-jtop")])
    resolver = FailingRefreshResolver(registry)
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry, identity=resolver, identity_refresh_interval=0.05)
    async with TestClient(TestServer(app)) as client:
        response = await api_get(client, "/api/v1/ping", headers=auth_headers)
        assert response.status == 200
        await asyncio.sleep(0.2)  # let failing ticks run
        assert resolver.refresh_calls >= 2  # the loop outlived the failures
        task = app[KEY_REFRESH_TASK]
    assert task.cancelled()


async def test_refresh_interval_non_positive_disables_loop(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry, identity_refresh_interval=0)
    async with TestClient(TestServer(app)):
        assert KEY_REFRESH_TASK not in app


class _FakeClock:
    """Deterministic monotonic clock for status-cache TTL tests."""

    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


async def test_status_cache_ttl_uses_requested_interval_and_epoch() -> None:
    clock = _FakeClock(100.0)
    cache = app_module._StatusCache(60.0, clock=clock)
    calls: list[tuple[str, ...]] = []

    async def build(sections: Sequence[str]) -> dict[str, Any]:
        calls.append(tuple(sections))
        return {"sections": list(sections), "n": len(calls)}

    first = await cache.get(["cpu"], 0.5, (0, 0, 0), build)
    assert await cache.get(["cpu"], 0.5, (0, 0, 0), build) is first
    assert len(calls) == 1

    # Different requested interval is a distinct cache key.
    longer = await cache.get(["cpu"], 2.0, (0, 0, 0), build)
    assert len(calls) == 2
    assert longer is not first

    # The 0.5 s request expires after min(60, 0.5)*0.95 = 0.475 s, not the
    # agent config's 57 s; the 2 s entry stays cached.
    clock.now += 0.48
    refreshed = await cache.get(["cpu"], 0.5, (0, 0, 0), build)
    assert len(calls) == 3
    assert refreshed is not first
    assert await cache.get(["cpu"], 2.0, (0, 0, 0), build) is longer
    assert len(calls) == 3

    # Different section set is a distinct key.
    await cache.get(["gpu"], 0.5, (0, 0, 0), build)
    assert len(calls) == 4
    # An epoch bump (capabilities / identity / GPU ceiling) invalidates.
    await cache.get(["cpu"], 0.5, (1, 0, 0), build)
    assert len(calls) == 5
    await cache.get(["cpu"], 2.0, (0, 0, 1), build)
    assert len(calls) == 6


async def test_status_cache_single_flight_per_key_never_blocks_other_keys() -> None:
    cache = app_module._StatusCache(60.0, clock=lambda: 0.0)
    release = asyncio.Event()
    started = asyncio.Event()
    slow_calls: list[tuple[str, ...]] = []

    async def slow_build(sections: Sequence[str]) -> dict[str, Any]:
        slow_calls.append(tuple(sections))
        started.set()
        await release.wait()
        return {"ok": list(sections)}

    async def fast_build(sections: Sequence[str]) -> dict[str, Any]:
        return {"fast": list(sections)}

    first = asyncio.create_task(cache.get(["cpu"], 0.5, (0, 0, 0), slow_build))
    await started.wait()
    second = asyncio.create_task(cache.get(["cpu"], 0.5, (0, 0, 0), slow_build))
    # A different key builds immediately while the slow key is in flight.
    assert await asyncio.wait_for(cache.get(["gpu"], 0.5, (0, 0, 0), fast_build), timeout=1.0) == {
        "fast": ["gpu"]
    }
    release.set()
    assert await first == await second == {"ok": ["cpu"]}
    assert slow_calls == [("cpu",)]  # same-key callers shared one build


async def test_run_agent_on_serving_runs_after_serve_agent_yields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``on_serving`` fires after the listener/yield, before the stop wait."""
    events: list[str] = []

    @asynccontextmanager
    async def fake_serve_agent(
        config: AgentConfig, *, services: object = None
    ) -> AsyncIterator[object]:
        del config, services
        events.append("bound")
        try:
            yield object()
        finally:
            events.append("cleanup")

    loop = asyncio.get_running_loop()
    handlers: dict[int, Callable[[], None]] = {}

    def _capture_signal(sig: int, callback: Callable[..., None], *args: object) -> None:
        handlers[sig] = lambda: callback(*args)

    async def on_serving() -> None:
        events.append("serving")
        handlers[signal.SIGTERM]()

    monkeypatch.setattr(loop, "add_signal_handler", _capture_signal)
    monkeypatch.setattr(app_module, "serve_agent", fake_serve_agent)

    await app_module.run_agent(AgentConfig(state_dir=tmp_path), on_serving=on_serving)
    assert events == ["bound", "serving", "cleanup"]


async def test_run_agent_on_serving_skipped_when_bind_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A bind failure before the yield never starts mDNS."""

    @asynccontextmanager
    async def failing_serve_agent(
        config: AgentConfig, *, services: object = None
    ) -> AsyncIterator[object]:
        del config, services
        raise OSError("address already in use")
        yield  # pragma: no cover

    called: list[bool] = []

    async def on_serving() -> None:
        called.append(True)

    def _ignore_signal(*_args: object) -> None:
        return None

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", _ignore_signal)
    monkeypatch.setattr(app_module, "serve_agent", failing_serve_agent)

    with pytest.raises(OSError, match="address already in use"):
        await app_module.run_agent(AgentConfig(state_dir=tmp_path), on_serving=on_serving)
    assert called == []
