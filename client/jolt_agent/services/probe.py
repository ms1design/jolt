# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Inference-server probe engine (+ typed error taxonomy).

Loopback-only detection of local inference servers:

- Scans ``127.0.0.1`` only (:data:`LOOPBACK_HOST`) — external interfaces are
  never probed.
- Candidate port set (:data:`DEFAULT_SCAN_TARGETS`). A port hit must be
  **fingerprint-confirmed** before a kind is claimed — port 8000 alone is
  ambiguous (vLLM, Triton and TensorRT-LLM serve all default to 8000), so
  the disambiguation probe paths per matrix decide.
- ``401``/``403`` = present-but-authed: the server is reported with
  ``auth_required=True`` and no models (no key storage here).
- Triton is the enumeration exception: models come from
  ``POST /v2/repository/index`` including not-loaded repositories (``state``).
- An open port whose fingerprints all miss is reported honestly as
  ``kind="unknown"`` with an empty model list (never guessed).
- Results are cached; ``/api/v1/services`` serves the last scan.
  Add/remove/model-change emit via the ``on_services_change`` async hook
  (the app wires it to the SSE notice pipe).
- A timing-out / oversized ``/metrics`` fingerprint (``timeout`` /
  ``too_large``) keeps the previous record kind for that port when exactly
  one prior server exists, so its carried metrics block survives; the
  outcome is recorded (:attr:`ServicesProber.scan_outcomes`) and warned.

Custom user probes (the options UI injects this shape via
``ServicesProber.apply_options`` / ``add_custom_probe``)::

    {"services": {"interval": 60, "metrics_interval": 5,
                  "litellm_key": "sk-…", "litellm_port": 4000,
                  "probes": [{"name": "jan", "port": 1337,
                              "path": "/v1/models"}],
                  "extra_ports": [6001, 9000]}}

``extra_ports`` are operator-added scan ports fingerprinted with
the FULL kind matrix (:data:`EXTRA_PORT_KINDS`) — additive over the default
matrix and over CLI probes (which ``probes`` replaces); each list is applied
independently so neither clobbers the other. A port already present in the
default matrix is widened to the full matrix (merged into one target, never
a duplicate record).

Payload shape::

    {"servers": [{"kind": str, "port": int, "version": str | None,
                  "auth_required": bool, "models": [{"id": str, ...}],
                  "api": "openai" | "kserve" | "unknown",
                  "metrics": {...} | absent}],
     "meta": {"interval": float, "last_scan": str | None, "changes": int,
              "metrics_interval": float}}

``metrics`` (counter-exposing engines — vLLM, tensorfold, llama.cpp with
``--metrics``, and custom probes classified by their ``/metrics`` prefix;
litellm stays out of the token accounting and is pure metadata now) rides
only on servers whose engine exposes token counters (see
:mod:`jolt_agent.services.metrics`); its absence means "no counters", never
zeros. The scrape rides a DEDICATED
loop at ``metrics_interval`` — decoupled from the slower fingerprint scan — and
``meta.metrics_interval`` carries that cadence. Alongside them ride the per-model
CACHED counters (the KV-cache reads the cloud pricing bills far cheaper).

Options (``apply_options`` / the POST route): ``interval`` (scan cadence,
clamped into the 5-3600 s agent band), ``metrics_interval`` (1-60 s,
clamped; bool/non-numeric/non-finite rejected like ``interval``),
``litellm_key`` (admin key — presence is the intent; an empty
string clears it) and ``litellm_port`` (an extra litellm-kind scan target).
The key rides as a Bearer header on authenticated retries after a 401/403
(the auth-gated ``/v1/models`` listing, litellm health/details routes and the
engine ``/metrics`` scrape). litellm stays metadata-only: the metrics loop
never scrapes its ``/metrics``.

Applied options are persisted agent-side at
``<state_dir>/services-options.json`` (mode 0600 — it carries the admin key)
so an agent restart/self-upgrade restores them before HA reconnects; HA also
idempotently re-pushes the full stored block on SSE ``hello``/``notice``.
Invalid options raise ``ValueError`` (HTTP 400) before any state mutation, so
a bad request can never corrupt the scan target set.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from jolt_agent.fsatomic import atomic_write_text
from jolt_agent.problem import problem_response
from jolt_agent.services.metrics import MetricsScraper
from jolt_agent.timeutil import now_iso

# HTTP constants. Mirrored locally on purpose (same reason as control.py):
# ``app.py`` imports this module, so importing back would be a cycle.
API_PREFIX = "/api/v1"

LOGGER = logging.getLogger("jolt_agent.services")

DEFAULT_SCAN_INTERVAL = 60.0
MIN_SCAN_INTERVAL = 5.0
MAX_SCAN_INTERVAL = 3600.0
DEFAULT_METRICS_INTERVAL = 5.0
MIN_METRICS_INTERVAL = 1.0
MAX_METRICS_INTERVAL = 60.0
PROBE_TIMEOUT = 1.0
# Dedicated budget for fingerprint ``/metrics`` reads (distinct from the
# 1 s health-probe budget); bodies stream up to a bounded size.
FINGERPRINT_METRICS_TIMEOUT = 5.0
FINGERPRINT_METRICS_CONNECT_TIMEOUT = 2.0
FINGERPRINT_METRICS_MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_PROBE_CONCURRENCY = 12
SERVICES_OPTIONS_FILENAME = "services-options.json"
_OPTIONS_FILE_MODE = 0o600
# Minimum interval between repeated warnings for the same scan timeout outcome.
_SCAN_OUTCOME_WARN_INTERVAL = 60.0

# Loopback bind check: the engine only ever builds IPv4 loopback URLs.
LOOPBACK_HOST = "127.0.0.1"
LOOPBACK_HOSTS: tuple[str, ...] = (LOOPBACK_HOST,)

OnServicesChange = Callable[[dict[str, Any]], Awaitable[None]]

_FpOutcome = Literal["absent", "miss", "authed", "matched", "timeout", "too_large"]

_LITELLM_LIVELINESS = "I'm alive!"
_METRIC_NAME = re.compile(r"^[A-Za-z_:][A-Za-z0-9_:]*$")


def clamp_scan_interval(value: float) -> float:
    """Clamp a requested scan interval into the services band."""
    return max(MIN_SCAN_INTERVAL, min(MAX_SCAN_INTERVAL, float(value)))


def clamp_metrics_interval(value: float) -> float:
    """Clamp a requested metrics cadence into the clamp band (1-60 s)."""
    return max(MIN_METRICS_INTERVAL, min(MAX_METRICS_INTERVAL, float(value)))


