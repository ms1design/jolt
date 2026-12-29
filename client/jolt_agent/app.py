# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""aiohttp application factory: auth / request-id / error-envelope middlewares,
v1 read routes (ping, identity, status, events SSE stream), structured logging,
dev runner.

All errors are problem+json ``{code, message, retryable}``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import sys
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any

from aiohttp import web

from jolt_agent import __version__
from jolt_agent.auth import (
    TOKEN_FILENAME,
    ensure_token_file,
    load_token,
    load_tokens,
    tokens_match_any,
)
from jolt_agent.config import AgentConfig
from jolt_agent.control import (
    KEY_CONTROL,
    ControlService,
    FanRungProvider,
    register_control_routes,
)
from jolt_agent.device_id import resolve_device_id
from jolt_agent.events import (
    KEY_EVENTS,
    NOTICE_IDENTITY,
    NOTICE_SERVICES,
    REQUEST_ID_KEY,
    EventBroker,
    parse_sections,
    register_events_routes,
)
from jolt_agent.identity import IdentityResolver, fallback_identity
from jolt_agent.mdns import mdns_health
from jolt_agent.problem import problem_response
from jolt_agent.providers import ProviderRegistry, default_registry
from jolt_agent.services.metrics import MetricsScraper
from jolt_agent.services.probe import (
    KEY_SERVICES,
    ServicesProber,
    register_services_routes,
)
from jolt_agent.upgrade import (
    KEY_UPGRADE,
    PHASE_OK,
    PHASE_ROLLBACK_COMPLETE,
    UpgradeManager,
    register_upgrade_routes,
    upgrade_gate_middleware,
)

API_PREFIX = "/api/v1"
REQUEST_ID_HEADER = "X-Request-Id"

#: Identity/capabilities re-resolution cadence (rev contract): a
#: resolve-once identity permanently pins a degraded boot state
#: (slow jtop start) and leaves the rev -> SSE ``notice`` path inert.
IDENTITY_REFRESH_INTERVAL = 60.0

LOGGER = logging.getLogger("jolt_agent.app")


class TokensProvider:
    """Resolves the accepted bearer tokens; callable so the middleware can
    re-resolve per request — an out-of-process ``token --rotate`` takes effect
    live (rotation grace)."""

    def __init__(self, resolve: Callable[[], list[str]]) -> None:
        self._resolve = resolve

    def __call__(self) -> list[str]:
        return self._resolve()


KEY_TOKENS = web.AppKey("jolt_tokens", TokensProvider)
KEY_CONFIG = web.AppKey("jolt_config", AgentConfig)
KEY_REGISTRY = web.AppKey("jolt_registry", ProviderRegistry)
KEY_IDENTITY = web.AppKey("jolt_identity", IdentityResolver)
KEY_FALLBACK_IDENTITY: web.AppKey[dict[str, Any]] = web.AppKey("jolt_fallback_identity", dict)
KEY_STARTED = web.AppKey("jolt_started", float)
KEY_REFRESH_INTERVAL = web.AppKey("jolt_refresh_interval", float)
KEY_REFRESH_TASK = web.AppKey("jolt_refresh_task", asyncio.Task[None])
KEY_BOOT_TASK = web.AppKey("jolt_boot_task", asyncio.Task[None])
KEY_GPU_CLOCK_BOOT_TASK = web.AppKey("jolt_gpu_clock_boot_task", asyncio.Task[None])

# logging.LogRecord bookkeeping attributes — everything else on a record is
# an ``extra={}`` field and belongs in the JSON entry.
_STD_RECORD_ATTRS = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
        "message",
        "asctime",
    }
)


