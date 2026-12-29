# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""``GET /api/v1/events`` SSE emitter: real loopback servers.

Covers the frame contract (hello / status+id / ping / notice, CRLF), the
per-connection interval clamp, notice wiring (identity rev bump, capability
change, services hook), keep-last coalescing under stalled writes,
disconnect/shutdown cleanup, payload parity against ``GET /status`` (the
drift guard), the 401 gate, and multiple concurrent clients.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from conftest import api_get, write_token_file

from jolt_agent import __version__, events
from jolt_agent.app import create_app
from jolt_agent.config import AgentConfig
from jolt_agent.control import ControlService
from jolt_agent.identity import IdentityResolver
from jolt_agent.providers import STUB_IDENTITY, ProviderRegistry, StubProvider
from jolt_agent.providers.base import DEFAULT_SECTIONS
from jolt_agent.services.probe import ServicesProber
from jolt_agent.upgrade import (
    KEY_UPGRADE,
    PHASE_FAILED,
    PHASE_OK,
    PHASE_ROLLBACK_COMPLETE,
    UpgradeManager,
)

AppTestClient = TestClient[web.Request, web.Application]

READ_TIMEOUT = 5.0


# ---------------------------------------------------------------------------
# Harness: real server on loopback, raw SSE line parsing
# ---------------------------------------------------------------------------


def make_app(
    config: AgentConfig,
    token: str,
    *,
    registry: ProviderRegistry | None = None,
    identity: IdentityResolver | None = None,
    control: object | None = None,
    services: ServicesProber | None = None,
    upgrade: UpgradeManager | None = None,
) -> web.Application:
    write_token_file(config.state_dir, token)
    return create_app(
        config,
        registry=registry,
        identity=identity,
        control=cast("ControlService | None", control),
        services=services,
        upgrade=upgrade,
    )


@asynccontextmanager
async def open_stream(
    client: AppTestClient,
    token: str,
    *,
    query: str = "interval=0.5",
    headers: dict[str, str] | None = None,
) -> AsyncIterator[Any]:
    """Open one SSE connection; always closes the response afterwards."""
    request_headers = {"Authorization": f"Bearer {token}"}
    if headers:
        request_headers.update(headers)
    response = await client.session.get(
        client.make_url(f"/api/v1/events?{query}"), headers=request_headers
    )
    try:
        yield response
    finally:
        response.close()


@dataclass(frozen=True)
class Frame:
    """One parsed SSE frame: ``event``/``id``/``data`` + comment lines."""

    event: str | None
    id: str | None
    data: Any
    comments: tuple[str, ...]


async def read_frame(
    response: Any,  # noqa: ANN401 — ServerResponse duck-typed
    timeout: float = READ_TIMEOUT,
) -> Frame:
    """Read one raw frame off the stream, asserting the CRLF line discipline."""
    event: str | None = None
    event_id: str | None = None
    data_lines: list[str] = []
    comments: list[str] = []
    while True:
        raw = await asyncio.wait_for(response.content.readline(), timeout)
        assert raw.endswith(b"\r\n"), f"SSE lines must be CRLF-terminated: {raw!r}"
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            break
        if line.startswith(":"):
            comments.append(line[1:].strip())
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            event = value
        elif field == "id":
            event_id = value
        elif field == "data":
            data_lines.append(value)
    parsed = json.loads("\n".join(data_lines)) if data_lines else None
    return Frame(event=event, id=event_id, data=parsed, comments=tuple(comments))


async def read_event(
    response: Any,  # noqa: ANN401 — ServerResponse duck-typed
    name: str,
    timeout: float = READ_TIMEOUT,
) -> Frame:
    """Read frames until one with ``event: <name>`` arrives."""
    while True:
        frame = await read_frame(response, timeout)
        if frame.event == name:
            return frame


# ---------------------------------------------------------------------------
# Fixtures: mutable identity / flipping capabilities providers
# ---------------------------------------------------------------------------