def validate_probe_port(value: object, *, what: str = "probe port") -> int:
    """Validate one TCP port: int (bool excluded), range 1-65535."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} must be an integer (bool is not a port)")
    if not 1 <= value <= 65535:
        raise ValueError(f"{what} must be between 1 and 65535")
    return value


def validate_probe_path(value: object) -> str:
    """Validate a probe path: non-empty URL path starting with '/'."""
    if not isinstance(value, str) or not value:
        raise ValueError("probe path must be a non-empty string starting with '/'")
    if not value.startswith("/"):
        raise ValueError(f"probe path {value!r} must start with '/'")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"probe path {value!r} contains whitespace or control characters")
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or parts.query or parts.fragment:
        raise ValueError(f"probe path {value!r} is not a valid URL path")
    return value


@dataclass(frozen=True)
class ScanTarget:
    """One candidate port and the kinds that may listen on it (matrix order
    decides disambiguation priority)."""

    port: int
    kinds: tuple[str, ...]


# Matrix ORDER is the disambiguation contract: on a port where several
# fingerprints match, the FIRST kind in the tuple wins. ``litellm`` leads the
# 8000 matrix because its discriminator (``/health/liveliness`` → 200
# ``"I'm alive!"``) is the most specific — verified empirically that vLLM and
# Triton answer 404 there, so a misclassification is impossible; the order
# only decides pathological double-matches, where preferring the proxy is
# right (it serves the OpenAI API either way).
DEFAULT_SCAN_TARGETS: tuple[ScanTarget, ...] = (
    ScanTarget(11434, ("ollama",)),
    ScanTarget(9931, ("llamacpp",)),
    ScanTarget(8080, ("llamacpp", "tgi")),  # legacy llama.cpp default + TGI docs example
    ScanTarget(8000, ("litellm", "vllm", "triton", "trtllm")),
    # vLLM commonly runs its OpenAI server on 8001/8002 too (embedding or
    # secondary engine). Triton's HTTP API is 8000 only; 8001 is gRPC (no
    # HTTP probes), while 8002 is its Prometheus metrics port (claimed by
    # the Triton metrics-prefix fingerprint, not /v2/health/ready).
    ScanTarget(8001, ("vllm",)),
    ScanTarget(8002, ("vllm", "triton")),
    ScanTarget(1234, ("lmstudio",)),
    ScanTarget(5000, ("tgwebui",)),
    ScanTarget(3000, ("tgi",)),
    ScanTarget(80, ("tgi",)),
)

# The full kind matrix for operator-added extra ports (options-injected):
# every known engine, in default-matrix priority order. ``tensorfold``
# leads because it also implements an Ollama-compatible surface
# (``/api/version`` + ``/api/tags``) — its ``/health`` shape is the
# specific discriminator, so it must win over ``ollama``.
EXTRA_PORT_KINDS: tuple[str, ...] = (
    "tensorfold",
    "ollama",
    "llamacpp",
    "litellm",
    "vllm",
    "triton",
    "trtllm",
    "lmstudio",
    "tgwebui",
    "tgi",
)


@dataclass(frozen=True)
class CustomProbe:
    """User-requested server probe (options-injected; the UI wires it).

    ``path`` is an OpenAI-style model-list endpoint served under
    ``http://<loopback>:<port><path>``.
    """

    name: str
    port: int
    path: str = "/v1/models"


def parse_custom_probe(entry: Mapping[str, Any]) -> CustomProbe:
    """Validate one probe mapping (shared by CLI and options/HTTP paths)."""
    name = entry.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("probe 'name' must be a non-empty string")
    port = validate_probe_port(entry.get("port"), what=f"probe {name!r} port")
    raw_path = entry.get("path")
    path = "/v1/models" if raw_path is None or raw_path == "" else validate_probe_path(raw_path)
    return CustomProbe(name=name, port=port, path=path)


# --------------------------------------------------------------------------
# HTTP plumbing (single choke point: semaphore + timeout + loopback-only)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class _HttpResponse:
    status: int
    server: str
    body: str
    truncated: bool = False


@dataclass(frozen=True)
class _ProbeContext:
    """Per-port request context: shared session, concurrency semaphore, base URL.

    ``headers`` carries per-target auth (the litellm admin key);
    ``None`` keeps the anonymous probes.
    """

    session: aiohttp.ClientSession
    semaphore: asyncio.Semaphore
    base: str
    headers: Mapping[str, str] | None = None

    async def get(self, path: str) -> _HttpResponse | None:
        return await self._request("GET", path)

    async def post(self, path: str, json_body: object | None = None) -> _HttpResponse | None:
        return await self._request("POST", path, json_body=json_body)

    async def get_metrics(
        self,
        path: str,
        *,
        timeout: float,
        connect_timeout: float,
        max_body_bytes: int,
    ) -> tuple[_HttpResponse | None, str]:
        """Fetch a metrics body under a dedicated budget + bounded streaming.

        Returns ``(response, reason)`` where ``reason`` is ``"response"``,
        ``"timeout"`` or ``"connection"`` so callers can distinguish a slow
        scrape from a missing/empty counter surface. Bodies stop at
        ``max_body_bytes`` (``response.truncated`` marks the overflow).
        """
        return await self._request_raw(
            "GET",
            path,
            timeout=timeout,
            connect_timeout=connect_timeout,
            max_body_bytes=max_body_bytes,
        )

    async def _request(
        self, method: str, path: str, json_body: object | None = None
    ) -> _HttpResponse | None:
        response, _reason = await self._request_raw(method, path, json_body=json_body)
        return response

    async def _request_raw(
        self,
        method: str,
        path: str,
        json_body: object | None = None,
        *,
        timeout: float | None = None,
        connect_timeout: float | None = None,
        max_body_bytes: int | None = None,
    ) -> tuple[_HttpResponse | None, str]:
        """Perform one probe request; ``None`` means connection-level failure
        (nothing listening / timeout), never an HTTP status.

        Redirects are NOT followed: a loopback service must never be able to
        bounce the probe (or the bearer key) to an external host.
        """
        url = f"{self.base}{path}"
        response: _HttpResponse | None = None
        reason = "connection"
        request_kwargs: dict[str, Any] = {"headers": self.headers, "allow_redirects": False}
        if timeout is not None or connect_timeout is not None:
            total = timeout if timeout is not None else connect_timeout
            connect = connect_timeout if connect_timeout is not None else total
            request_kwargs["timeout"] = aiohttp.ClientTimeout(total=total, connect=connect)
        async with self.semaphore:
            try:
                if method == "POST":
                    request_ctx = self.session.post(url, json=json_body, **request_kwargs)
                else:
                    request_ctx = self.session.get(url, **request_kwargs)
                async with request_ctx as resp:
                    truncated = False
                    if max_body_bytes is None:
                        body = await resp.text()
                    else:
                        buffer = bytearray()
                        async for chunk in resp.content.iter_chunked(8192):
                            buffer.extend(chunk)
                            if len(buffer) > max_body_bytes:
                                del buffer[max_body_bytes:]
                                truncated = True
                                break
                        body = buffer.decode("utf-8", errors="replace")
                    response = _HttpResponse(
                        status=resp.status,
                        server=resp.headers.get("Server", ""),
                        body=body,
                        truncated=truncated,
                    )
                    reason = "response"
            except (asyncio.TimeoutError, TimeoutError):
                response, reason = None, "timeout"
            except (aiohttp.ClientError, OSError):
                response, reason = None, "connection"
        return response, reason


@dataclass(frozen=True)
class _FpResult:
    """Outcome of one fingerprint attempt on one candidate kind."""

    outcome: _FpOutcome
    version: str | None = None


def _json_body(response: _HttpResponse) -> object:
    """Parse a response body as JSON; anything else (including non-JSON) is None."""
    try:
        return json.loads(response.body)
    except ValueError:
        return None


def _version_field(obj: object) -> str | None:
    """Best-effort version extraction: first ``*version`` key with a scalar value."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key.endswith("version") and isinstance(value, (str, int)):
                return str(value)
    return None


def _authed(response: _HttpResponse | None) -> bool:
    return response is not None and response.status in (401, 403)


def _prometheus_metric_names(body: str) -> list[str]:
    """Extract the metric names from Prometheus text-format lines.

    Non-Prometheus bodies (e.g. JSON served on ``/metrics``) and malformed
    lines are skipped — a local server must never be able to crash a scan
    with an unhandled parser error.
    """
    names: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            parts = line.split()
            if len(parts) >= 3 and parts[0] == "#" and parts[1] in ("HELP", "TYPE"):
                names.append(parts[2])
            continue
        head = line.split("{", 1)[0].split()
        if not head:
            continue
        names.append(head[0])
    return names


def _has_metric_prefix(body: str, prefix: str, separators: str) -> bool:
    """True when a Prometheus body carries a metric under ``prefix``."""
    for name in _prometheus_metric_names(body):
        if not _METRIC_NAME.fullmatch(name):
            continue
        if name.startswith(prefix) and len(name) > len(prefix) and name[len(prefix)] in separators:
            return True
    return False