@web.middleware
async def request_id_middleware(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    """Accept (or generate) a request id and echo it on every response."""
    request_id = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex
    request[REQUEST_ID_KEY] = request_id
    response = await handler(request)
    response.headers[REQUEST_ID_HEADER] = request_id
    return response


@web.middleware
async def error_middleware(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    """Convert any escaping exception into a problem+json envelope — never a 500."""
    try:
        return await handler(request)
    except web.HTTPException as exc:
        reason = str(exc.reason) or "request failed"
        return problem_response(
            exc.status,
            _error_code(exc.status),
            reason,
            retryable=exc.status >= 500,
        )
    except Exception:
        LOGGER.exception("unhandled error on %s %s", request.method, request.path)
        return problem_response(500, "internal_error", "internal agent error", retryable=True)


@web.middleware
async def auth_middleware(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    """Bearer-token gate for every ``/api/v1`` route (ping included — no
    user enumeration without a token).

    Tokens are re-resolved per request through the injectable provider
    (default: ``load_tokens``), so a rotation performed out-of-process
    (``jolt-agent token --rotate``) takes effect live: the old token keeps
    working for the grace window, the new one immediately (the
    grace helpers).
    """
    if request.path.startswith(f"{API_PREFIX}/") or request.path == API_PREFIX:
        presented = _bearer_token(request)
        tokens = await asyncio.to_thread(request.app[KEY_TOKENS])
        if presented is None or not tokens_match_any(presented, tokens):
            return problem_response(
                401, "unauthorized", "missing or invalid bearer token", retryable=False
            )
    return await handler(request)


def _bearer_token(request: web.Request) -> str | None:
    """Extract the presented bearer token, or None when malformed."""
    header = request.headers.get("Authorization", "")
    scheme, _, presented = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    token = presented.strip()
    return token or None


def _error_code(status: int) -> str:
    return {
        400: "bad_request",
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        405: "method_not_allowed",
        409: "state_conflict",
        503: "service_unavailable",
    }.get(status, "http_error")


async def _fallback_identity_for(app: web.Application) -> dict[str, Any]:
    """Cached serving fallback identity for a broken resolver.

    A transient device-id resolution failure is not cached, so the next call
    retries the chain instead of pinning the synthetic host-derived id.
    """
    cache: dict[str, Any] = app[KEY_FALLBACK_IDENTITY]
    cached = cache.get("cached")
    if cached is not None:
        return dict(cached)
    config = app[KEY_CONFIG]
    try:
        resolved = await asyncio.to_thread(resolve_device_id, config.state_dir)
    except Exception:
        LOGGER.warning("fallback device-id resolution failed", exc_info=True)
        return fallback_identity()
    identity = fallback_identity(device_id=resolved.value)
    cache["cached"] = identity
    return dict(identity)


async def _safe_identity(app: web.Application) -> dict[str, Any]:
    """Resolved identity, or a logged fallback — handlers never crash."""
    try:
        return await app[KEY_IDENTITY].get()
    except Exception:
        LOGGER.warning("identity unavailable; serving fallback identity", exc_info=True)
        return await _fallback_identity_for(app)


async def _handle_ping(request: web.Request) -> web.Response:
    identity = await _safe_identity(request.app)
    return web.json_response({"ok": True, "agent": __version__, "device_id": identity["device_id"]})


async def _handle_identity(request: web.Request) -> web.Response:
    resolver = request.app[KEY_IDENTITY]
    identity = await _safe_identity(request.app)
    payload = dict(identity)
    payload["rev"] = resolver.rev  # bump ⇒ clients re-read capabilities
    payload["capabilities"] = request.app[KEY_REGISTRY].capabilities
    return web.json_response(payload)


def _diagnostics(app: web.Application) -> dict[str, Any]:
    """The operator-visible health surface.

    ``mdns`` is the advertisement-backend health the process already tracks
    (``mdns.mdns_health`` — previously written but never read); ``token_mode``
    is the bearer token file's permission octal (``"missing"`` when absent).
    ``jolt-agent doctor`` prints the same facts out-of-process. Additive
    only: the required ``meta``/``sections``/``errors`` keys are untouched and
    both consumers (HA parser, v1 schema) tolerate the addition.
    """
    token_path = app[KEY_CONFIG].state_dir / TOKEN_FILENAME
    try:
        token_mode = f"{token_path.stat().st_mode & 0o777:04o}"
    except OSError:
        token_mode = "missing"
    return {"mdns": mdns_health(), "token_mode": token_mode}


async def build_status_payload(
    app: web.Application,
    sections: Sequence[str],
) -> dict[str, Any]:
    """Assemble one full status payload — the single source of truth.

    Served verbatim by ``GET /api/v1/status`` and by every SSE ``status``
    frame (one extraction path; ``meta.uptime`` stays in both so the shared
    schema and older clients accept SSE frames).
    """
    registry = app[KEY_REGISTRY]
    identity = await _safe_identity(app)
    config = app[KEY_CONFIG]
    data, errors = await registry.snapshot(sections)
    # The GPU ceiling rides the stats section next to the nvpmodel mirror
    # ("nvp model"): the integration's pending-confirm compares the served
    # value against its pending target (int = ceiling, null = at default).
    # Copied, never mutated: a stub provider serves its snapshot constant.
    stats = data.get("stats")
    if isinstance(stats, dict):
        data["stats"] = {**stats, "gpu_clock_mhz": await app[KEY_CONTROL].gpu_clock_mhz()}
    meta: dict[str, Any] = {
        "agent": __version__,
        "device_id": identity["device_id"],
        "interval": config.interval,
        "capabilities": registry.capabilities,
    }
    meta["uptime"] = round(time.monotonic() - app[KEY_STARTED], 3)
    return {
        "meta": meta,
        "sections": data,
        "errors": errors,
        "diagnostics": _diagnostics(app),
    }


async def _handle_status(request: web.Request) -> web.Response:
    sections = parse_sections(request.query.get("sections"))
    return web.json_response(await build_status_payload(request.app, sections))


async def _on_startup(app: web.Application) -> None:
    registry = app[KEY_REGISTRY]
    try:
        await registry.probe()
    except Exception:
        LOGGER.warning("initial provider probe failed", exc_info=True)
    try:
        await app[KEY_IDENTITY].refresh()
    except Exception:
        LOGGER.warning("initial identity refresh failed; serving fallback identity", exc_info=True)
        await _fallback_identity_for(app)
    LOGGER.info("agent started", extra={"version": __version__})


def _default_identity(registry: ProviderRegistry, state_dir: Path) -> IdentityResolver:
    """IdentityResolver wired to the shared device-id chain.

    ``device_id`` delegates to the very same ``resolve_device_id`` chain the
    mDNS announcement (and therefore the integration's ``unique_id``) uses —
    one host, one identity, no dual-chain divergence on DGX Spark or a
    degraded jtop boot.
    """
    return IdentityResolver(registry, device_id_resolver=partial(resolve_device_id, state_dir))


def _fan_rung_of(registry: ProviderRegistry) -> FanRungProvider | None:
    """The first chain provider that can command fans (QA follow-up rung a).

    ``JTopyProvider`` implements the protocol structurally (its client
    queues fan commands to the host-side root jtop service); a registry
    without one (stub/spark-only chains) simply leaves the rung unregistered
    — the local systemd ladder stays the only path.
    """
    for provider in registry.chain:
        if isinstance(provider, FanRungProvider):
            return provider
    return None


async def _identity_refresh_loop(app: web.Application, interval: float) -> None:
    """Periodic capabilities re-probe + identity re-resolution.

    Each tick re-runs ``registry.probe()`` and ``IdentityResolver.refresh()``;
    ``rev`` bumps only on change and the event stream turns that into the
    ``notice`` the integration acts on — a slow jtop start therefore
    recovers in-process instead of pinning a degraded identity forever. A
    failing tick is logged and skipped: the loop outlives any bad resolution.
    """
    registry = app[KEY_REGISTRY]
    resolver = app[KEY_IDENTITY]
    while True:
        await asyncio.sleep(interval)
        try:
            await registry.probe()
            await resolver.refresh()
        except Exception:
            LOGGER.warning("identity re-resolve tick failed", exc_info=True)


async def _start_identity_refresh(app: web.Application) -> None:
    """Spawn the re-resolution task; a non-positive interval disables it."""
    interval = app[KEY_REFRESH_INTERVAL]
    if interval > 0:
        app[KEY_REFRESH_TASK] = asyncio.create_task(_identity_refresh_loop(app, interval))


async def _stop_identity_refresh(app: web.Application) -> None:
    task = app.get(KEY_REFRESH_TASK)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _start_boot_apply(app: web.Application) -> None:
    """Apply the persisted boot states: jetson_clocks flag + GPU ceiling.

    Best-effort and off the startup path: each task applies its own state,
    logs failures, and is cancelled with the app. The two are independent
    on purpose — the jc task waits out its ``applies_after_s`` window
    while the ceiling applies immediately; a late jc start is corrected by
    the gpu_clock re-assert inside the jc apply path.
    """

    async def _apply() -> None:
        await app[KEY_CONTROL].apply_jetson_clocks_boot()

    async def _apply_gpu_clock() -> None:
        await app[KEY_CONTROL].apply_gpu_clock_boot()

    app[KEY_BOOT_TASK] = asyncio.create_task(_apply())
    app[KEY_GPU_CLOCK_BOOT_TASK] = asyncio.create_task(_apply_gpu_clock())


async def _stop_boot_apply(app: web.Application) -> None:
    for key in (KEY_BOOT_TASK, KEY_GPU_CLOCK_BOOT_TASK):
        task = app.get(key)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _start_services_probe(app: web.Application) -> None:
    """Lifecycle: start the services prober (its ``auto_start`` flag)."""
    await app[KEY_SERVICES].start()


async def _stop_services_probe(app: web.Application) -> None:
    """Lifecycle: stop the services prober."""
    await app[KEY_SERVICES].stop()


async def _upgrade_boot_handshake(app: web.Application) -> None:
    """Verify (or roll back) a pending upgrade across the restart.

    Post-upgrade boot: the integration's cached identity is stale, and NO
    stream can be live while startup runs (aiohttp accepts connections only
    after on_startup) — so the notice is ARMED for the first stream that
    connects instead of published into the void. ``rev`` restarts at 1 in
    the new process, so the stream's rev-change detection can never observe
    the restart itself; this armed notice is the signal that survives it.
    """
    outcome = await app[KEY_UPGRADE].boot_handshake()
    if outcome in (PHASE_OK, PHASE_ROLLBACK_COMPLETE):
        broker: EventBroker = app[KEY_EVENTS]
        broker.arm_notice(NOTICE_IDENTITY)
        LOGGER.info(
            "upgrade handshake complete; identity notice armed",
            extra={"phase": outcome},
        )


@dataclass(frozen=True, slots=True)
class _Services:
    """The resolved dependency set: injected instances or production ones.

    ``create_app``'s composition step — every attribute is exactly what the
    caller passed or the default the constructor would have built, so the
    wiring below never re-derives a default.
    """

    registry: ProviderRegistry
    identity: IdentityResolver
    tokens: TokensProvider
    control: ControlService
    prober: ServicesProber
    upgrade: UpgradeManager


def _resolve_services(
    config: AgentConfig,
    *,
    registry: ProviderRegistry | None,
    identity: IdentityResolver | None,
    control: ControlService | None,
    prober: ServicesProber | None,
    upgrade: UpgradeManager | None,
    tokens_provider: Callable[[], list[str]] | None,
) -> _Services:
    """Fill the injectable seams with their production defaults."""
    registry = (
        registry
        if registry is not None
        else default_registry(
            interval=config.interval,
            include_processes=bool(getattr(config, "include_processes", False)),
        )
    )
    identity = identity if identity is not None else _default_identity(registry, config.state_dir)
    resolve_tokens: Callable[[], list[str]] = (
        tokens_provider if tokens_provider is not None else (lambda: load_tokens(config.state_dir))
    )
    return _Services(
        registry=registry,
        identity=identity,
        tokens=TokensProvider(resolve_tokens),
        control=control
        if control is not None
        else ControlService(
            registry=registry,
            state_dir=config.state_dir,
            fan_rung=_fan_rung_of(registry),
        ),
        # default-on counter scrape
        prober=prober if prober is not None else ServicesProber(metrics=MetricsScraper()),
        upgrade=upgrade if upgrade is not None else UpgradeManager(state_dir=config.state_dir),
    )


class _StatusCache:
    """TTL + epoch-aware single-flight cache for SSE status payloads.

    Keys include the requested section list, the requested interval and the
    current state epoch (capability / identity / GPU-ceiling revisions), so
    a client's faster cadence or a control change can never be served a
    stale cached payload. Concurrent builders for the same key share one
    task; different keys never wait on each other.
    """

    def __init__(
        self,
        config_interval: float,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config_interval = float(config_interval)
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._entries: dict[
            tuple[tuple[str, ...], float, tuple[int, int, int]],
            tuple[float, float, dict[str, Any]],
        ] = {}
        self._inflight: dict[
            tuple[tuple[str, ...], float, tuple[int, int, int]],
            asyncio.Task[dict[str, Any]],
        ] = {}

    def _ttl(self, interval: float) -> float:
        return max(0.05, min(self._config_interval, float(interval)) * 0.95)

    def _prune(self, now: float) -> None:
        for key, (built_at, ttl, _payload) in list(self._entries.items()):
            if now - built_at >= ttl:
                self._entries.pop(key, None)

    async def get(
        self,
        sections: Sequence[str],
        interval: float,
        epoch: tuple[int, int, int],
        build: Callable[[Sequence[str]], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        key = (tuple(sections), float(interval), epoch)
        now = self._clock()
        self._prune(now)
        cached = self._entries.get(key)
        if cached is not None and now - cached[0] < cached[1]:
            return cached[2]
        task = self._inflight.get(key)
        if task is None or task.done():
            ttl = self._ttl(interval)

            async def _router() -> dict[str, Any]:
                try:
                    payload = await build(sections)
                    self._entries[key] = (self._clock(), ttl, payload)
                    return payload
                finally:
                    if self._inflight.get(key) is asyncio.current_task():
                        self._inflight.pop(key, None)

            task = asyncio.create_task(_router(), name="jolt-status-build")
            self._inflight[key] = task
        return await asyncio.shield(task)


def _wire_events(app: web.Application, deps: _Services) -> None:
    """The SSE event stream: broker, routes and the services-change hook.

    The broker fans notices out to the live streams; the frame payload
    reuses the /status assembly verbatim.
    """
    broker = EventBroker()
    app[KEY_EVENTS] = broker

    # One shared assembly per (sections, requested interval, state epoch):
    # concurrent SSE clients asking for the same stream share a single
    # registry snapshot (and provider read) instead of each one re-reading
    # the device in its own connection loop. Per-key single-flight tasks keep
    # unrelated section sets from blocking each other on a slow read; an
    # epoch change (capabilities / identity / GPU ceiling revision)
    # invalidates the cache immediately.
    status_cache = _StatusCache(float(app[KEY_CONFIG].interval))

    def _status_epoch() -> tuple[int, int, int]:
        return (
            int(getattr(app[KEY_REGISTRY], "capabilities_rev", 0)),
            int(getattr(app[KEY_IDENTITY], "rev", 0)),
            int(getattr(app[KEY_CONTROL], "gpu_clock_rev", 0)),
        )

    async def _events_status(sections: Sequence[str], interval: float) -> dict[str, Any]:
        async def _build(selected: Sequence[str]) -> dict[str, Any]:
            return await build_status_payload(app, selected)

        return await status_cache.get(sections, interval, _status_epoch(), _build)

    register_events_routes(
        app,
        broker=broker,
        status_payload=_events_status,
        registry=deps.registry,
        identity=deps.identity,
        identity_reader=partial(_safe_identity, app),
        default_interval=app[KEY_CONFIG].interval,
    )

    # The services-change hook ⇒ SSE ``notice`` (the integration
    # re-reads /identity+/services). Chain, never replace: an injected
    # prober may already carry its own hook.
    previous_services_hook = deps.prober.on_services_change

    async def _services_notice(summary: dict[str, Any]) -> None:
        await broker.publish(NOTICE_SERVICES)
        if previous_services_hook is not None:
            await previous_services_hook(summary)

    deps.prober.on_services_change = _services_notice


def _register_routes(app: web.Application) -> None:
    """The JSON API: the three inline GETs plus the route modules."""
    app.router.add_get(f"{API_PREFIX}/ping", _handle_ping)
    app.router.add_get(f"{API_PREFIX}/identity", _handle_identity)
    app.router.add_get(f"{API_PREFIX}/status", _handle_status)
    register_control_routes(app)
    register_services_routes(app)
    register_upgrade_routes(app)


def _wire_lifecycle(app: web.Application, deps: _Services) -> None:
    """Startup/cleanup hooks, in the exact order the app depends on."""
    if deps.prober.auto_start:
        app.on_startup.append(_start_services_probe)
        app.on_cleanup.append(_stop_services_probe)
    app.on_startup.append(_on_startup)
    # Re-resolution + boot persistence hook the lifecycle AFTER the first
    # resolve/probe: the tick loop must not race the startup resolution.
    app.on_startup.append(_start_identity_refresh)
    app.on_startup.append(_start_boot_apply)
    # Last on purpose: the handshake verifies the release that just booted.
    app.on_startup.append(_upgrade_boot_handshake)
    app.on_cleanup.append(_stop_boot_apply)
    app.on_cleanup.append(_stop_identity_refresh)


def create_app(
    config: AgentConfig,
    registry: ProviderRegistry | None = None,
    identity: IdentityResolver | None = None,
    control: ControlService | None = None,
    services: ServicesProber | None = None,
    upgrade: UpgradeManager | None = None,
    tokens_provider: Callable[[], list[str]] | None = None,
    identity_refresh_interval: float = IDENTITY_REFRESH_INTERVAL,
) -> web.Application:
    """Build the jolt-agent web application.

    Middleware order matters: request-id outermost (so even 401s carry the
    echo), then the error envelope, then auth, then the upgrade gate (503
    ``upgrading`` while a staged upgrade runs). ``control`` is
    injectable for tests (fake executor); by default the real subprocess
    executor serves. ``services`` is the inference probe engine; the
    default instance never scans until ``start`` is called (its ``auto_start``
    flag hooks the app lifecycle). ``upgrade`` is the self-upgrade manager
    (default: real seams over ``config.state_dir``) — its boot
    handshake runs last on startup, verifying or rolling back a pending
    upgrade across the restart. ``tokens_provider`` resolves the accepted
    bearer tokens per request (default: ``load_tokens`` — rotation grace is
    live). ``identity_refresh_interval`` sets the periodic identity
    re-resolution cadence (``<= 0`` disables the loop — tests
    inject a fast interval).
    """
    deps = _resolve_services(
        config,
        registry=registry,
        identity=identity,
        control=control,
        prober=services,
        upgrade=upgrade,
        tokens_provider=tokens_provider,
    )
    # Options persistence lives under the agent state dir (0600) so runtime
    # options survive a restart before HA reconnects/re-pushes them.
    deps.prober.set_state_dir(config.state_dir)

    app = web.Application(
        middlewares=[
            request_id_middleware,
            error_middleware,
            auth_middleware,
            upgrade_gate_middleware,
        ]
    )
    app[KEY_TOKENS] = deps.tokens
    app[KEY_CONFIG] = config
    app[KEY_REGISTRY] = deps.registry
    app[KEY_IDENTITY] = deps.identity
    app[KEY_FALLBACK_IDENTITY] = {}
    app[KEY_CONTROL] = deps.control
    app[KEY_SERVICES] = deps.prober
    app[KEY_UPGRADE] = deps.upgrade
    app[KEY_STARTED] = time.monotonic()
    app[KEY_REFRESH_INTERVAL] = identity_refresh_interval

    _wire_events(app, deps)
    _register_routes(app)
    _wire_lifecycle(app, deps)
    return app


class JsonFormatter(logging.Formatter):
    """Minimal structured formatter: one JSON object per log record."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        # Merge ``extra={}`` fields so contextual attrs (rev, host, port, ...)
        # survive; stdlib bookkeeping keys are skipped.
        for key, value in record.__dict__.items():
            if key not in entry and key not in _STD_RECORD_ATTRS:
                entry[key] = value
        return json.dumps(entry, default=str)


def configure_logging() -> None:
    """Attach the JSON handler to the ``jolt_agent`` logger (idempotent)."""
    logger = logging.getLogger("jolt_agent")
    if logger.handlers:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


@asynccontextmanager
async def serve_agent(
    config: AgentConfig, services: ServicesProber | None = None
) -> AsyncIterator[web.TCPSite]:
    """Start the HTTP server for ``config`` and yield the running site.

    Used by ``run_agent`` (signals) and by the test-suite-style runners; the
    site is torn down on context exit (graceful shutdown). ``services`` is the
    production inference prober (wiring: ``cli._serve`` constructs an
    ``auto_start`` instance; the app lifecycle owns its stop).
    """
    configure_logging()
    registry = default_registry(
        interval=config.interval,
        include_processes=bool(getattr(config, "include_processes", False)),
    )
    identity = _default_identity(registry, config.state_dir)
    app = create_app(config, registry=registry, identity=identity, services=services)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, config.host, config.port)
    await site.start()
    try:
        yield site
    finally:
        await runner.cleanup()


async def run_agent(
    config: AgentConfig,
    *,
    dev: bool = False,
    services: ServicesProber | None = None,
    on_serving: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Serve until SIGINT/SIGTERM; ``dev`` runs without systemd and prints
    the generated token for manual testing.

    ``on_serving`` runs once the HTTP listener is live (after app startup and
    socket bind): mDNS is announced from there so discovery probes never race
    a not-yet-listening API.
    """
    configure_logging()
    if dev:
        token = load_token(config.state_dir)
        print(f"jolt-agent dev token: {token}")
        ensure_token_file(config.state_dir)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Platforms without signal support (Windows) / non-main thread: no-op.
        with suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)

    async with serve_agent(config, services=services):
        LOGGER.info("serving", extra={"host": config.host, "port": config.port, "dev": dev})
        if on_serving is not None:
            await on_serving()
        await stop.wait()
        LOGGER.info("shutting down")