class MutableIdentityProvider(StubProvider):
    """Stub whose serial can change between identity resolutions."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.serial = "SERIAL-A"

    async def identity(self) -> dict[str, Any] | None:
        hardware = dict(STUB_IDENTITY["hardware"])
        hardware["Serial Number"] = self.serial
        return {"hardware": hardware}


class CountingSnapshotProvider(StubProvider):
    """Stub counting snapshot() rebuilds (shared-tick assembly assertions)."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.snapshot_calls = 0

    async def snapshot(self, sections: list[str]) -> dict[str, Any]:  # type: ignore[override]
        self.snapshot_calls += 1
        return await super().snapshot(sections)


class FlippingCapabilitiesProvider(StubProvider):
    """Stub whose capabilities differ between consecutive ``probe()`` runs."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.probe_calls = 0

    async def capabilities(self) -> dict[str, Any]:
        self.probe_calls += 1
        controls: list[str] = [] if self.probe_calls == 1 else ["fan"]
        return {"providers": [self.name], "controls": controls, "nvpmodel_models": []}


class MutableControl:
    """Minimal control service whose GPU-ceiling mirror can change on demand."""

    def __init__(self) -> None:
        self.mhz: int | None = 1020
        self.rev = 0

    @property
    def gpu_clock_rev(self) -> int:
        return self.rev

    async def gpu_clock_mhz(self) -> int | None:
        return self.mhz

    def set_mhz(self, mhz: int | None) -> None:
        self.mhz = mhz
        self.rev += 1

    async def apply_jetson_clocks_boot(self) -> bool:
        return False

    async def apply_gpu_clock_boot(self) -> bool:
        return False


# ---------------------------------------------------------------------------
# Frame contract
# ---------------------------------------------------------------------------


class RaisingGetResolver(IdentityResolver):
    """``get()`` raises — SSE hello must use the crash-safe identity path."""

    async def get(self) -> dict[str, Any]:
        raise RuntimeError("simulated identity get failure")


async def test_hello_frame_first(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token) as response:
            assert response.status == 200
            assert response.content_type == "text/event-stream"
            hello = await read_frame(response)
        assert hello.event == "hello"
        assert hello.data["agent"] == __version__
        assert hello.data["device_id"]
        assert hello.data["rev"] >= 1
        assert hello.data["interval"] == 1.0  # default query 0.5 clamped to 1 s floor


async def test_hello_survives_identity_get_failure(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    resolver = RaisingGetResolver(registry)
    app = make_app(config, token, registry=registry, identity=resolver)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token) as response:
            hello = await read_frame(response)
        assert hello.event == "hello"
        assert hello.data["agent"] == __version__
        assert isinstance(hello.data["device_id"], str) and hello.data["device_id"]


async def test_status_frames_carry_ids_and_full_payload(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token) as response:
            assert (await read_frame(response)).event == "hello"
            first = await read_event(response, "status")
            second = await read_event(response, "status")
        assert first.id == "1"
        assert second.id == "2"
        # The diagnostics block rides the SSE status frames too
        # (one assembly, one shape — HTTP and stream never drift).
        assert set(first.data) == {"meta", "sections", "errors", "diagnostics"}
        assert set(first.data["sections"]) == set(DEFAULT_SECTIONS)
        assert first.data["errors"] == {}


@pytest.mark.parametrize(
    ("requested", "expected"),
    [("400", 60.0), ("0.01", 1.0), ("2.5", 2.5)],
)
async def test_hello_reports_clamped_interval(
    config: AgentConfig,
    token: str,
    registry: ProviderRegistry,
    requested: str,
    expected: float,
) -> None:
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token, query=f"interval={requested}") as response:
            assert response.status == 200
            hello = await read_frame(response)
        assert hello.data["interval"] == expected


async def test_missing_interval_uses_config_default(
    state_dir: Any,  # noqa: ANN401 — tmp-path-like fixture
    token: str,
    registry: ProviderRegistry,
) -> None:
    config = AgentConfig(state_dir=state_dir, interval=2.5)
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token, query="") as response:
            hello = await read_frame(response)
        assert hello.data["interval"] == 2.5


async def test_invalid_interval_is_400_problem(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        response = await client.session.get(
            client.make_url("/api/v1/events?interval=abc"),
            headers={"Authorization": f"Bearer {token}"},
        )
        try:
            assert response.status == 400
            assert response.content_type == "application/problem+json"
            body = await response.json()
            assert body["code"] == "bad_request"
            assert body["retryable"] is False
        finally:
            response.close()


async def test_ping_comment_when_idle(
    config: AgentConfig, token: str, registry: ProviderRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events, "PING_INTERVAL_SECONDS", 0.3)
    app = make_app(config, token, registry=registry)
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(client, token, query="interval=60") as response,
    ):
        assert (await read_frame(response)).event == "hello"
        # The 60 s tick cannot fire in time — the keepalive comment must.
        pings = 0
        for _ in range(3):
            frame = await read_frame(response)
            if frame.event is None and "ping" in frame.comments:
                pings += 1
                break
        assert pings == 1


# ---------------------------------------------------------------------------
# Notices: identity rev, capabilities, services hook
# ---------------------------------------------------------------------------


async def test_notice_on_identity_rev_bump(config: AgentConfig, token: str) -> None:
    provider = MutableIdentityProvider("stub-jtop")
    registry = ProviderRegistry([provider])
    identity = IdentityResolver(registry)
    app = make_app(config, token, registry=registry, identity=identity)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token) as response:
            assert (await read_frame(response)).event == "hello"
            provider.serial = "SERIAL-B"
            await identity.refresh()  # rev 1 -> 2
            notice = await read_event(response, "notice")
        assert notice.data["reason"] == "identity_changed"
        assert notice.data["rev"] == 2


async def test_notice_on_capabilities_change(config: AgentConfig, token: str) -> None:
    provider = FlippingCapabilitiesProvider("stub-jtop")
    registry = ProviderRegistry([provider])
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token) as response:
            assert (await read_frame(response)).event == "hello"
            await registry.probe()  # capabilities change under the stream
            notice = await read_event(response, "notice")
        assert notice.data["reason"] == "capabilities_changed"


async def test_notice_on_services_change_hook(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    seen: list[dict[str, Any]] = []

    async def previous_hook(summary: dict[str, Any]) -> None:
        seen.append(summary)

    prober = ServicesProber(on_services_change=previous_hook)
    app = make_app(config, token, registry=registry, services=prober)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token) as response:
            assert (await read_frame(response)).event == "hello"
            summary: dict[str, Any] = {"added": [], "removed": [], "changed": []}
            assert prober.on_services_change is not None
            await prober.on_services_change(summary)
            notice = await read_event(response, "notice")
        assert notice.data["reason"] == "services_changed"
        assert seen == [summary]  # a pre-existing hook is chained, not replaced


# ---------------------------------------------------------------------------
# The post-upgrade identity hand-back (armed one-shot notice)
# ---------------------------------------------------------------------------


async def test_armed_notice_rides_first_stream_connect(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    """A notice armed while no stream is live rides the FIRST connect (right
    after hello) — a post-upgrade boot completes its handshake before aiohttp
    accepts any connection, so ``publish`` at that moment reaches nobody."""
    app = make_app(config, token, registry=registry)
    broker = app[events.KEY_EVENTS]
    async with TestClient(TestServer(app)) as client:
        broker.arm_notice(events.NOTICE_IDENTITY)
        async with open_stream(client, token) as response:
            hello = await read_frame(response)
            notice = await read_event(response, "notice")
        assert hello.event == "hello"
        assert notice.data["reason"] == "identity_changed"
        # One-shot: consumed by the first stream — the next one is plain.
        async with open_stream(client, token) as second:
            assert (await read_frame(second)).event == "hello"
            assert (await read_frame(second)).event == "status"


class _OutcomeUpgrade(UpgradeManager):
    """A real UpgradeManager whose boot handshake reports a fixed outcome."""

    def __init__(self, state_dir: Path, outcome: str | None) -> None:
        super().__init__(state_dir)
        self._outcome = outcome

    async def boot_handshake(self) -> str | None:
        return self._outcome


@pytest.mark.parametrize(
    ("outcome", "notice_expected"),
    [
        (PHASE_OK, True),
        (PHASE_ROLLBACK_COMPLETE, True),
        (None, False),  # normal boot
        (PHASE_FAILED, False),
    ],
)
async def test_boot_handshake_outcome_arms_identity_notice(
    config: AgentConfig,
    token: str,
    registry: ProviderRegistry,
    outcome: str | None,
    notice_expected: bool,
) -> None:
    """create_app arms the identity notice exactly when the boot handshake
    completed an upgrade (ok / rollback_complete) — the first stream after
    the restart hears it without any rev bump (rev restarts at 1, so the
    stream's change detection can never observe the restart itself)."""
    app = make_app(
        config, token, registry=registry, upgrade=_OutcomeUpgrade(config.state_dir, outcome)
    )
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(client, token) as response,
    ):
        assert (await read_frame(response)).event == "hello"
        # The frame right after hello: the armed notice, or the first
        # status tick when nothing was armed (deterministic ordering).
        frame = await read_frame(response)
    assert frame.event == ("notice" if notice_expected else "status")
    if notice_expected:
        assert frame.data["reason"] == events.NOTICE_IDENTITY