def _has_vllm_metrics(body: str) -> bool:
    return _has_metric_prefix(body, "vllm", ":")


def _has_triton_metrics(body: str) -> bool:
    return _has_metric_prefix(body, "nv_inference", "_")


def _has_trtllm_metrics(body: str) -> bool:
    return _has_metric_prefix(body, "tensorrt_llm", "_:") or _has_metric_prefix(
        body, "trtllm", "_:"
    )


def _is_litellm_liveliness(response: _HttpResponse) -> bool:
    """Exact LiteLLM liveliness body (raw text or JSON-encoded string)."""
    if response.body.strip() == _LITELLM_LIVELINESS:
        return True
    parsed = _json_body(response)
    return isinstance(parsed, str) and parsed.strip() == _LITELLM_LIVELINESS


def _is_trtllm_version(response: _HttpResponse, obj: object) -> bool:
    """TensorRT-LLM-specific ``/version`` prefix or JSON key."""
    if response.body.strip().casefold().startswith(("tensorrt-llm", "tensorrt_llm", "trtllm")):
        return True
    if isinstance(obj, dict):
        return any(
            isinstance(key, str)
            and (
                "tensorrt_llm" in key.casefold()
                or "tensorrt-llm" in key.casefold()
                or "trtllm" in key.casefold()
            )
            for key in obj
        )
    return False


def _is_trtllm_header(response: _HttpResponse) -> bool:
    server = response.server.casefold()
    return "tensorrt" in server or "trtllm" in server


# --------------------------------------------------------------------------
# Fingerprint adapters (matrix)
# --------------------------------------------------------------------------

FingerprintFn = Callable[[_ProbeContext], Awaitable[_FpResult]]


async def _scan_metrics(ctx: _ProbeContext) -> tuple[_HttpResponse | None, str]:
    """Bounded streaming ``/metrics`` read for fingerprint classification."""
    return await ctx.get_metrics(
        "/metrics",
        timeout=FINGERPRINT_METRICS_TIMEOUT,
        connect_timeout=FINGERPRINT_METRICS_CONNECT_TIMEOUT,
        max_body_bytes=FINGERPRINT_METRICS_MAX_BODY_BYTES,
    )


async def _fp_ollama(ctx: _ProbeContext) -> _FpResult:
    resp = await ctx.get("/api/version")
    if resp is None:
        return _FpResult("absent")
    if resp.status in (401, 403):
        return _FpResult("authed")
    if resp.status == 200:
        obj = _json_body(resp)
        version = _version_field(obj)
        if version is not None:
            return _FpResult("matched", version=version)
    return _FpResult("miss")


async def _fp_llamacpp(ctx: _ProbeContext) -> _FpResult:
    resp = await ctx.get("/props")
    if resp is None:
        return _FpResult("absent")
    if resp.status in (401, 403):
        return _FpResult("authed")
    if resp.status == 200:
        # Matrix fingerprint: ``Server: llama.cpp`` header, body shape best-effort.
        if "llama.cpp" in resp.server:
            return _FpResult("matched")
        obj = _json_body(resp)
        if isinstance(obj, dict) and ("build_info" in obj or "total_slots" in obj):
            return _FpResult("matched")
    return _FpResult("miss")


async def _fp_vllm(ctx: _ProbeContext) -> _FpResult:
    # Two independent vLLM routes. ``/metrics`` first: recent vLLM builds
    # dropped ``/server_info`` (verified on the live stack, 2026-12-16),
    # while the Prometheus ``vllm:`` metric prefix is vLLM-only. Version
    # sources: ``/server_info`` (older builds) then ``/version`` (newer).
    metrics_auth = False
    metrics_trouble: _FpOutcome | None = None
    metrics, metrics_reason = await _scan_metrics(ctx)
    if metrics is None:
        if metrics_reason == "timeout":
            metrics_trouble = "timeout"
    elif metrics.status in (401, 403):
        metrics_auth = True
    elif metrics.status == 200:
        if _has_vllm_metrics(metrics.body):
            version = await _vllm_version(ctx)
            return _FpResult("matched", version=version)
        if metrics.truncated:
            metrics_trouble = "too_large"
    resp = await ctx.get("/server_info")
    if resp is not None:
        if resp.status in (401, 403):
            return _FpResult("authed")
        if resp.status == 200:
            return _FpResult("matched", version=_version_field(_json_body(resp)))
    if metrics_auth:
        return _FpResult("authed")
    if metrics_trouble is not None:
        return _FpResult(metrics_trouble)
    if metrics is None and resp is None:
        return _FpResult("absent")
    return _FpResult("miss")


async def _vllm_version(ctx: _ProbeContext) -> str | None:
    """Best-effort vLLM version from ``/version`` (``{"version": "..."}``)."""
    resp = await ctx.get("/version")
    if resp is None or resp.status != 200:
        return None
    return _version_field(_json_body(resp))


async def _fp_litellm(ctx: _ProbeContext) -> _FpResult:
    """LiteLLM proxy: ``/health/liveliness`` → 200 ``"I'm alive!"`` (auth-exempt).

    vLLM/Triton/TensorRT-LLM all answer 404 on this route (verified live), so
    the discriminator never misfires on them. The version rides
    ``/health/readiness/details`` (``litellm_version``) — auth-gated on stock
    deployments, so ``version`` stays ``None`` there instead of being guessed.
    """
    resp = await ctx.get("/health/liveliness")
    if resp is None:
        return _FpResult("absent")
    if resp.status in (401, 403):
        return _FpResult("authed")
    if resp.status == 200 and _is_litellm_liveliness(resp):
        version: str | None = None
        details = await ctx.get("/health/readiness/details")
        if details is not None and details.status == 200:
            obj = _json_body(details)
            if isinstance(obj, dict):
                raw = obj.get("litellm_version")
                if isinstance(raw, str) and raw:
                    version = raw
        return _FpResult("matched", version=version)
    return _FpResult("miss")


async def _fp_triton(ctx: _ProbeContext) -> _FpResult:
    resp = await ctx.get("/v2/health/ready")
    if resp is not None:
        if resp.status in (401, 403):
            return _FpResult("authed")
        if resp.status == 200:
            return _FpResult("matched")
    # Triton's 8002 Prometheus port serves its own ``nv_inference_`` prefix
    # (no HTTP health route there) — claim it without probing /v2 on 8001.
    metrics, metrics_reason = await _scan_metrics(ctx)
    metrics_trouble: _FpOutcome | None = None
    if metrics is not None:
        if metrics.status in (401, 403):
            return _FpResult("authed")
        if metrics.status == 200:
            if _has_triton_metrics(metrics.body):
                return _FpResult("matched")
            if metrics.truncated:
                metrics_trouble = "too_large"
    elif metrics_reason == "timeout":
        metrics_trouble = "timeout"
    if metrics_trouble is not None:
        return _FpResult(metrics_trouble)
    if resp is None and metrics is None:
        return _FpResult("absent")
    return _FpResult("miss")


async def _fp_trtllm(ctx: _ProbeContext) -> _FpResult:
    resp = await ctx.get("/version")
    if resp is None:
        return _FpResult("absent")
    if resp.status in (401, 403):
        return _FpResult("authed")
    if resp.status != 200:
        return _FpResult("miss")
    obj = _json_body(resp)
    metrics, metrics_reason = await _scan_metrics(ctx)
    if metrics is not None and metrics.status in (401, 403):
        return _FpResult("authed")
    if metrics is None:
        if metrics_reason == "timeout":
            return _FpResult("timeout")
        return _FpResult("miss")
    if metrics.status != 200:
        return _FpResult("miss")
    specific = (
        _is_trtllm_version(resp, obj)
        or _is_trtllm_header(resp)
        or _is_trtllm_header(metrics)
        or _has_trtllm_metrics(metrics.body)
    )
    if not specific:
        if metrics.truncated:
            return _FpResult("too_large")
        return _FpResult("miss")
    return _FpResult("matched", version=_version_field(obj))