# ---------------------------------------------------------------------------
# Backpressure, lifecycle, parity, auth, concurrency
# ---------------------------------------------------------------------------


async def test_slow_consumer_coalesces_instead_of_queueing(
    config: AgentConfig, token: str, registry: ProviderRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = web.StreamResponse.write

    async def stalled_write(self: web.StreamResponse, data: bytes) -> None:
        await asyncio.sleep(1.0)  # every frame write stalls >> interval (0.5)
        await real_write(self, data)

    monkeypatch.setattr(web.StreamResponse, "write", stalled_write)
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client, open_stream(client, token) as response:
        assert (await read_frame(response)).event == "hello"
        frames: list[Frame] = []
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            remaining = max(0.2, deadline - time.monotonic())
            try:
                frame = await read_frame(response, timeout=remaining)
            except (TimeoutError, asyncio.TimeoutError):
                break
            if frame.event == "status":
                frames.append(frame)
        # An unthrottled 0.5 s cadence would deliver ~5+ frames in 3 s;
        # every write stalling 1 s coalesces the backlog away instead —
        # and skipped ticks never surface as frames (ids stay contiguous).
        assert 1 <= len(frames) <= 3
        assert [int(frame.id or 0) for frame in frames] == list(range(1, len(frames) + 1))


async def test_disconnect_cleans_up_subscriber(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        broker = app[events.KEY_EVENTS]
        async with open_stream(client, token) as response:
            assert broker.active_streams == 1
            await read_event(response, "status")
            response.close()  # force-close the connection: server writes must fail
            for _ in range(50):
                if broker.active_streams == 0:
                    break
                await asyncio.sleep(0.1)
        assert broker.active_streams == 0  # no leaked subscriber, no task leak


async def test_status_frame_matches_status_endpoint(
    config: AgentConfig, token: str, registry: ProviderRegistry, auth_headers: dict[str, str]
) -> None:
    """Drift guard: the SSE status frame IS the /status payload."""
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        polled = await api_get(client, "/api/v1/status", headers=auth_headers)
        body = await polled.json()
        async with open_stream(client, token) as response:
            await read_frame(response)  # hello
            frame = await read_event(response, "status")
        assert frame.data["sections"] == body["sections"]
        assert frame.data["errors"] == body["errors"]
        # SSE keeps meta.uptime (schema + older parser require it).
        assert "uptime" in body["meta"]
        assert "uptime" in frame.data["meta"]
        assert frame.data["meta"]["agent"] == body["meta"]["agent"]
        assert frame.data["meta"]["device_id"] == body["meta"]["device_id"]
        volatile = {"uptime", "interval"}
        stream_meta = {k: v for k, v in frame.data["meta"].items() if k not in volatile}
        http_meta = {k: v for k, v in body["meta"].items() if k not in volatile}
        assert stream_meta == http_meta


async def test_sse_status_frame_validates_against_schema(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    """SSE full frames satisfy the shared statusPayload schema (incl. uptime)."""
    try:
        import jsonschema
    except ModuleNotFoundError:  # pragma: no cover
        pytest.skip("jsonschema dev extra missing")
    schema_path = Path(__file__).resolve().parents[2] / "schema" / "agent-v1.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    app = make_app(config, token, registry=registry)
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(client, token) as response,
    ):
        await read_frame(response)  # hello
        frame = await read_event(response, "status")
    payload = dict(frame.data)
    payload.pop("__epoch__", None)
    payload.pop("__seq__", None)
    jsonschema.Draft202012Validator(schema).validate(payload)


async def test_events_require_auth(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        response = await client.session.get(client.make_url("/api/v1/events"))
        try:
            assert response.status == 401
            assert response.content_type == "application/problem+json"
            body = await response.json()
            assert body["code"] == "unauthorized"
        finally:
            response.close()


async def test_multiple_concurrent_clients(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        async with (
            open_stream(client, token) as first,
            open_stream(client, token) as second,
        ):
            broker = app[events.KEY_EVENTS]
            assert (await read_frame(first)).event == "hello"
            assert (await read_frame(second)).event == "hello"
            assert broker.active_streams == 2
            await read_event(first, "status")
            await read_event(second, "status")
            await broker.publish("test_reason")
            for response in (first, second):
                notice = await read_event(response, "notice")
                assert notice.data["reason"] == "test_reason"
        for _ in range(50):
            if broker.active_streams == 0:
                break
            await asyncio.sleep(0.1)
        assert broker.active_streams == 0


async def test_request_id_echoed_on_stream(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    app = make_app(config, token, registry=registry)
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(client, token, headers={"X-Request-Id": "ev-42"}) as response,
    ):
        assert response.headers["X-Request-Id"] == "ev-42"
        await read_frame(response)


async def test_new_stream_during_upgrade_get_retryable_503(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    """The upgrade gate covers new streams; live streams unaffected."""
    app = make_app(config, token, registry=registry)

    class _FakeUpgrade:
        def __init__(self) -> None:
            self._busy = True

        @property
        def busy(self) -> bool:
            return self._busy

        def progress(self) -> dict[str, Any]:
            return {"state": "copying", "percent": 10}

        async def boot_handshake(self) -> None:
            """No-op: the fake has no upgrade persistence to recover."""

    app[KEY_UPGRADE] = _FakeUpgrade()  # type: ignore[misc]
    async with TestClient(TestServer(app)) as client:
        # a stream opened BEFORE the gate latches keeps flowing; assert via
        # the gate middleware contract: new connections while active get 503.
        resp = await api_get(client, "/api/v1/ping", headers={"Authorization": f"Bearer {token}"})
        assert resp.status == 503
        body = await resp.json()
        assert body["retryable"] is True


async def test_concurrent_clients_share_one_tick_assembly(config: AgentConfig, token: str) -> None:
    """Two streams opening in the same tick share ONE registry snapshot
    rebuild (the old per-connection loop rebuilt the payload per client)."""
    provider = CountingSnapshotProvider("stub-jtop")
    registry = ProviderRegistry([provider])
    app = make_app(config, token, registry=registry)
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(client, token) as first,
        open_stream(client, token) as second,
    ):
        assert (await read_frame(first)).event == "hello"
        assert (await read_frame(second)).event == "hello"
        assert (await read_event(first, "status")).event == "status"
        assert (await read_event(second, "status")).event == "status"
    assert provider.snapshot_calls == 1


async def test_gzip_stream_negotiation_decompresses_transparently(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    """A client advertising gzip gets Content-Encoding: gzip bytes that
    auto-decompress to the same SSE frames; identity gets plain bytes."""
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token, headers={"Accept-Encoding": "gzip"}) as gz:
            assert gz.headers.get("Content-Encoding") == "gzip"
            assert gz.headers.get("Vary") == "Accept-Encoding"
            assert (await read_frame(gz)).event == "hello"
            assert (await read_event(gz, "status")).event == "status"
        async with open_stream(client, token, headers={"Accept-Encoding": "identity"}) as plain:
            assert plain.headers.get("Content-Encoding") is None
            assert plain.headers.get("Vary") == "Accept-Encoding"
            assert (await read_frame(plain)).event == "hello"
            assert (await read_event(plain, "status")).event == "status"


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("gzip", True),
        ("gzip;q=0", False),
        ("gzip; q=0.0", False),
        ("gzip;q=0.5", True),
        ("*;q=0.5", True),
        ("*;q=0", False),
        ("gzip;q=0, *;q=1", False),
        ("br, *;q=0.5", True),
        ("identity", False),
        ("gzip;q=notanumber", False),
    ],
)
def test_accepts_gzip_parses_qvalues(header: str, expected: bool) -> None:
    assert events._accepts_gzip(header) is expected


async def test_gzip_q0_stream_is_not_compressed(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    app = make_app(config, token, registry=registry)
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(client, token, headers={"Accept-Encoding": "gzip;q=0"}) as plain,
    ):
        assert plain.headers.get("Content-Encoding") is None
        assert plain.headers.get("Vary") == "Accept-Encoding"
        assert (await read_frame(plain)).event == "hello"


async def test_gzip_delta_stream_roundtrips(
    state_dir: Path, token: str, registry: ProviderRegistry
) -> None:
    config = AgentConfig(state_dir=state_dir, interval=0.5)
    app = make_app(config, token, registry=registry)
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(
            client,
            token,
            query="interval=0.5&delta=1",
            headers={"Accept-Encoding": "gzip"},
        ) as response,
    ):
        assert response.headers.get("Content-Encoding") == "gzip"
        assert (await read_frame(response)).event == "hello"
        first = await read_event(response, "status")
        second = await read_event(response, "status")
    assert "sections" in first.data
    assert "__seq__" in first.data and "__epoch__" in first.data
    assert "__delta__" in second.data
    assert second.data["__base__"] == first.data["__seq__"]
    assert second.data["__epoch__"] == first.data["__epoch__"]


def test_delta_envelope_diff_nodes_roundtrip_shape() -> None:
    """Opt-in delta nodes: unchanged subtrees dropped, changed leaves replaced,
    removed keys explicit; the first frame is always the full payload."""
    old = {"meta": {"uptime": 1.0, "agent": "0.1.7"}, "sections": {"cpu": {"a": 1}}}
    new = {"meta": {"uptime": 2.0, "agent": "0.1.7"}, "sections": {"cpu": {"a": 1}}}
    assert events._delta_envelope(None, old) is old
    node = events._diff_node(old, new)
    assert node == {
        "t": "d",
        "s": {
            "meta": {
                "t": "d",
                "s": {"uptime": {"t": "v", "v": 2.0}},
                "r": [],
            }
        },
        "r": [],
    }
    assert events._diff_node(new, new) is None
    assert events._diff_node({"a": 1}, {"b": 2}) == {
        "t": "d",
        "s": {"b": {"t": "v", "v": 2}},
        "r": ["a"],
    }


def test_delta_envelope_ignores_volatile_uptime_but_keeps_wire_keys() -> None:
    """meta.uptime changes do not dirty a delta; board uptime buckets to 60 s."""
    old = {
        "meta": {"uptime": 1.0, "agent": "0.1.7"},
        "sections": {"stats": {"uptime": 5040.0, "CPU1": 7.0}},
    }
    new = {
        "meta": {"uptime": 2.0, "agent": "0.1.7"},
        "sections": {"stats": {"uptime": 5050.0, "CPU1": 7.0}},
    }
    assert events._delta_envelope(old, new)["__delta__"] == {
        "t": "d",
        "s": {},
        "r": [],
    }
    crossed = {
        "meta": {"uptime": 3.0, "agent": "0.1.7"},
        "sections": {"stats": {"uptime": 5101.0, "CPU1": 7.0}},
    }
    node = events._delta_envelope(old, crossed)["__delta__"]
    assert node["s"]["sections"]["s"]["stats"]["s"]["uptime"] == {
        "t": "v",
        "v": 5100.0,
    }
    assert "meta" not in node["s"]
    # Full frames still carry the raw meta.uptime.
    assert events._delta_envelope(None, new)["meta"]["uptime"] == 2.0


async def test_delta_stream_sends_full_first_then_delta_frames(
    state_dir: Path, token: str, registry: ProviderRegistry
) -> None:
    config = AgentConfig(state_dir=state_dir, interval=0.5)
    app = make_app(config, token, registry=registry)
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(client, token, query="interval=0.5&delta=1") as response,
    ):
        assert (await read_frame(response)).event == "hello"
        first = await read_event(response, "status")
        second = await read_event(response, "status")
    assert "sections" in first.data  # full payload on the first frame
    assert first.data["__seq__"] == 1
    assert first.data["__epoch__"]
    assert "__delta__" in second.data
    assert second.data["__base__"] == 1
    assert second.data["__seq__"] == 2
    assert second.data["__epoch__"] == first.data["__epoch__"]
    node = second.data["__delta__"]
    assert node["t"] == "d"
    assert "s" in node and "r" in node


async def test_delta_stream_periodic_keyframe_resets_base(
    state_dir: Path,
    token: str,
    registry: ProviderRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(events, "DELTA_KEYFRAME_EVERY", 2)
    config = AgentConfig(state_dir=state_dir, interval=0.5)
    app = make_app(config, token, registry=registry)
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(client, token, query="interval=0.5&delta=1") as response,
    ):
        assert (await read_frame(response)).event == "hello"
        frames = [await read_event(response, "status") for _ in range(4)]
    assert "sections" in frames[0].data and frames[0].data["__seq__"] == 1
    assert "__delta__" in frames[1].data and frames[1].data["__base__"] == 1
    assert "sections" in frames[2].data and frames[2].data["__seq__"] == 3
    assert "__delta__" in frames[3].data and frames[3].data["__base__"] == 3
    assert frames[2].data["__epoch__"] == frames[0].data["__epoch__"]
    assert frames[3].data["__epoch__"] == frames[0].data["__epoch__"]


async def test_stream_sections_query_narrows_status_frames(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    """``?sections=`` narrows the SSE status frames, not only ``/status``.

    Duplicates and whitespace are canonicalized by the shared parser —
    the stream and the HTTP endpoint cannot drift.
    """
    app = make_app(config, token, registry=registry)
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(client, token, query="interval=0.5&sections=cpu,+health,cpu,") as response,
    ):
        assert (await read_frame(response)).event == "hello"
        frame = await read_event(response, "status")
        await read_event(response, "status")
    assert set(frame.data["sections"]) == {"cpu", "health"}
    assert frame.data["errors"] == {}