async def _fp_lmstudio(ctx: _ProbeContext) -> _FpResult:
    resp = await ctx.get("/api/v1/models")
    if resp is None:
        return _FpResult("absent")
    if resp.status in (401, 403):
        return _FpResult("authed")
    if resp.status == 200 and isinstance(_json_body(resp), dict):
        return _FpResult("matched")
    return _FpResult("miss")


async def _fp_tgwebui(ctx: _ProbeContext) -> _FpResult:
    resp = await ctx.get("/v1/internal/model/list")
    if resp is None:
        return _FpResult("absent")
    if resp.status in (401, 403):
        return _FpResult("authed")
    if resp.status == 200 and isinstance(_json_body(resp), list):
        return _FpResult("matched")
    return _FpResult("miss")


async def _fp_tgi(ctx: _ProbeContext) -> _FpResult:
    ping = await ctx.get("/ping")
    if ping is None:
        return _FpResult("absent")
    if ping.status in (401, 403):
        return _FpResult("authed")
    if ping.status == 200 and ping.body.strip() == "OK":
        info = await ctx.get("/info")
        if info is not None and info.status == 200:
            return _FpResult("matched", version=_version_field(_json_body(info)))
    return _FpResult("miss")


async def _fp_tensorfold(ctx: _ProbeContext) -> _FpResult:
    """Tensorfold: ``/health`` carries a tensorfold-specific JSON shape
    (``model_ids`` + ``warming`` + ``version``).

    Tensorfold also mirrors Ollama's ``/api/version`` + ``/api/tags``
    routes, so the ``/health`` discriminator must be checked before the
    Ollama fingerprint (matrix order).
    """
    resp = await ctx.get("/health")
    if resp is None:
        return _FpResult("absent")
    if resp.status in (401, 403):
        return _FpResult("authed")
    if resp.status == 200:
        obj = _json_body(resp)
        if isinstance(obj, dict) and isinstance(obj.get("model_ids"), list) and "warming" in obj:
            return _FpResult("matched", version=_version_field(obj))
    return _FpResult("miss")


# --------------------------------------------------------------------------
# Model enumeration adapters
# --------------------------------------------------------------------------

ModelFn = Callable[[_ProbeContext], Awaitable[tuple[list[dict[str, Any]], bool]]]


def _parse_openai_models(obj: object) -> list[dict[str, Any]]:
    """Parse an OpenAI-style ``{"data": [{"id": ...}]}`` listing."""
    data = obj.get("data") if isinstance(obj, dict) else None
    models: list[dict[str, Any]] = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and item.get("id"):
                models.append({"id": str(item["id"])})
    return models


async def _models_openai(ctx: _ProbeContext) -> tuple[list[dict[str, Any]], bool]:
    resp = await ctx.get("/v1/models")
    if resp is None or resp.status != 200:
        return [], _authed(resp)
    return _parse_openai_models(_json_body(resp)), False


async def _models_ollama(ctx: _ProbeContext) -> tuple[list[dict[str, Any]], bool]:
    """``/api/tags`` (details: family/params/quant) merged with ``/api/ps`` (loaded)."""
    resp = await ctx.get("/api/tags")
    if resp is None or resp.status != 200:
        return [], _authed(resp)
    running: set[str] = set()
    ps = await ctx.get("/api/ps")
    if ps is not None and ps.status == 200:
        ps_obj = _json_body(ps)
        entries = ps_obj.get("models") if isinstance(ps_obj, dict) else None
        if isinstance(entries, list):
            running = {
                str(entry["name"])
                for entry in entries
                if isinstance(entry, dict) and entry.get("name")
            }
    models: list[dict[str, Any]] = []
    parsed = _json_body(resp)
    entries = parsed.get("models") if isinstance(parsed, dict) else None
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name") or entry.get("model")
            if not name:
                continue
            details = entry.get("details")
            info = details if isinstance(details, dict) else {}
            model: dict[str, Any] = {"id": str(name), "loaded": str(name) in running}
            detail_fields = {
                "format": info.get("format"),
                "family": info.get("family"),
                "params": info.get("parameter_size"),
                "quant": info.get("quantization_level"),
            }
            detail_fields = {k: v for k, v in detail_fields.items() if v is not None}
            if detail_fields:
                model["details"] = detail_fields
            models.append(model)
    return models, False


async def _models_lmstudio(ctx: _ProbeContext) -> tuple[list[dict[str, Any]], bool]:
    """OpenAI route first, native ``/api/v1/models`` fallback (matrix: native + /v1)."""
    models, authed = await _models_openai(ctx)
    if models or authed:
        return models, authed
    resp = await ctx.get("/api/v1/models")
    if resp is None or resp.status != 200:
        return [], _authed(resp)
    obj = _json_body(resp)
    data = obj.get("data") if isinstance(obj, dict) else None
    native: list[dict[str, Any]] = []
    if isinstance(data, list):
        native = [
            {"id": str(item["id"])} for item in data if isinstance(item, dict) and item.get("id")
        ]
    return native, False


async def _models_triton(ctx: _ProbeContext) -> tuple[list[dict[str, Any]], bool]:
    """KServe ``POST /v2/repository/index`` — includes not-loaded repos via ``state``."""
    resp = await ctx.post("/v2/repository/index", json_body={})
    if resp is None or resp.status != 200:
        return [], _authed(resp)
    obj = _json_body(resp)
    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    if isinstance(obj, list):
        for row in obj:
            if not isinstance(row, dict) or not row.get("name"):
                continue
            name = str(row["name"])
            if name not in grouped:
                grouped[name] = {"id": name, "state": row.get("state"), "versions": []}
                order.append(name)
            entry = grouped[name]
            version = row.get("version")
            if version is not None and version not in entry["versions"]:
                entry["versions"].append(version)
            if row.get("state") == "READY":
                entry["state"] = "READY"
    return [grouped[name] for name in order], False


async def _models_tgwebui(ctx: _ProbeContext) -> tuple[list[dict[str, Any]], bool]:
    resp = await ctx.get("/v1/internal/model/list")
    if resp is None or resp.status != 200:
        return [], _authed(resp)
    obj = _json_body(resp)
    names = [str(name) for name in obj if isinstance(name, str)] if isinstance(obj, list) else []
    return [{"id": name} for name in names], False


@dataclass(frozen=True)
class _Adapter:
    api: str
    fingerprint: FingerprintFn
    fetch_models: ModelFn


_ADAPTERS: dict[str, _Adapter] = {
    "tensorfold": _Adapter("openai", _fp_tensorfold, _models_openai),
    "ollama": _Adapter("openai", _fp_ollama, _models_ollama),
    "llamacpp": _Adapter("openai", _fp_llamacpp, _models_openai),
    "litellm": _Adapter("openai", _fp_litellm, _models_openai),
    "vllm": _Adapter("openai", _fp_vllm, _models_openai),
    "triton": _Adapter("kserve", _fp_triton, _models_triton),
    "trtllm": _Adapter("openai", _fp_trtllm, _models_openai),
    "lmstudio": _Adapter("openai", _fp_lmstudio, _models_lmstudio),
    "tgwebui": _Adapter("openai", _fp_tgwebui, _models_tgwebui),
    "tgi": _Adapter("openai", _fp_tgi, _models_openai),
}


# --------------------------------------------------------------------------
# Payload helpers
# --------------------------------------------------------------------------


def _server_record(
    kind: str,
    port: int,
    version: str | None,
    auth_required: bool,
    models: list[dict[str, Any]],
    api: str,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "port": port,
        "version": version,
        "auth_required": auth_required,
        "models": models,
        "api": api,
    }


def _model_ids(record: Mapping[str, Any]) -> list[str]:
    models = record.get("models")
    ids = (
        [str(model["id"]) for model in models if isinstance(model, dict) and model.get("id")]
        if isinstance(models, list)
        else []
    )
    return sorted(ids)


def _bearer(key: str) -> dict[str, str]:
    """The Authorization header carrying one admin key."""
    return {"Authorization": f"Bearer {key}"}


def _empty_payload(
    interval: float, metrics_interval: float = DEFAULT_METRICS_INTERVAL
) -> dict[str, Any]:
    return {
        "servers": [],
        "meta": {
            "interval": interval,
            "last_scan": None,
            "changes": 0,
            "metrics_interval": metrics_interval,
        },
    }


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------


class ServicesProber:
    """Loopback-only inference-server scanner with cached snapshot + change hook.

    One ``scan_once`` cycle probes every candidate port concurrently (bounded
    by ``concurrency``), each request under a 1 s connect+read budget. The
    scan loop (``start``/``stop``) runs ``scan_once`` every ``interval``
    seconds; the app lifecycle owns start/stop when ``auto_start`` is set.
    """

    def __init__(
        self,
        interval: float = DEFAULT_SCAN_INTERVAL,
        targets: Sequence[ScanTarget] | None = None,
        custom_probes: Sequence[CustomProbe] = (),
        concurrency: int = MAX_PROBE_CONCURRENCY,
        timeout: float = PROBE_TIMEOUT,
        auto_start: bool = False,
        on_services_change: OnServicesChange | None = None,
        metrics: MetricsScraper | None = None,
        metrics_interval: float = DEFAULT_METRICS_INTERVAL,
        litellm_key: str = "",
        litellm_port: int | None = None,
        state_dir: Path | None = None,
    ) -> None:
        """Set up the engine; ``metrics`` opts into the counter scrape.

        ``metrics_interval`` is the dedicated scrape cadence (the
        scan loop no longer scrapes), ``litellm_key`` is the admin key pushed
        from Home Assistant (Bearer on litellm probes) and ``litellm_port``
        adds a litellm-kind scan target outside the default matrix.
        ``state_dir`` enables agent-side persistence of applied options at
        ``<state_dir>/services-options.json`` (mode 0600); an existing valid
        file is loaded at construction so a restart restores runtime options.
        """
        self.interval = clamp_scan_interval(interval)
        self.metrics_interval = clamp_metrics_interval(metrics_interval)
        self.litellm_key = litellm_key
        self.litellm_port = litellm_port
        self.concurrency = max(1, concurrency)
        self.timeout = max(0.05, timeout)
        self.auto_start = auto_start
        self.on_services_change = on_services_change
        self.change_count = 0
        self._metrics = metrics
        self._targets = tuple(targets) if targets is not None else DEFAULT_SCAN_TARGETS
        self._extra: tuple[ScanTarget, ...] = ()
        self._custom: dict[tuple[str, int], CustomProbe] = {
            (probe.name, probe.port): probe for probe in custom_probes
        }
        self._session: aiohttp.ClientSession | None = None
        self._semaphore: asyncio.Semaphore | None = None
        self._task: asyncio.Task[None] | None = None
        self._metrics_task: asyncio.Task[None] | None = None
        self._servers: dict[tuple[str, int], dict[str, Any]] = {}
        # Last good metrics block per (kind, port): carried across scan
        # payload rebuilds so a slow scan never wipes served counters.
        self._metrics_blocks: dict[tuple[str, int], dict[str, Any]] = {}
        # Last non-healthy fingerprint outcome per port (timeout/too_large) and
        # warning throttle, so slow scans are surfaced rather than silently
        # collapsed to "unknown".
        self._scan_outcomes: dict[int, str] = {}
        self._scan_warn: dict[tuple[int, str], float] = {}
        self._options_path: Path | None = (
            Path(state_dir) / SERVICES_OPTIONS_FILENAME if state_dir is not None else None
        )
        self._options_loaded = False
        self._options_dirty = False
        if self._options_path is not None:
            self._load_persisted_options()
        self._payload: dict[str, Any] = _empty_payload(self.interval, self.metrics_interval)
        # Serialized payload cache: the HA metrics feed GETs this route every
        # ~2 s; json.dumps the unchanged cached dict only after a mutation.
        self._payload_json: bytes | None = None
        self._metrics_payload_json: bytes | None = None

    # -- registration API (options) ----------------------------------------

    @property
    def custom_probes(self) -> tuple[CustomProbe, ...]:
        return tuple(self._custom.values())

    @property
    def scan_outcomes(self) -> dict[int, str]:
        """Last fingerprint trouble outcome per port (``timeout``/``too_large``)."""
        return dict(self._scan_outcomes)

    @property
    def extra_targets(self) -> tuple[ScanTarget, ...]:
        return self._extra

    def add_custom_probe(self, probe: CustomProbe) -> None:
        """Register one user-requested server probe (name/port/path)."""
        self._custom[(probe.name, probe.port)] = probe

    def set_state_dir(self, state_dir: Path) -> None:
        """Attach the agent state dir for options persistence (load once)."""
        path = Path(state_dir) / SERVICES_OPTIONS_FILENAME
        if self._options_path == path:
            return
        self._options_path = path
        self._options_loaded = False
        self._load_persisted_options()

    def apply_options(self, options: Mapping[str, Any]) -> None:
        """Apply the ``services`` options block (shape documented at module top).

        ``probes`` REPLACES the custom probe set; ``extra_ports`` replaces the
        extra scan-target set — the two lists are independent, so a CLI probe
        set and an options-injected port list never clobber each other.

        The tunable keys use PRESENCE-is-the-intent semantics: a key absent from
        the block leaves the current value untouched, while ``litellm_key: ""``
        clears the stored key and ``litellm_port: null`` removes the override
        (the HA push always sends the full stored block, so clearing works).

        Validation runs over the whole block BEFORE any state is mutated: an
        invalid port/path, malformed ``interval`` or ``metrics_interval``
        (bools/non-numeric/non-finite) raises ``ValueError`` and leaves the
        current target set untouched. Applied options are persisted agent-side.
        """
        self._apply_options(options, persist=True)

    def _apply_options(self, options: Mapping[str, Any], *, persist: bool) -> None:
        section = options.get("services")
        if not isinstance(section, dict):
            return
        recognized = {
            "interval",
            "metrics_interval",
            "litellm_key",
            "litellm_port",
            "probes",
            "extra_ports",
        }
        if not any(key in section for key in recognized):
            return

        new_interval = self.interval
        if "interval" in section:
            interval = section["interval"]
            if isinstance(interval, bool) or not isinstance(interval, (int, float)):
                raise ValueError("services.interval must be a number (not bool)")
            try:
                number = float(interval)
            except OverflowError:
                raise ValueError("services.interval must be finite") from None
            if not math.isfinite(number):
                raise ValueError("services.interval must be finite")
            new_interval = clamp_scan_interval(number)

        new_metrics_interval = self.metrics_interval
        if "metrics_interval" in section:
            metrics_interval = section["metrics_interval"]
            if isinstance(metrics_interval, bool) or not isinstance(metrics_interval, (int, float)):
                raise ValueError("services.metrics_interval must be a number (not bool)")
            try:
                number = float(metrics_interval)
            except OverflowError:
                raise ValueError("services.metrics_interval must be finite") from None
            if not math.isfinite(number):
                raise ValueError("services.metrics_interval must be finite")
            new_metrics_interval = clamp_metrics_interval(number)

        new_key = self.litellm_key
        if "litellm_key" in section:
            key = section["litellm_key"]
            if not isinstance(key, str):
                raise ValueError("services.litellm_key must be a string")
            new_key = key

        new_port = self.litellm_port
        if "litellm_port" in section:
            port = section["litellm_port"]
            if port is None:
                new_port = None
            else:
                new_port = validate_probe_port(port, what="services.litellm_port")

        new_custom = dict(self._custom)
        if "probes" in section:
            probes = section["probes"]
            if not isinstance(probes, list):
                raise ValueError("services.probes must be a list")
            new_custom = {}
            for entry in probes:
                if not isinstance(entry, Mapping):
                    raise ValueError("services.probes entries must be objects")
                probe = parse_custom_probe(entry)
                new_custom[(probe.name, probe.port)] = probe

        new_extra = self._extra
        if "extra_ports" in section:
            extra = section["extra_ports"]
            if not isinstance(extra, list):
                raise ValueError("services.extra_ports must be a list")
            # Keep every requested valid extra port — custom probes only
            # suppress an overlapping extra target at scan time
            # (:meth:`_effective_targets`), so removing the probe later
            # restores the extra target and persistence stays lossless.
            new_extra = self._build_extra_targets(extra)

        self.interval = new_interval
        self.metrics_interval = new_metrics_interval
        self.litellm_key = new_key
        self.litellm_port = new_port
        self._custom = new_custom
        self._extra = new_extra
        self._options_dirty = True
        if persist:
            self._persist_options()

    def _load_persisted_options(self) -> None:
        """Load persisted options once; bad/loose files degrade safely."""
        if self._options_path is None or self._options_loaded:
            return
        self._options_loaded = True
        path = self._options_path
        if not path.is_file():
            if self._options_dirty:
                self._persist_options()
            return
        try:
            mode = path.stat().st_mode & 0o777
            if mode != _OPTIONS_FILE_MODE:
                path.chmod(_OPTIONS_FILE_MODE)
                LOGGER.warning("services options file permissions were %04o; healed to 0600", mode)
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            LOGGER.warning("ignoring unreadable services options file: %s", err)
            return
        if not isinstance(data, dict):
            LOGGER.warning("ignoring invalid services options file: not a JSON object")
            return
        try:
            self._apply_options(data, persist=False)
        except ValueError as err:
            LOGGER.warning("ignoring invalid persisted services options: %s", err)

    def _persist_options(self) -> None:
        """Atomically persist the effective options block (mode 0600)."""
        if self._options_path is None:
            return
        block = {
            "services": {
                "interval": self.interval,
                "metrics_interval": self.metrics_interval,
                "litellm_key": self.litellm_key,
                "litellm_port": self.litellm_port,
                "extra_ports": [target.port for target in self._extra],
                "probes": [
                    {"name": probe.name, "port": probe.port, "path": probe.path}
                    for probe in self._custom.values()
                ],
            }
        }
        try:
            self._options_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                self._options_path,
                json.dumps(block, indent=2, sort_keys=True) + "\n",
                mode=_OPTIONS_FILE_MODE,
                encoding="utf-8",
            )
            self._options_dirty = False
        except OSError as err:
            LOGGER.warning("failed to persist services options: %s", err)

    def _build_extra_targets(self, ports: Sequence[Any]) -> tuple[ScanTarget, ...]:
        """Validate operator ports into full-matrix scan targets.

        Only ``int`` ports in 1-65535 survive (bools excluded) and duplicates
        collapse. Ports already present in the default matrix are KEPT —
        :meth:`_effective_targets` merges their full-matrix kinds into the
        default target so an explicit extra port can widen a default port's
        kind matrix (one record per port). Custom-probe overlap is likewise
        preserved here and suppressed only at scan time by
        :meth:`_effective_targets`, so `_extra` always mirrors the requested
        valid list (persisted losslessly across restarts).
        """
        seen: set[int] = set()
        targets: list[ScanTarget] = []
        for port in ports:
            if isinstance(port, bool) or not isinstance(port, int):
                continue
            if not 1 <= port <= 65535 or port in seen:
                continue
            seen.add(port)
            targets.append(ScanTarget(port=port, kinds=EXTRA_PORT_KINDS))
        return tuple(targets)

    def _effective_targets(self) -> tuple[ScanTarget, ...]:
        """One ScanTarget per probed port, with merged kinds.

        An operator extra port that matches a default-matrix target widens
        that port to the FULL kind matrix (:data:`EXTRA_PORT_KINDS`) instead
        of being silently dropped; a port unique to an extra target keeps
        the full matrix; the litellm override rides only when its port is
        not already covered. A custom probe owns its port outright — the
        default/extra matrices yield no second record for that port.
        """
        custom_ports = {probe.port for probe in self._custom.values()}
        extra_by_port = {target.port: target for target in self._extra}
        targets: list[ScanTarget] = []
        seen: set[int] = set()
        for target in self._targets:
            if target.port in custom_ports:
                continue
            if target.port in extra_by_port:
                targets.append(ScanTarget(port=target.port, kinds=EXTRA_PORT_KINDS))
            else:
                targets.append(target)
            seen.add(target.port)
        for target in self._extra:
            if target.port in seen or target.port in custom_ports:
                continue
            targets.append(target)
            seen.add(target.port)
        for target in self._litellm_targets():
            if target.port in seen:
                continue
            targets.append(target)
            seen.add(target.port)
        return tuple(targets)

    # -- scanning ------------------------------------------------------------

    def _litellm_targets(self) -> tuple[ScanTarget, ...]:
        """The ``litellm_port`` override as an extra scan target.

        Dropped when a default-matrix port, an extra port or a CLI probe
        already covers it (one record per port — same rule as ``extra_ports``).
        """
        if self.litellm_port is None:
            return ()
        covered = (
            {target.port for target in self._targets}
            | {target.port for target in self._extra}
            | {probe.port for probe in self._custom.values()}
        )
        if self.litellm_port in covered:
            return ()
        return (ScanTarget(port=self.litellm_port, kinds=("litellm",)),)

    async def scan_once(self) -> dict[str, Any]:
        """Run one full scan cycle, cache it, emit changes; return the payload."""
        session = await self._ensure_session()
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.concurrency)
        semaphore = self._semaphore
        results = await asyncio.gather(
            *(
                self._scan_target(target, session, semaphore)
                for target in self._effective_targets()
            ),
            *(self._scan_custom(probe, session, semaphore) for probe in self._custom.values()),
        )
        unique: dict[tuple[str, int], dict[str, Any]] = {}
        for result in results:
            if result is not None:
                unique[(str(result["kind"]), int(result["port"]))] = result
        servers = sorted(
            unique.values(),
            key=lambda record: (record["port"], record["kind"]),
        )
        await self._emit_changes(servers)
        # Carry the last good metrics block forward BEFORE publishing the new
        # payload (atomic with respect to the metrics loop) and prune blocks
        # for servers that are gone.
        for record in servers:
            key = (str(record["kind"]), int(record["port"]))
            block = self._metrics_blocks.get(key)
            if block is not None:
                record["metrics"] = block
        self._metrics_blocks = {
            key: block for key, block in self._metrics_blocks.items() if key in unique
        }
        self._payload = {
            "servers": servers,
            "meta": {
                "interval": self.interval,
                "last_scan": now_iso(),
                "changes": self.change_count,
                "metrics_interval": self.metrics_interval,
            },
        }
        self._payload_json = None
        self._metrics_payload_json = None
        return self._payload

    def snapshot(self) -> dict[str, Any]:
        """The cached payload — the last completed scan (never re-scans)."""
        return self._payload

    def payload_json(self) -> bytes:
        """Cached compact JSON bytes of :meth:`snapshot` (rebuilt on mutation)."""
        if self._payload_json is None:
            self._payload_json = json.dumps(
                self._payload, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        return self._payload_json

    def metrics_snapshot(self) -> dict[str, Any]:
        """Compact hot-feed projection: only kind/port/metrics per server."""
        servers = self._payload.get("servers")
        projected: list[dict[str, Any]] = []
        if isinstance(servers, list):
            for record in servers:
                if not isinstance(record, dict):
                    continue
                entry: dict[str, Any] = {
                    "kind": record.get("kind"),
                    "port": record.get("port"),
                }
                if "metrics" in record:
                    entry["metrics"] = record["metrics"]
                projected.append(entry)
        return {"servers": projected}

    def metrics_payload_json(self) -> bytes:
        """Cached compact JSON bytes of :meth:`metrics_snapshot`."""
        if self._metrics_payload_json is None:
            self._metrics_payload_json = json.dumps(
                self.metrics_snapshot(),
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        return self._metrics_payload_json

    async def _fingerprint_kinds(
        self, ctx: _ProbeContext, kinds: Sequence[str]
    ) -> tuple[dict[str, _FpResult], set[str]]:
        """Fingerprint every candidate kind, retrying authed ones with the key.

        The configured key is only sent after a route answered 401/403, so
        open services never receive it; a successful keyed fingerprint flips
        the outcome to matched.
        """
        outcomes = await asyncio.gather(*(_ADAPTERS[kind].fingerprint(ctx) for kind in kinds))
        results = dict(zip(kinds, outcomes, strict=True))
        matched_via_key: set[str] = set()
        if not self.litellm_key:
            return results, matched_via_key
        authed_kinds = [kind for kind in kinds if results[kind].outcome == "authed"]
        if not authed_kinds:
            return results, matched_via_key
        authed_ctx = replace(ctx, headers=_bearer(self.litellm_key))
        retries = await asyncio.gather(
            *(_ADAPTERS[kind].fingerprint(authed_ctx) for kind in authed_kinds)
        )
        for kind, outcome in zip(authed_kinds, retries, strict=True):
            if outcome.outcome == "matched":
                results[kind] = outcome
                matched_via_key.add(kind)
            elif outcome.outcome == "authed":
                results[kind] = outcome
        return results, matched_via_key

    def _note_scan_outcome(self, port: int, outcome: str | None) -> None:
        """Record/log a fingerprint trouble outcome (rate-limited per port)."""
        if outcome is None:
            self._scan_outcomes.pop(port, None)
            for key in [key for key in self._scan_warn if key[0] == port]:
                self._scan_warn.pop(key, None)
            return
        self._scan_outcomes[port] = outcome
        key = (port, outcome)
        now = time.monotonic()
        previous = self._scan_warn.get(key)
        if previous is not None and now - previous < _SCAN_OUTCOME_WARN_INTERVAL:
            return
        self._scan_warn[key] = now
        LOGGER.warning("services scan fingerprint %s on port %s", outcome, port)

    def _single_server_on_port(self, port: int) -> dict[str, Any] | None:
        """The previous scan's record for ``port`` when exactly one exists."""
        matches = [
            record for (kind, server_port), record in self._servers.items() if server_port == port
        ]
        return matches[0] if len(matches) == 1 else None

    async def _scan_target(
        self, target: ScanTarget, session: aiohttp.ClientSession, semaphore: asyncio.Semaphore
    ) -> dict[str, Any] | None:
        ctx = _ProbeContext(session=session, semaphore=semaphore, base=_loopback_base(target.port))
        kinds = [kind for kind in target.kinds if kind in _ADAPTERS]
        results, matched_via_key = await self._fingerprint_kinds(ctx, kinds)

        matched = [kind for kind in kinds if results[kind].outcome == "matched"]
        if matched:
            self._note_scan_outcome(target.port, None)
            kind = matched[0]  # matrix order decides
            adapter = _ADAPTERS[kind]
            model_ctx = (
                replace(ctx, headers=_bearer(self.litellm_key)) if kind in matched_via_key else ctx
            )
            models, auth_required = await adapter.fetch_models(model_ctx)
            if auth_required and self.litellm_key and kind not in matched_via_key:
                # The pushed admin key opens the authed routes
                # (stock litellm guards /v1/models) — one authenticated retry
                # flips auth_required and populates the model list.
                authed_ctx = replace(ctx, headers=_bearer(self.litellm_key))
                retry_models, retry_authed = await adapter.fetch_models(authed_ctx)
                if not retry_authed:
                    models, auth_required = retry_models, False
            return _server_record(
                kind, target.port, results[kind].version, auth_required, models, adapter.api
            )

        authed = [kind for kind in kinds if results[kind].outcome == "authed"]
        if authed:
            self._note_scan_outcome(target.port, None)
            if len(authed) == 1:
                kind = authed[0]
                return _server_record(kind, target.port, None, True, [], _ADAPTERS[kind].api)
            # Several kinds answered 401 — honest ambiguity.
            return _server_record("unknown", target.port, None, True, [], "unknown")

        troubles = {
            results[kind].outcome
            for kind in kinds
            if results[kind].outcome in ("timeout", "too_large")
        }
        trouble: str | None = (
            "timeout" if "timeout" in troubles else ("too_large" if troubles else None)
        )
        self._note_scan_outcome(target.port, trouble)

        # Any HTTP response at all (even a miss) means something listens.
        if any(results[kind].outcome != "absent" for kind in kinds):
            if trouble is not None:
                previous = self._single_server_on_port(target.port)
                if previous is not None:
                    # A slow/oversized fingerprint is not proof of a new
                    # kind: preserve the previous record (and its metrics key).
                    return {key: value for key, value in previous.items() if key != "metrics"}
            return _server_record("unknown", target.port, None, False, [], "unknown")
        return None  # connection refused: nothing to report

    async def _scan_custom(
        self, probe: CustomProbe, session: aiohttp.ClientSession, semaphore: asyncio.Semaphore
    ) -> dict[str, Any] | None:
        ctx = _ProbeContext(session=session, semaphore=semaphore, base=_loopback_base(probe.port))
        resp = await ctx.get(probe.path)
        if resp is None:
            return None
        if resp.status in (401, 403):
            return _server_record(probe.name, probe.port, None, True, [], "openai")
        models = _parse_openai_models(_json_body(resp)) if resp.status == 200 else []
        return _server_record(probe.name, probe.port, None, False, models, "openai")

    # -- metrics loop (dedicated cadence, decoupled from the scan) ---------

    async def refresh_metrics(self) -> None:
        """Scrape the cached servers' token counters ONCE.

        Writes fresh blocks into the shared ``(kind, port)`` metrics table
        and the CURRENT payload record — the GET route serves fresh
        counters without waiting for the next scan, and the table is
        carried across scan rebuilds. A scrape that degrades to ``None``
        (timeout, no counters, engine down) leaves the record's previous
        block untouched; absence is honest, zeros are never invented. An
        auth-gated ``/metrics`` (401/403) is retried once with the configured
        admin key — open services never receive the bearer preemptively.
        """
        if self._metrics is None:
            return
        session = await self._ensure_session()
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.concurrency)
        servers = self._payload.get("servers")
        if not isinstance(servers, list):
            return
        semaphore = self._semaphore
        targets: list[tuple[str, int, list[str]]] = []
        for record in servers:
            if not isinstance(record, dict):
                continue
            kind = str(record.get("kind") or "")
            port = record.get("port")
            if (
                kind == "litellm"  # proxy is metadata, never token accounting
                or not isinstance(port, int)
                or isinstance(port, bool)
            ):
                continue
            models = record.get("models")
            model_ids = (
                [
                    str(model["id"])
                    for model in models
                    if isinstance(model, dict) and model.get("id")
                ]
                if isinstance(models, list)
                else []
            )
            targets.append((kind, port, model_ids))
        await asyncio.gather(
            *(
                self._refresh_record(kind, port, model_ids, session, semaphore)
                for kind, port, model_ids in targets
            )
        )

    async def _refresh_record(
        self,
        kind: str,
        port: int,
        model_ids: list[str],
        session: aiohttp.ClientSession,
        semaphore: asyncio.Semaphore,
    ) -> None:
        metrics_scraper = self._metrics
        if metrics_scraper is None:
            return
        ctx = _ProbeContext(
            session=session,
            semaphore=semaphore,
            base=_loopback_base(port),
        )
        auth_headers = _bearer(self.litellm_key) if self.litellm_key else None
        metrics = await metrics_scraper.collect(
            ctx, kind, port, model_ids=model_ids, auth_headers=auth_headers
        )
        if (
            metrics is None
            and self.litellm_key
            and metrics_scraper.outcome(kind, port) == "auth_required"
        ):
            # Send the key only after an auth challenge: open services stay
            # anonymous, and a wrong key remains honestly auth_required.
            authed_ctx = replace(ctx, headers=_bearer(self.litellm_key))
            metrics = await metrics_scraper.collect(
                authed_ctx,
                kind,
                port,
                model_ids=model_ids,
                auth_headers=auth_headers,
            )
        if metrics is None:
            return
        key = (kind, port)
        record = self._current_record(key)
        if record is None:
            return  # the server vanished while the scrape was in flight
        self._metrics_blocks[key] = metrics
        record["metrics"] = metrics
        self._payload_json = None
        self._metrics_payload_json = None

    def _current_record(self, key: tuple[str, int]) -> dict[str, Any] | None:
        servers = self._payload.get("servers")
        if not isinstance(servers, list):
            return None
        for record in servers:
            if (
                isinstance(record, dict)
                and str(record.get("kind") or "") == key[0]
                and record.get("port") == key[1]
                and not isinstance(record.get("port"), bool)
            ):
                return record
        return None

    # -- change emission (hook + log + counter; the SSE pipe owns delivery)

    async def _emit_changes(self, servers: Sequence[dict[str, Any]]) -> None:
        previous = self._servers
        current = {(str(server["kind"]), int(server["port"])): server for server in servers}
        added = [server for key, server in current.items() if key not in previous]
        removed = [server for key, server in previous.items() if key not in current]
        changed = [
            server
            for key, server in current.items()
            if key in previous
            and (
                _model_ids(previous[key]) != _model_ids(server)
                or previous[key].get("version") != server.get("version")
                or previous[key].get("auth_required") != server.get("auth_required")
            )
        ]
        self._servers = current
        if not (added or removed or changed):
            return
        self.change_count += 1
        summary: dict[str, Any] = {"added": added, "removed": removed, "changed": changed}
        LOGGER.info(
            "services changed",
            extra={"added": len(added), "removed": len(removed), "changed": len(changed)},
        )
        if self.on_services_change is not None:
            try:
                await self.on_services_change(summary)
            except Exception:
                LOGGER.exception("on_services_change hook failed")

    # -- lifecycle ------------------------------------------------------------

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.timeout, connect=self.timeout)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def start(self) -> None:
        """Start the scan loop + metrics loop (first cycle immediately)."""
        if self._task is not None:
            return
        await self._ensure_session()
        self._task = asyncio.create_task(self._run())
        if self._metrics is not None and self._metrics_task is None:
            self._metrics_task = asyncio.create_task(self._run_metrics())

    async def _run(self) -> None:
        while True:
            try:
                await self.scan_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("services scan failed")
            await asyncio.sleep(self.interval)

    async def _run_metrics(self) -> None:
        while True:
            try:
                await self.refresh_metrics()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("metrics scrape failed")
            await asyncio.sleep(self.metrics_interval)

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        metrics_task, self._metrics_task = self._metrics_task, None
        if metrics_task is not None:
            metrics_task.cancel()
            with suppress(asyncio.CancelledError):
                await metrics_task
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    @property
    def running(self) -> bool:
        """True while the scan-loop task is active."""
        return self._task is not None