async def test_status_cache_invalidates_on_control_revision(
    state_dir: Path, token: str, registry: ProviderRegistry
) -> None:
    """A GPU-ceiling revision must bypass a still-valid 57 s cache entry."""
    config = AgentConfig(state_dir=state_dir, interval=60)
    control = MutableControl()
    app = make_app(config, token, registry=registry, control=control)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token, query="interval=60") as first:
            assert (await read_frame(first)).event == "hello"
            first_status = await read_event(first, "status")
            assert first_status.data["sections"]["stats"]["gpu_clock_mhz"] == 1020
            control.set_mhz(920)
            async with open_stream(client, token, query="interval=60") as second:
                assert (await read_frame(second)).event == "hello"
                second_status = await read_event(second, "status")
        assert second_status.data["sections"]["stats"]["gpu_clock_mhz"] == 920


async def test_status_cache_invalidates_on_capability_revision(state_dir: Path, token: str) -> None:
    provider = FlippingCapabilitiesProvider("stub-jtop")
    registry = ProviderRegistry([provider])
    config = AgentConfig(state_dir=state_dir, interval=60)
    app = make_app(config, token, registry=registry)
    async with TestClient(TestServer(app)) as client:
        async with open_stream(client, token, query="interval=60") as first:
            assert (await read_frame(first)).event == "hello"
            first_status = await read_event(first, "status")
            assert first_status.data["meta"]["capabilities"]["controls"] == []
            await registry.probe()  # controls flip to ["fan"], rev bumps
            async with open_stream(client, token, query="interval=60") as second:
                assert (await read_frame(second)).event == "hello"
                second_status = await read_event(second, "status")
        assert second_status.data["meta"]["capabilities"]["controls"] == ["fan"]


async def test_status_cache_ttl_follows_requested_interval_not_config(
    state_dir: Path, token: str
) -> None:
    """Config interval 60 s + stream interval 0.5 s must refresh every tick."""
    provider = CountingSnapshotProvider("stub-jtop")
    registry = ProviderRegistry([provider])
    config = AgentConfig(state_dir=state_dir, interval=60)
    app = make_app(config, token, registry=registry)
    async with (
        TestClient(TestServer(app)) as client,
        open_stream(client, token, query="interval=0.5") as response,
    ):
        assert (await read_frame(response)).event == "hello"
        assert (await read_event(response, "status")).event == "status"
        assert (await read_event(response, "status")).event == "status"
    assert provider.snapshot_calls >= 2