# --------------------------------------------------------------------------
# Route (called once from ``create_app``)
# --------------------------------------------------------------------------

KEY_SERVICES = web.AppKey("jolt_services", ServicesProber)


async def handle_services(request: web.Request) -> web.Response:
    """Serve the cached services snapshot (pre-serialized bytes).

    ``?metrics=1`` returns the compact hot-feed projection (kind/port/metrics
    only); the default full payload keeps metadata for the slow scan.
    """
    prober: ServicesProber | None = request.app.get(KEY_SERVICES)
    metrics_only = request.query.get("metrics", "").lower() in ("1", "true", "yes")
    if prober is not None:
        body = prober.metrics_payload_json() if metrics_only else prober.payload_json()
    else:
        empty = {"servers": []} if metrics_only else _empty_payload(DEFAULT_SCAN_INTERVAL)
        body = json.dumps(empty, separators=(",", ":")).encode("utf-8")
    return web.Response(body=body, content_type="application/json")


async def handle_services_options(request: web.Request) -> web.Response:
    """Apply a ``services`` options block and serve the fresh scan.

       The HA options flow pushes ``{"services": {"extra_ports": [...]}}`` here
       (bearer-authed like every v1 route); the block rides the SAME
    :meth:`ServicesProber.apply_options` implementation the CLI drives. The
       answer is the immediately re-scanned payload — the caller sees its effect
       without waiting for the next scan tick.
    """
    prober: ServicesProber | None = request.app.get(KEY_SERVICES)
    if prober is None:
        return problem_response(503, "services_unavailable", "no services engine", retryable=True)
    try:
        body = await request.json()
    except ValueError:
        return problem_response(400, "invalid_json", "request body must be valid JSON")
    if not isinstance(body, dict):
        return problem_response(400, "invalid_body", "request body must be a JSON object")
    try:
        prober.apply_options(body)
    except ValueError as err:
        return problem_response(400, "invalid_options", str(err))
    return web.json_response(await prober.scan_once())


def register_services_routes(app: web.Application) -> None:
    """Attach the services GET route (called once from ``create_app``)."""
    app.router.add_get(f"{API_PREFIX}/services", handle_services)
    app.router.add_post(f"{API_PREFIX}/services/options", handle_services_options)


def is_loopback(host: str) -> bool:
    """True for the loopback hosts this engine is allowed to probe."""
    return host in LOOPBACK_HOSTS


def _loopback_base(port: int) -> str:
    """The loopback URL base for one port (bind check + formatting)."""
    if not is_loopback(LOOPBACK_HOST):
        raise ValueError(f"probe host {LOOPBACK_HOST!r} is not loopback")
    return f"http://{LOOPBACK_HOST}:{port}"


__all__ = [
    "DEFAULT_METRICS_INTERVAL",
    "DEFAULT_SCAN_INTERVAL",
    "DEFAULT_SCAN_TARGETS",
    "EXTRA_PORT_KINDS",
    "KEY_SERVICES",
    "LOOPBACK_HOST",
    "LOOPBACK_HOSTS",
    "MAX_METRICS_INTERVAL",
    "MAX_SCAN_INTERVAL",
    "MIN_METRICS_INTERVAL",
    "MIN_SCAN_INTERVAL",
    "SERVICES_OPTIONS_FILENAME",
    "CustomProbe",
    "OnServicesChange",
    "ScanTarget",
    "ServicesProber",
    "clamp_metrics_interval",
    "clamp_scan_interval",
    "handle_services",
    "handle_services_options",
    "is_loopback",
    "parse_custom_probe",
    "register_services_routes",
    "validate_probe_path",
    "validate_probe_port",
]
