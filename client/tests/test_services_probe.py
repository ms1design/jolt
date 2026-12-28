# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Probe-engine tests: adapter parsing vs recorded responses, 401
semantics, 8000-port disambiguation, timeout storm, loopback-only, change hook.

Recorded shapes mirror the contract research (task research snapshot);
on-hardware verification is deferred to the contract checklist.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from aiohttp import web

from jolt_agent.services import probe as probe_module
from jolt_agent.services.metrics import MetricsScraper
from jolt_agent.services.probe import (
    DEFAULT_SCAN_TARGETS,
    EXTRA_PORT_KINDS,
    LOOPBACK_HOST,
    LOOPBACK_HOSTS,
    CustomProbe,
    OnServicesChange,
    ScanTarget,
    ServicesProber,
    _HttpResponse,
    _ProbeContext,
    _prometheus_metric_names,
    clamp_scan_interval,
    is_loopback,
)

RouteHandler = Callable[[web.Request], Awaitable[web.Response]]

# --------------------------------------------------------------------------
# Recorded response fixtures (matrix)
# --------------------------------------------------------------------------

OLLAMA_VERSION = {"version": "0.14.5"}
OLLAMA_TAGS = {
    "models": [
        {
            "name": "llama3:8b",
            "model": "llama3:8b",
            "modified_at": "2026-11-01T12:00:00-03:00",
            "size": 4661224676,
            "digest": "2f63d5c4defebe3f70a03b21",
            "details": {
                "parent_model": "",
                "format": "gguf",
                "family": "llama",
                "families": ["llama"],
                "parameter_size": "8.0B",
                "quantization_level": "Q4_0",
            },
        }
    ]
}
OLLAMA_PS = {
    "models": [
        {
            "name": "llama3:8b",
            "model": "llama3:8b",
            "size": 4661224676,
            "digest": "2f63d5c4defebe3f70a03b21",
            "details": OLLAMA_TAGS["models"][0]["details"],
            "expires_at": "2026-12-12T12:00:00Z",
            "size_vram": 4661224676,
        }
    ]
}
OLLAMA_PS_EMPTY: dict[str, Any] = {"models": []}

LLAMACPP_PROPS = {
    "model_path": "/models/llama-2-7b.Q4_K_M.gguf",
    "model_id": 3,
    "chat_template": "<s>[INST] {{ system_prompt }}{{ user_prompt }} [/INST]",
    "build_info": "b4567-aa12345",
    "n_ctx": 2048,
    "total_slots": 1,
}
LLAMACPP_MODELS = {
    "object": "list",
    "data": [
        {
            "id": "llama-2-7b.Q4_K_M.gguf",
            "object": "model",
            "created": 1760000000,
            "owned_by": "llamacpp",
        }
    ],
}

VLLM_SERVER_INFO = {
    "vllm_version": "0.6.4.post1",
    "model_info": {"model_id": "meta-llama/Llama-3-8B"},
}
VLLM_MODELS = {
    "object": "list",
    "data": [
        {
            "id": "meta-llama/Llama-3-8B-Instruct",
            "object": "model",
            "created": 1760000000,
            "owned_by": "vllm",
            "root": "meta-llama/Llama-3-8B-Instruct",
            "parent": None,
        }
    ],
}

TRITON_INDEX = [
    {"name": "torch_model", "version": "1", "state": "READY", "reason": ""},
    {"name": "dalle", "version": "1", "state": "UNAVAILABLE", "reason": ""},
    {"name": "torch_model", "version": "2", "state": "READY", "reason": ""},
]

TRTLLM_VERSION = {"version": "0.11.0", "tensorrt_llm_version": "0.11.0"}
TRTLLM_METRICS = (
    "# HELP tensorrt_llm_request_success Request successes.\ntensorrt_llm_request_success 3\n"
)
TRITON_METRICS = (
    "# HELP nv_inference_request_success Number of successful inference requests.\n"
    'nv_inference_request_success{model="m"} 5\n'
)
SGLANG_VERSION = {"version": "0.5.2"}
SGLANG_METRICS = (
    "# HELP sglang:num_running_reqs Number of running requests.\nsglang:num_running_reqs 1\n"
)

LMSTUDIO_MODELS = {
    "data": [
        {
            "id": "lmstudio-community/llama-2-7b-chat",
            "type": "llm",
            "publisher": "lmstudio-community",
            "state": "unloaded",
        }
    ]
}

TGWEBUI_LIST = ["mistral-7b", "zephyr-7b-beta"]

TGI_INFO = {
    "model_id": "bigscience/bloom-560m",
    "version": "2.0.3",
    "dtype": "float16",
    "quantize": None,
    "sharded": False,
}

TENSORFOLD_HEALTH = {
    "status": "ok",
    "model": "DeepSeek-V4.1-Flash-1214-DERISKED",
    "model_ids": ["DeepSeek-V4.1-Flash-1214-DERISKED"],
    "max_batch_size": 4,
    "vision": "ok",
    "warming": False,
    "version": "1.4.2",
    "backend": "cuda",
}
TENSORFOLD_MODELS = {
    "object": "list",
    "data": [
        {
            "id": "DeepSeek-V4.1-Flash-1214-DERISKED",
            "object": "model",
            "created": 1798113036,
            "owned_by": "tensorfold",
        }
    ],
}
# Tensorfold also mirrors the Ollama-compatible surface the matrix must
# disambiguate against.
OLLAMA_COMPAT_VERSION = {"version": "1.4.2"}
OLLAMA_COMPAT_TAGS = {
    "models": [
        {"name": "DeepSeek-V4.1-Flash-1214-DERISKED", "model": "DeepSeek-V4.1-Flash-1214-DERISKED"}
    ]
}


# --------------------------------------------------------------------------
# Fake-server plumbing (real loopback HTTP, recorded shapes)
# --------------------------------------------------------------------------


def _json_handler(payload: object, status: int = 200) -> RouteHandler:
    async def handler(_request: web.Request) -> web.Response:
        return web.json_response(payload, status=status)

    return handler


def _text_handler(
    text: str, status: int = 200, headers: dict[str, str] | None = None
) -> RouteHandler:
    async def handler(_request: web.Request) -> web.Response:
        return web.Response(text=text, status=status, headers=headers)

    return handler


class _FakeServer:
    def __init__(self, runner: web.AppRunner, port: int) -> None:
        self.runner = runner
        self.port = port
        self._stopped = False

    async def stop(self) -> None:
        if not self._stopped:
            self._stopped = True
            await self.runner.cleanup()


async def _serve(app: web.Application) -> _FakeServer:
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, LOOPBACK_HOST, 0)
    await site.start()
    return _FakeServer(runner=runner, port=int(runner.addresses[0][1]))


def _prober_for_port(
    port: int, kinds: Sequence[str], *, on_services_change: OnServicesChange | None = None
) -> ServicesProber:
    return ServicesProber(
        targets=(ScanTarget(port=port, kinds=tuple(kinds)),),
        on_services_change=on_services_change,
    )


async def _scan_once(port: int, kinds: Sequence[str]) -> dict[str, Any]:
    """One-shot scan against ``port`` with session cleanup."""
    prober = _prober_for_port(port, kinds)
    try:
        return await prober.scan_once()
    finally:
        await prober.stop()


def _closed_ports(count: int) -> list[int]:
    """Bind-then-release ephemeral ports — reliably closed for connecting."""
    ports: list[int] = []
    for _ in range(count):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((LOOPBACK_HOST, 0))
            ports.append(int(sock.getsockname()[1]))
    return ports


# --------------------------------------------------------------------------
# Adapter parsing vs recorded responses
# --------------------------------------------------------------------------


async def test_ollama_adapter_full_scan() -> None:
    app = web.Application()
    app.router.add_get("/api/version", _json_handler(OLLAMA_VERSION))
    app.router.add_get("/api/tags", _json_handler(OLLAMA_TAGS))
    app.router.add_get("/api/ps", _json_handler(OLLAMA_PS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("ollama",))
        (record,) = payload["servers"]
        assert record["kind"] == "ollama"
        assert record["port"] == server.port
        assert record["version"] == "0.14.5"
        assert record["auth_required"] is False
        assert record["api"] == "openai"
        (model,) = record["models"]
        assert model["id"] == "llama3:8b"
        assert model["loaded"] is True
        assert model["details"] == {
            "format": "gguf",
            "family": "llama",
            "params": "8.0B",
            "quant": "Q4_0",
        }
    finally:
        await server.stop()


async def test_ollama_401_fingerprint_is_present_authed() -> None:
    app = web.Application()
    app.router.add_get("/api/version", _json_handler({"error": "auth"}, status=401))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("ollama",))
        (record,) = payload["servers"]
        assert record["kind"] == "ollama"
        assert record["auth_required"] is True
        assert record["models"] == []
        assert record["version"] is None
    finally:
        await server.stop()


async def test_ollama_guarded_tags_route_sets_auth_required() -> None:
    # vLLM-style split: fingerprint open, model route guarded.
    app = web.Application()
    app.router.add_get("/api/version", _json_handler(OLLAMA_VERSION))
    app.router.add_get("/api/tags", _json_handler({"error": "auth"}, status=403))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("ollama",))
        (record,) = payload["servers"]
        assert record["kind"] == "ollama"
        assert record["auth_required"] is True
        assert record["models"] == []
    finally:
        await server.stop()


async def test_ollama_empty_model_list() -> None:
    app = web.Application()
    app.router.add_get("/api/version", _json_handler(OLLAMA_VERSION))
    app.router.add_get("/api/tags", _json_handler({"models": []}))
    app.router.add_get("/api/ps", _json_handler(OLLAMA_PS_EMPTY))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("ollama",))
        (record,) = payload["servers"]
        assert record["models"] == []
    finally:
        await server.stop()


async def test_llamacpp_server_header_fingerprint() -> None:
    app = web.Application()
    app.router.add_get(
        "/props", _text_handler(json.dumps(LLAMACPP_PROPS), headers={"Server": "llama.cpp"})
    )
    app.router.add_get("/v1/models", _json_handler(LLAMACPP_MODELS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("llamacpp",))
        (record,) = payload["servers"]
        assert record["kind"] == "llamacpp"
        assert record["api"] == "openai"
        assert record["models"] == [{"id": "llama-2-7b.Q4_K_M.gguf"}]
    finally:
        await server.stop()


async def test_llamacpp_body_fingerprint_without_header() -> None:
    app = web.Application()
    app.router.add_get("/props", _json_handler(LLAMACPP_PROPS))  # no Server header
    app.router.add_get("/v1/models", _json_handler(LLAMACPP_MODELS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("llamacpp",))
        (record,) = payload["servers"]
        assert record["kind"] == "llamacpp"
    finally:
        await server.stop()


async def test_tgwebui_internal_model_list() -> None:
    app = web.Application()
    app.router.add_get("/v1/internal/model/list", _json_handler(TGWEBUI_LIST))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("tgwebui",))
        (record,) = payload["servers"]
        assert record["kind"] == "tgwebui"
        assert [model["id"] for model in record["models"]] == TGWEBUI_LIST
    finally:
        await server.stop()


async def test_lmstudio_native_fallback_when_openai_route_missing() -> None:
    app = web.Application()
    app.router.add_get("/api/v1/models", _json_handler(LMSTUDIO_MODELS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("lmstudio",))
        (record,) = payload["servers"]
        assert record["kind"] == "lmstudio"
        assert record["models"] == [{"id": "lmstudio-community/llama-2-7b-chat"}]
    finally:
        await server.stop()


async def test_tgi_ping_and_info_fingerprint() -> None:
    app = web.Application()
    app.router.add_get("/ping", _text_handler("OK"))
    app.router.add_get("/info", _json_handler(TGI_INFO))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("tgi",))
        (record,) = payload["servers"]
        assert record["kind"] == "tgi"
        assert record["version"] == "2.0.3"
        assert record["models"] == [{"id": "meta-llama/Llama-3-8B-Instruct"}]
    finally:
        await server.stop()


# --------------------------------------------------------------------------
# Port-8000 collision: vLLM vs Triton vs trtllm-serve
# --------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["vllm", "triton", "trtllm"])
async def test_port_8000_disambiguation(kind: str) -> None:
    app = web.Application()
    if kind == "vllm":
        app.router.add_get("/server_info", _json_handler(VLLM_SERVER_INFO))
        app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
        expected_version = "0.6.4.post1"
    elif kind == "triton":
        app.router.add_get("/v2/health/ready", _text_handler(""))
        app.router.add_post("/v2/repository/index", _json_handler(TRITON_INDEX))
        expected_version = None
    else:
        app.router.add_get("/version", _json_handler(TRTLLM_VERSION))
        app.router.add_get("/metrics", _text_handler(TRTLLM_METRICS))
        app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
        expected_version = "0.11.0"
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] == kind
        assert record["version"] == expected_version
        assert record["auth_required"] is False
        if kind == "triton":
            assert record["api"] == "kserve"
            by_id = {model["id"]: model for model in record["models"]}
            assert by_id["torch_model"]["state"] == "READY"
            assert by_id["torch_model"]["versions"] == ["1", "2"]
            assert by_id["dalle"]["state"] == "UNAVAILABLE"
        else:
            assert record["api"] == "openai"
            assert record["models"] == [{"id": "meta-llama/Llama-3-8B-Instruct"}]
    finally:
        await server.stop()


async def test_port_8000_unknown_when_no_fingerprint_matches() -> None:
    app = web.Application()  # every route 404s — something listens, nothing matches
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record == {
            "kind": "unknown",
            "port": server.port,
            "version": None,
            "auth_required": False,
            "models": [],
            "api": "unknown",
        }
    finally:
        await server.stop()


async def test_port_8000_single_authed_kind() -> None:
    app = web.Application()
    app.router.add_get("/server_info", _json_handler({"error": "auth"}, status=401))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] == "vllm"
        assert record["auth_required"] is True
        assert record["models"] == []
    finally:
        await server.stop()


async def test_port_8000_ambiguous_authed_is_unknown() -> None:
    app = web.Application()
    app.router.add_get("/server_info", _json_handler({"error": "auth"}, status=401))
    app.router.add_get("/version", _json_handler({"error": "auth"}, status=401))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] == "unknown"
        assert record["auth_required"] is True
        assert record["models"] == []
    finally:
        await server.stop()


async def test_vllm_guarded_v1_route_keeps_server_with_auth_flag() -> None:
    # ``--api-key`` guards /v1/* only: fingerprint open, models 401.
    app = web.Application()
    app.router.add_get("/server_info", _json_handler(VLLM_SERVER_INFO))
    app.router.add_get("/v1/models", _json_handler({"error": "api key required"}, status=401))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm",))
        (record,) = payload["servers"]
        assert record["kind"] == "vllm"
        assert record["version"] == "0.6.4.post1"
        assert record["auth_required"] is True
        assert record["models"] == []
    finally:
        await server.stop()


async def test_non_json_fingerprint_body_is_unknown() -> None:
    app = web.Application()
    app.router.add_get("/api/version", _text_handler("not json"))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("ollama",))
        (record,) = payload["servers"]
        assert record["kind"] == "unknown"
        assert record["models"] == []
    finally:
        await server.stop()


async def test_closed_port_yields_no_record() -> None:
    port = _closed_ports(1)[0]
    payload = await _scan_once(port, ("ollama", "vllm", "triton", "trtllm"))
    assert payload["servers"] == []


# --------------------------------------------------------------------------
# Storm / concurrency / loopback-only guarantees
# --------------------------------------------------------------------------


async def test_timeout_storm_twelve_closed_ports_under_two_seconds() -> None:
    ports = _closed_ports(12)
    prober = ServicesProber(
        targets=(),
        custom_probes=[
            CustomProbe(name=f"probe-{index}", port=port) for index, port in enumerate(ports)
        ],
    )
    try:
        started = time.monotonic()
        payload = await prober.scan_once()
        elapsed = time.monotonic() - started
    finally:
        await prober.stop()
    assert payload["servers"] == []
    assert elapsed < 2.0


async def test_probes_never_overlap_beyond_concurrency() -> None:
    state = {"inflight": 0, "peak": 0}

    async def slow_models(_request: web.Request) -> web.Response:
        state["inflight"] += 1
        state["peak"] = max(state["peak"], state["inflight"])
        await asyncio.sleep(0.05)
        state["inflight"] -= 1
        return web.json_response(VLLM_MODELS)

    app = web.Application()
    app.router.add_get("/v1/models", slow_models)
    server = await _serve(app)
    try:
        prober = ServicesProber(
            targets=(),
            custom_probes=[
                CustomProbe(name=f"slow-{index}", port=server.port) for index in range(12)
            ],
            concurrency=4,
        )
        try:
            payload = await prober.scan_once()
            assert len(payload["servers"]) == 12
            assert state["peak"] <= 4
        finally:
            await prober.stop()
    finally:
        await server.stop()


def test_loopback_hosts_match_probed_host_only() -> None:
    assert LOOPBACK_HOSTS == (LOOPBACK_HOST,)
    assert is_loopback(LOOPBACK_HOST)
    assert not is_loopback("::1")


async def test_only_loopback_urls_are_probed(monkeypatch: pytest.MonkeyPatch) -> None:
    app = web.Application()
    app.router.add_get("/api/version", _json_handler(OLLAMA_VERSION))
    app.router.add_get("/api/tags", _json_handler(OLLAMA_TAGS))
    app.router.add_get("/api/ps", _json_handler(OLLAMA_PS))
    server = await _serve(app)
    urls: list[str] = []
    original = _ProbeContext._request
    try:

        async def spy(self: _ProbeContext, method: str, path: str) -> _HttpResponse | None:
            urls.append(self.base + path)
            return await original(self, method, path)

        monkeypatch.setattr(_ProbeContext, "_request", spy)
        payload = await _scan_once(server.port, ("ollama",))
        assert payload["servers"]
        assert urls
        assert all(url.startswith(f"http://{LOOPBACK_HOST}:") for url in urls)
        assert {urlsplit(url).hostname for url in urls} == {LOOPBACK_HOST}
    finally:
        await server.stop()


# --------------------------------------------------------------------------
# Change hook + options + lifecycle
# --------------------------------------------------------------------------


async def test_on_services_change_fires_on_add_remove_change() -> None:
    state: dict[str, Any] = {"models": ["llama3:8b"]}
    events: list[dict[str, Any]] = []

    async def hook(summary: dict[str, Any]) -> None:
        events.append(summary)

    async def tags_handler(_request: web.Request) -> web.Response:
        models = [{"name": name, "details": {"family": "llama"}} for name in state["models"]]
        return web.json_response({"models": models})

    app = web.Application()
    app.router.add_get("/api/version", _json_handler(OLLAMA_VERSION))
    app.router.add_get("/api/tags", tags_handler)
    app.router.add_get("/api/ps", _json_handler(OLLAMA_PS_EMPTY))
    server = await _serve(app)
    prober = ServicesProber(
        targets=(ScanTarget(port=server.port, kinds=("ollama",)),), on_services_change=hook
    )
    try:
        await prober.scan_once()
        assert len(events) == 1
        assert len(events[0]["added"]) == 1
        assert events[0]["removed"] == [] and events[0]["changed"] == []

        await prober.scan_once()  # unchanged -> silent
        assert len(events) == 1

        state["models"] = ["llama3:8b", "qwen2:7b"]
        await prober.scan_once()
        assert len(events) == 2
        assert len(events[1]["changed"]) == 1
        assert [m["id"] for m in events[1]["changed"][0]["models"]] == ["llama3:8b", "qwen2:7b"]

        await server.stop()
        await prober.scan_once()
        assert len(events) == 3
        assert len(events[2]["removed"]) == 1
        assert events[2]["added"] == []
        assert prober.change_count == 3
        assert prober.snapshot()["servers"] == []
    finally:
        await prober.stop()
        await server.stop()


async def test_hook_exception_never_breaks_the_scan() -> None:
    async def broken_hook(_summary: dict[str, Any]) -> None:
        raise RuntimeError("boom")

    app = web.Application()
    app.router.add_get("/api/version", _json_handler(OLLAMA_VERSION))
    app.router.add_get("/api/tags", _json_handler(OLLAMA_TAGS))
    app.router.add_get("/api/ps", _json_handler(OLLAMA_PS))
    server = await _serve(app)
    try:
        prober = _prober_for_port(server.port, ("ollama",), on_services_change=broken_hook)
        try:
            payload = await prober.scan_once()
            assert len(payload["servers"]) == 1
            assert prober.change_count == 1
        finally:
            await prober.stop()
    finally:
        await server.stop()


def test_apply_options_sets_interval_and_probes() -> None:
    prober = ServicesProber()
    prober.apply_options(
        {
            "services": {
                "interval": 30,
                "probes": [
                    {"name": "jan", "port": 1337, "path": "/v1/models"},
                    {"name": "custom-path", "port": 8081, "path": "/models"},
                ],
            }
        }
    )
    assert prober.interval == 30.0
    assert prober.custom_probes == (
        CustomProbe("jan", 1337, "/v1/models"),
        CustomProbe("custom-path", 8081, "/models"),
    )
    prober.apply_options({})  # no services section -> no-op
    assert prober.interval == 30.0


def test_apply_options_replaces_probe_set() -> None:
    prober = ServicesProber(custom_probes=[CustomProbe("old", 1)])
    prober.apply_options({"services": {"probes": [{"name": "new", "port": 2}]}})
    assert prober.custom_probes == (CustomProbe("new", 2, "/v1/models"),)


@pytest.mark.parametrize(
    ("requested", "expected"),
    [(0.1, 5.0), (100000.0, 3600.0), (60.0, 60.0), (10.0, 10.0)],
)
def test_clamp_scan_interval(requested: float, expected: float) -> None:
    assert clamp_scan_interval(requested) == expected


async def test_start_runs_first_scan_and_stop_cleans_up() -> None:
    app = web.Application()
    app.router.add_get("/api/version", _json_handler(OLLAMA_VERSION))
    app.router.add_get("/api/tags", _json_handler(OLLAMA_TAGS))
    app.router.add_get("/api/ps", _json_handler(OLLAMA_PS))
    server = await _serve(app)
    fired = asyncio.Event()

    async def hook(_summary: dict[str, Any]) -> None:
        fired.set()

    prober = _prober_for_port(server.port, ("ollama",), on_services_change=hook)
    try:
        await prober.start()
        await asyncio.wait_for(fired.wait(), timeout=5.0)
        assert prober.snapshot()["servers"]
    finally:
        await prober.stop()
        await server.stop()
    assert prober._session is None  # lifecycle assertion
    assert prober._task is None


async def test_snapshot_serves_last_scan_without_rescan() -> None:
    app = web.Application()
    app.router.add_get("/api/version", _json_handler(OLLAMA_VERSION))
    app.router.add_get("/api/tags", _json_handler(OLLAMA_TAGS))
    app.router.add_get("/api/ps", _json_handler(OLLAMA_PS))
    server = await _serve(app)
    try:
        prober = _prober_for_port(server.port, ("ollama",))
        try:
            payload = await prober.scan_once()
        finally:
            await prober.stop()
        await server.stop()
        assert prober.snapshot() == payload  # cached; a rescan would find nothing
    finally:
        await server.stop()


# --------------------------------------------------------------------------
# litellm fingerprint + matrix placement; extra scan ports
# --------------------------------------------------------------------------

LITELLM_LIVELINESS_BODY = '"I\'m alive!"'
LITELLM_MODELS = {
    "object": "list",
    "data": [{"id": "thor-llm", "object": "model", "owned_by": "openai"}],
}
LITELLM_READINESS_DETAILS = {"status": "healthy", "db": "connected", "litellm_version": "1.112.4"}


def _litellm_app(*, readiness_status: int = 401, models_status: int = 200) -> web.Application:
    app = web.Application()
    app.router.add_get("/health/liveliness", _text_handler(LITELLM_LIVELINESS_BODY))
    app.router.add_get(
        "/health/readiness/details", _json_handler(LITELLM_READINESS_DETAILS, readiness_status)
    )
    if models_status == 200:
        app.router.add_get("/v1/models", _json_handler(LITELLM_MODELS))
    else:
        app.router.add_get("/v1/models", _json_handler({"error": "auth"}, models_status))
    return app


async def test_litellm_fingerprint_matches_on_liveliness() -> None:
    # Stock litellm: liveliness open, readiness/details + /v1/models auth-gated.
    server = await _serve(_litellm_app(models_status=401))
    try:
        payload = await _scan_once(server.port, ("litellm", "vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] == "litellm"
        assert record["api"] == "openai"
        # Version is auth-gated by default — honest null, never guessed.
        assert record["version"] is None
        # Existing auth semantics: the guarded model route flips the flag.
        assert record["auth_required"] is True
        assert record["models"] == []
    finally:
        await server.stop()


async def test_litellm_version_carried_when_readiness_details_open() -> None:
    server = await _serve(_litellm_app(readiness_status=200))
    try:
        payload = await _scan_once(server.port, ("litellm",))
        (record,) = payload["servers"]
        assert record["kind"] == "litellm"
        assert record["version"] == "1.112.4"
        assert record["auth_required"] is False
        assert record["models"] == [{"id": "thor-llm"}]
    finally:
        await server.stop()


async def test_litellm_wins_the_8000_matrix_order() -> None:
    # Pathological double-match: both litellm AND vLLM routes answer — the
    # matrix order (litellm first) decides.
    app = web.Application()
    app.router.add_get("/health/liveliness", _text_handler(LITELLM_LIVELINESS_BODY))
    app.router.add_get("/server_info", _json_handler(VLLM_SERVER_INFO))
    app.router.add_get("/v1/models", _json_handler(LITELLM_MODELS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("litellm", "vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] == "litellm"
    finally:
        await server.stop()


async def test_vllm_not_misclassified_by_litellm_first_order() -> None:
    # vLLM answers 404 on /health/liveliness (verified live) — litellm-first
    # order never steals a vLLM.
    app = web.Application()
    app.router.add_get("/health/liveliness", _text_handler("nope", status=404))
    app.router.add_get("/server_info", _json_handler(VLLM_SERVER_INFO))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("litellm", "vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] == "vllm"
    finally:
        await server.stop()


async def test_vllm_without_server_info_still_vllm_via_metrics() -> None:
    # Recent vLLM builds dropped /server_info (verified on the live stack,
    # 2026-12-16): the ``vllm:`` Prometheus prefix in /metrics is the
    # discriminator, so a metrics-only build must not fall to trtllm/other.
    app = web.Application()
    app.router.add_get("/server_info", _json_handler("gone", status=404))
    app.router.add_get("/version", _json_handler({"version": "0.11.2"}))
    app.router.add_get(
        "/metrics",
        _text_handler(
            "# HELP vllm:prompt_tokens_total prompt tokens\n"
            'vllm:prompt_tokens_total{model_name="m"} 1.5e+03\n'
            'vllm:generation_tokens_total{model_name="m"} 0\n'
        ),
    )
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=server.port, kinds=("vllm",)),),
            metrics=MetricsScraper(),
        )
        try:
            payload = await prober.scan_once()
            # the scan no longer scrapes — the dedicated metrics
            # loop (refresh_metrics) carries the counters.
            await prober.refresh_metrics()
        finally:
            await prober.stop()
        (record,) = payload["servers"]
        assert record["kind"] == "vllm"
        assert record["version"] == "0.11.2"
        assert payload["meta"]["metrics_interval"] == 2.0  # default
        # The metrics scraper fills the cached record.
        assert record["metrics"]["prompt_tokens"] == 1500.0
    finally:
        await server.stop()


async def test_slow_metrics_fingerprint_reports_timeout_not_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow(_: web.Request) -> web.Response:
        await asyncio.sleep(0.3)
        return web.Response(text='vllm:prompt_tokens_total{model_name="m"} 1\n')

    app = web.Application()
    app.router.add_get("/metrics", slow)
    server = await _serve(app)
    try:
        monkeypatch.setattr(probe_module, "FINGERPRINT_METRICS_TIMEOUT", 0.05)
        monkeypatch.setattr(probe_module, "FINGERPRINT_METRICS_CONNECT_TIMEOUT", 0.05)
        prober = _prober_for_port(server.port, ("vllm",))
        try:
            payload = await prober.scan_once()
            (record,) = payload["servers"]
            # A slow /metrics must not drop the record as absent.
            assert record["kind"] == "unknown"
            session = await prober._ensure_session()
            ctx = _ProbeContext(
                session=session,
                semaphore=asyncio.Semaphore(1),
                base=f"http://{LOOPBACK_HOST}:{server.port}",
            )
            results, _ = await prober._fingerprint_kinds(ctx, ("vllm",))
            assert results["vllm"].outcome == "timeout"
        finally:
            await prober.stop()
    finally:
        await server.stop()


async def test_oversized_metrics_fingerprint_reports_too_large(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def huge(_: web.Request) -> web.Response:
        return web.Response(text="#" + "x" * 1000)

    app = web.Application()
    app.router.add_get("/metrics", huge)
    server = await _serve(app)
    try:
        monkeypatch.setattr(probe_module, "FINGERPRINT_METRICS_MAX_BODY_BYTES", 16)
        prober = _prober_for_port(server.port, ("vllm",))
        try:
            payload = await prober.scan_once()
            (record,) = payload["servers"]
            assert record["kind"] == "unknown"
            session = await prober._ensure_session()
            ctx = _ProbeContext(
                session=session,
                semaphore=asyncio.Semaphore(1),
                base=f"http://{LOOPBACK_HOST}:{server.port}",
            )
            results, _ = await prober._fingerprint_kinds(ctx, ("vllm",))
            assert results["vllm"].outcome == "too_large"
        finally:
            await prober.stop()
    finally:
        await server.stop()


async def test_slow_fingerprint_preserves_previous_kind_and_carried_metrics(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    slow = False

    async def metrics(_: web.Request) -> web.Response:
        if slow:
            await asyncio.sleep(0.3)
        return web.Response(
            text='vllm:prompt_tokens_total{model_name="m"} 100\n'
            'vllm:generation_tokens_total{model_name="m"} 10\n'
        )

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/server_info", _json_handler("gone", status=404))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        monkeypatch.setattr(probe_module, "FINGERPRINT_METRICS_CONNECT_TIMEOUT", 0.05)
        monkeypatch.setattr(probe_module, "FINGERPRINT_METRICS_TIMEOUT", 0.05)
        prober = ServicesProber(
            targets=(ScanTarget(port=server.port, kinds=("vllm",)),),
            metrics=MetricsScraper(),
        )
        try:
            payload = await prober.scan_once()
            (record,) = payload["servers"]
            assert record["kind"] == "vllm"
            await prober.refresh_metrics()
            assert record["metrics"]["prompt_tokens"] == 100.0

            slow = True
            with caplog.at_level(logging.WARNING, logger="jolt_agent.services"):
                slow_payload = await prober.scan_once()
            (slow_record,) = slow_payload["servers"]
            # A slow fingerprint keeps the previous kind and its carried
            # metrics block instead of flipping to unknown and pruning it.
            assert slow_record["kind"] == "vllm"
            assert slow_record["metrics"]["prompt_tokens"] == 100.0
            assert prober.scan_outcomes[server.port] == "timeout"
            assert any("timeout" in message for message in caplog.messages)
        finally:
            await prober.stop()
    finally:
        await server.stop()


async def test_metrics_only_route_is_not_vllm_without_the_prefix() -> None:
    # A generic Prometheus exporter answering on /metrics must NOT be
    # mistaken for vLLM — no ``vllm:`` prefix means miss.
    app = web.Application()
    app.router.add_get("/server_info", _json_handler("gone", status=404))
    app.router.add_get("/metrics", _text_handler("# other metric\nother_total 3\n"))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] != "vllm"
    finally:
        await server.stop()


def test_apply_options_extra_ports_validation() -> None:
    prober = ServicesProber()
    covered = {target.port for target in DEFAULT_SCAN_TARGETS}
    prober.apply_options(
        {
            "services": {
                # junk dropped, default-matrix ports dropped, dedupe, bool dropped
                "extra_ports": [6001, "6002", True, 6001, 8000, 0, 70000, 9000]
            }
        }
    )
    # Default-matrix port 8000 is KEPT in extra_targets: the effective-target
    # merge widens it to the full kind matrix instead of dropping it.
    covered = {target.port for target in DEFAULT_SCAN_TARGETS}
    assert 8000 in covered  # the default-matrix port above is really covered
    assert [target.port for target in prober.extra_targets] == [6001, 8000, 9000]
    assert all(target.kinds == EXTRA_PORT_KINDS for target in prober.extra_targets)
    # An empty list REPLACES the extra set (the HA push is idempotent).
    prober.apply_options({"services": {"extra_ports": []}})
    assert prober.extra_targets == ()
    # No extra_ports key -> untouched (CLI probes and extras are independent).
    prober.apply_options({"services": {"interval": 30}})
    assert prober.interval == 30.0


def test_extra_port_widens_covered_default_target_once() -> None:
    # A default port explicitly added as an extra port is merged to ONE
    # target carrying the full kind matrix (no duplicate records per port).
    prober = ServicesProber()
    prober.apply_options({"services": {"extra_ports": [8000]}})
    targets = prober._effective_targets()
    ports = [target.port for target in targets]
    assert len(ports) == len(set(ports))  # one target per port
    widened = next(target for target in targets if target.port == 8000)
    assert widened.kinds == EXTRA_PORT_KINDS
    # Untouched default ports keep their restricted matrix.
    default_8001 = next(target for target in targets if target.port == 8001)
    assert default_8001.kinds == ("vllm",)


def test_default_matrix_claims_vllm_on_8001_8002() -> None:
    by_port = {target.port: target.kinds for target in DEFAULT_SCAN_TARGETS}
    assert by_port[8001] == ("vllm",)
    assert by_port[8002] == ("vllm", "triton")
    # tensorfold leads the full matrix (Ollama-compatible surface overlap)
    assert EXTRA_PORT_KINDS[0] == "tensorfold"
    assert "tensorfold" in EXTRA_PORT_KINDS


async def test_tensorfold_wins_over_ollama_compat_on_extra_port() -> None:
    # Tensorfold answers both /health (specific) and Ollama's routes — the
    # matrix order must classify it as tensorfold with models + version.
    app = web.Application()
    app.router.add_get("/health", _json_handler(TENSORFOLD_HEALTH))
    app.router.add_get("/api/version", _json_handler(OLLAMA_COMPAT_VERSION))
    app.router.add_get("/api/tags", _json_handler(OLLAMA_COMPAT_TAGS))
    app.router.add_get("/v1/models", _json_handler(TENSORFOLD_MODELS))
    server = await _serve(app)
    try:
        prober = ServicesProber(targets=())
        prober.apply_options({"services": {"extra_ports": [server.port]}})
        try:
            payload = await prober.scan_once()
        finally:
            await prober.stop()
        (record,) = payload["servers"]
        assert record["kind"] == "tensorfold"
        assert record["version"] == "1.4.2"
        assert [model["id"] for model in record["models"]] == ["DeepSeek-V4.1-Flash-1214-DERISKED"]
    finally:
        await server.stop()


async def test_extra_port_scanned_with_full_matrix() -> None:
    # A vLLM on an operator-added port is fingerprinted by the full matrix.
    app = web.Application()
    app.router.add_get("/server_info", _json_handler(VLLM_SERVER_INFO))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        prober = ServicesProber(targets=())
        prober.apply_options({"services": {"extra_ports": [server.port]}})
        try:
            payload = await prober.scan_once()
        finally:
            await prober.stop()
        (record,) = payload["servers"]
        assert record["kind"] == "vllm"
        assert record["port"] == server.port
    finally:
        await server.stop()


# --------------------------------------------------------------------------
# metrics_interval / litellm_key / litellm_port options + the
# dedicated metrics loop (scan decoupling)
# --------------------------------------------------------------------------


def test_apply_options_round11_keys() -> None:
    prober = ServicesProber()
    # Out-of-band values clamp into the 1-60 s band; a bool is rejected.
    prober.apply_options({"services": {"metrics_interval": 0.5}})
    assert prober.metrics_interval == 1.0
    prober.apply_options({"services": {"metrics_interval": 1}})
    assert prober.metrics_interval == 1.0
    prober.apply_options({"services": {"metrics_interval": 120}})
    assert prober.metrics_interval == 60.0
    with pytest.raises(ValueError, match=r"services\.metrics_interval"):
        prober.apply_options({"services": {"metrics_interval": True}})
    assert prober.metrics_interval == 60.0
    prober.apply_options({"services": {"metrics_interval": 10}})
    assert prober.metrics_interval == 10.0
    # PRESENCE-is-the-intent: an absent key keeps the current value ...
    prober.apply_options({"services": {"litellm_key": "sk-admin"}})
    prober.apply_options({"services": {"litellm_port": 4000}})
    prober.apply_options({"services": {"extra_ports": []}})
    assert prober.litellm_key == "sk-admin"
    assert prober.litellm_port == 4000
    # ... while an explicit empty key clears it and null removes the port.
    prober.apply_options({"services": {"litellm_key": "", "litellm_port": None}})
    assert prober.litellm_key == ""
    assert prober.litellm_port is None


def test_litellm_port_covered_by_matrix_adds_nothing() -> None:
    # 8000 already sits in the default matrix — the override adds no record.
    prober = ServicesProber()
    prober.apply_options({"services": {"litellm_port": 8000}})
    assert prober._litellm_targets() == ()


async def test_litellm_port_override_scanned_as_litellm() -> None:
    # A proxy on a non-default port is found via the pushed override and
    # fingerprinted as litellm (liveliness discriminator).
    server = await _serve(_litellm_app(models_status=200))
    try:
        prober = ServicesProber(targets=())
        prober.apply_options({"services": {"litellm_port": server.port}})
        try:
            payload = await prober.scan_once()
        finally:
            await prober.stop()
        (record,) = payload["servers"]
        assert record["kind"] == "litellm"
        assert record["port"] == server.port
        assert [model["id"] for model in record["models"]] == ["thor-llm"]
    finally:
        await server.stop()


# --------------------------------------------------------------------------
# T17: classification signal tightening, Triton port matrix, keyed retries,
# redirect containment, structured fingerprints, Triton POST body
# --------------------------------------------------------------------------


async def test_trtllm_negative_sglang_like_server_is_not_trtllm() -> None:
    app = web.Application()
    app.router.add_get("/version", _json_handler(SGLANG_VERSION))
    app.router.add_get("/metrics", _text_handler(SGLANG_METRICS))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] != "trtllm"
        assert record["kind"] == "unknown"
    finally:
        await server.stop()


async def test_trtllm_matches_on_tensorrt_llm_metric_prefix() -> None:
    app = web.Application()
    app.router.add_get("/version", _json_handler({"version": "1.0.0"}))
    app.router.add_get("/metrics", _text_handler(TRTLLM_METRICS))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] == "trtllm"
        assert record["version"] == "1.0.0"
    finally:
        await server.stop()


async def test_triton_8000_http_health_fingerprint() -> None:
    app = web.Application()
    app.router.add_get("/v2/health/ready", _text_handler(""))
    app.router.add_post("/v2/repository/index", _json_handler(TRITON_INDEX))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] == "triton"
        assert record["api"] == "kserve"
    finally:
        await server.stop()


async def _serve_raw_closing_tcp() -> tuple[asyncio.Server, int]:
    """A gRPC-like listener that closes without a valid HTTP/1.1 response."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(OSError):
            await reader.read(1024)
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()

    server = await asyncio.start_server(handle, LOOPBACK_HOST, 0)
    assert server.sockets
    return server, int(server.sockets[0].getsockname()[1])


async def test_triton_8001_grpc_port_yields_no_unknown_record() -> None:
    kinds = next(target.kinds for target in DEFAULT_SCAN_TARGETS if target.port == 8001)
    assert kinds == ("vllm",)
    raw_server, port = await _serve_raw_closing_tcp()
    try:
        payload = await _scan_once(port, kinds)
        assert payload["servers"] == []
    finally:
        raw_server.close()
        await raw_server.wait_closed()


async def test_triton_8002_metrics_port_matches_triton_without_unknown() -> None:
    kinds = next(target.kinds for target in DEFAULT_SCAN_TARGETS if target.port == 8002)
    assert kinds == ("vllm", "triton")
    app = web.Application()
    app.router.add_get("/metrics", _text_handler(TRITON_METRICS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, kinds)
        (record,) = payload["servers"]
        assert record["kind"] == "triton"
        assert record["port"] == server.port
    finally:
        await server.stop()


async def test_litellm_keyed_retry_after_authed_fingerprint() -> None:
    key = "sk-admin"

    async def liveliness(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.Response(text=LITELLM_LIVELINESS_BODY)

    async def models(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.json_response(LITELLM_MODELS)

    app = web.Application()
    app.router.add_get("/health/liveliness", liveliness)
    app.router.add_get("/v1/models", models)
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("litellm",))
        (anonymous,) = payload["servers"]
        assert anonymous["kind"] == "litellm"
        assert anonymous["auth_required"] is True

        prober = ServicesProber(
            targets=(ScanTarget(port=server.port, kinds=("litellm",)),),
            litellm_key=key,
        )
        try:
            keyed_payload = await prober.scan_once()
        finally:
            await prober.stop()
        (record,) = keyed_payload["servers"]
        assert record["kind"] == "litellm"
        assert record["auth_required"] is False
        assert record["models"] == [{"id": "thor-llm"}]
    finally:
        await server.stop()


async def test_vllm_metrics_401_is_auth_signal_and_key_retry_matches() -> None:
    key = "sk-admin"
    metrics_body = (
        "# HELP vllm:prompt_tokens_total prompt tokens\n"
        'vllm:prompt_tokens_total{model_name="m"} 1.5e+03\n'
    )

    async def metrics(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.Response(text=metrics_body)

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/version", _json_handler({"version": "0.11.2"}))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("litellm", "vllm", "triton", "trtllm"))
        (anonymous,) = payload["servers"]
        # All three metrics-reading fingerprints see the 401 → honest ambiguity
        # until the keyed retry resolves the vllm: prefix.
        assert anonymous["kind"] == "unknown"
        assert anonymous["auth_required"] is True

        prober = ServicesProber(
            targets=(
                ScanTarget(
                    port=server.port,
                    kinds=("litellm", "vllm", "triton", "trtllm"),
                ),
            ),
            litellm_key=key,
        )
        try:
            keyed_payload = await prober.scan_once()
        finally:
            await prober.stop()
        (record,) = keyed_payload["servers"]
        assert record["kind"] == "vllm"
        assert record["auth_required"] is False
        assert record["version"] == "0.11.2"
    finally:
        await server.stop()


async def test_loopback_probe_does_not_follow_external_redirect() -> None:
    hits: list[str] = []

    async def external_handler(request: web.Request) -> web.Response:
        hits.append(str(request.rel_url))
        return web.json_response(OLLAMA_VERSION)

    external_app = web.Application()
    external_app.router.add_get("/redirected", external_handler)
    external = await _serve(external_app)
    target = f"http://{LOOPBACK_HOST}:{external.port}/redirected"

    async def version(_request: web.Request) -> web.Response:
        return web.Response(status=302, headers={"Location": target})

    loop_app = web.Application()
    loop_app.router.add_get("/api/version", version)
    loop = await _serve(loop_app)
    try:
        payload = await _scan_once(loop.port, ("ollama",))
        assert hits == []
        (record,) = payload["servers"]
        assert record["kind"] == "unknown"
    finally:
        await loop.stop()
        await external.stop()


async def test_redirect_does_not_leak_bearer_key() -> None:
    key = "sk-admin"
    observed: list[dict[str, str]] = []

    async def external_handler(request: web.Request) -> web.Response:
        observed.append(dict(request.headers))
        return web.Response(text=LITELLM_LIVELINESS_BODY)

    external_app = web.Application()
    external_app.router.add_get("/leak", external_handler)
    external = await _serve(external_app)
    target = f"http://{LOOPBACK_HOST}:{external.port}/leak"

    async def liveliness(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.Response(status=307, headers={"Location": target})

    loop_app = web.Application()
    loop_app.router.add_get("/health/liveliness", liveliness)
    loop = await _serve(loop_app)
    prober = ServicesProber(
        targets=(ScanTarget(port=loop.port, kinds=("litellm",)),),
        litellm_key=key,
    )
    try:
        payload = await prober.scan_once()
        assert observed == []
        (record,) = payload["servers"]
        assert record["kind"] == "litellm"
        assert record["auth_required"] is True
    finally:
        await prober.stop()
        await loop.stop()
        await external.stop()


@pytest.mark.parametrize(
    "body",
    ["alive", "I'm alive! but extra", "not alive at all", "I'm alive?"],
)
async def test_litellm_liveliness_requires_exact_body(body: str) -> None:
    app = web.Application()
    app.router.add_get("/health/liveliness", _text_handler(body))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("litellm",))
        (record,) = payload["servers"]
        assert record["kind"] == "unknown"
    finally:
        await server.stop()


async def test_litellm_liveliness_accepts_exact_plain_text_body() -> None:
    app = web.Application()
    app.router.add_get("/health/liveliness", _text_handler("I'm alive!"))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("litellm",))
        (record,) = payload["servers"]
        assert record["kind"] == "litellm"
    finally:
        await server.stop()


@pytest.mark.parametrize(
    "body",
    [
        "some prose mentioning vllm: as a word\n",
        'other_metric{engine="vllm:gpu"} 1\n',
        "# just a comment vllm: not a metric\n",
    ],
)
async def test_vllm_metrics_requires_structured_metric_prefix(body: str) -> None:
    app = web.Application()
    app.router.add_get("/metrics", _text_handler(body))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm",))
        (record,) = payload["servers"]
        assert record["kind"] == "unknown"
    finally:
        await server.stop()


@pytest.mark.parametrize("body", ["{}", '{"status":"ok"}', "{foo} 1", "{not json}"])
async def test_json_metrics_body_does_not_crash_scan(body: str) -> None:
    app = web.Application()
    app.router.add_get("/metrics", _text_handler(body))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("vllm", "triton", "trtllm"))
        (record,) = payload["servers"]
        assert record["kind"] == "unknown"
    finally:
        await server.stop()


@pytest.mark.parametrize("body", ["{}", '{"status":"ok"}', "{foo} 1", "  \n# x\n{"])
def test_prometheus_metric_names_skips_malformed_lines(body: str) -> None:
    assert _prometheus_metric_names(body) == []


async def test_triton_metrics_401_is_auth_signal_and_key_retry_matches() -> None:
    key = "sk-admin"

    async def metrics(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.Response(text=TRITON_METRICS)

    async def index(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.json_response(TRITON_INDEX)

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_post("/v2/repository/index", index)
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("triton",))
        (anonymous,) = payload["servers"]
        assert anonymous["kind"] == "triton"
        assert anonymous["auth_required"] is True

        prober = ServicesProber(
            targets=(ScanTarget(port=server.port, kinds=("triton",)),),
            litellm_key=key,
        )
        try:
            keyed_payload = await prober.scan_once()
        finally:
            await prober.stop()
        (record,) = keyed_payload["servers"]
        assert record["kind"] == "triton"
        assert record["auth_required"] is False
        assert {model["id"] for model in record["models"]} == {"torch_model", "dalle"}
    finally:
        await server.stop()


async def test_trtllm_metrics_401_is_auth_signal_and_key_retry_matches() -> None:
    key = "sk-admin"

    async def metrics(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.Response(text=TRTLLM_METRICS)

    app = web.Application()
    app.router.add_get("/version", _json_handler({"version": "1.0.0"}))
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("trtllm",))
        (anonymous,) = payload["servers"]
        assert anonymous["kind"] == "trtllm"
        assert anonymous["auth_required"] is True

        prober = ServicesProber(
            targets=(ScanTarget(port=server.port, kinds=("trtllm",)),),
            litellm_key=key,
        )
        try:
            keyed_payload = await prober.scan_once()
        finally:
            await prober.stop()
        (record,) = keyed_payload["servers"]
        assert record["kind"] == "trtllm"
        assert record["auth_required"] is False
        assert record["version"] == "1.0.0"
    finally:
        await server.stop()


async def test_auth_gated_metrics_refresh_retries_with_key_and_populates_block() -> None:
    key = "sk-admin"
    metrics_body = (
        'vllm:prompt_tokens_total{model_name="m"} 1.5e+03\n'
        'vllm:generation_tokens_total{model_name="m"} 25\n'
    )
    seen_auth: list[str | None] = []

    async def metrics(request: web.Request) -> web.Response:
        seen_auth.append(request.headers.get("Authorization"))
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.Response(text=metrics_body)

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/version", _json_handler({"version": "0.11.2"}))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=server.port, kinds=("vllm",)),),
            metrics=MetricsScraper(),
            litellm_key=key,
        )
        try:
            payload = await prober.scan_once()
            (record,) = payload["servers"]
            assert record["kind"] == "vllm"
            assert record["auth_required"] is False
            assert "metrics" not in record

            seen_auth.clear()  # focus on the dedicated metrics refresh
            await prober.refresh_metrics()
            # Anonymous first, keyed only after the 401 challenge.
            assert seen_auth[0] is None
            assert seen_auth[1] == f"Bearer {key}"
            block = record["metrics"]
            assert block["prompt_tokens"] == 1500.0
            assert block["completion_tokens"] == 25.0
            assert block["tokens_total"] == 1525.0
            assert prober._metrics_blocks[("vllm", server.port)] == block
        finally:
            await prober.stop()
    finally:
        await server.stop()


async def test_open_metrics_refresh_does_not_send_bearer_key() -> None:
    key = "sk-admin"
    seen_auth: list[str | None] = []

    async def metrics(request: web.Request) -> web.Response:
        seen_auth.append(request.headers.get("Authorization"))
        return web.Response(
            text='vllm:prompt_tokens_total{model_name="m"} 10\n'
            'vllm:generation_tokens_total{model_name="m"} 2\n'
        )

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/version", _json_handler({"version": "0.11.2"}))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=server.port, kinds=("vllm",)),),
            metrics=MetricsScraper(),
            litellm_key=key,
        )
        try:
            await prober.scan_once()
            await prober.refresh_metrics()
            (record,) = prober.snapshot()["servers"]
            assert record["metrics"]["prompt_tokens"] == 10.0
        finally:
            await prober.stop()
        assert seen_auth  # the endpoint was scraped
        assert all(auth is None for auth in seen_auth)
    finally:
        await server.stop()


async def test_open_metrics_auth_gated_health_live_retries_with_key() -> None:
    key = "sk-admin"
    metrics_body = "tensorfold:prompt_tokens_total 10\ntensorfold:generation_tokens_total 2\n"
    seen_metrics: list[str | None] = []
    seen_health: list[str | None] = []

    async def metrics(request: web.Request) -> web.Response:
        seen_metrics.append(request.headers.get("Authorization"))
        return web.Response(text=metrics_body)

    async def health(request: web.Request) -> web.Response:
        seen_health.append(request.headers.get("Authorization"))
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.json_response(
            {
                **TENSORFOLD_HEALTH,
                "live": {
                    "decode_tokens_per_second": 7.5,
                    "prefill_tokens_per_second": 2.5,
                },
            }
        )

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/health", health)
    app.router.add_get("/v1/models", _json_handler(TENSORFOLD_MODELS))
    server = await _serve(app)
    try:
        prober = ServicesProber(
            targets=(
                ScanTarget(
                    port=server.port,
                    kinds=("tensorfold",),
                ),
            ),
            metrics=MetricsScraper(),
            litellm_key=key,
        )
        try:
            await prober.scan_once()
            seen_metrics.clear()
            seen_health.clear()
            await prober.refresh_metrics()
            (record,) = prober.snapshot()["servers"]
            assert record["kind"] == "tensorfold"
            assert record["metrics"]["prompt_tokens"] == 10.0
            assert record["metrics"]["live"]["decode_tps"] == 7.5
            assert record["metrics"]["live"]["prefill_tps"] == 2.5
        finally:
            await prober.stop()
        # The open /metrics scrape stayed anonymous; /health challenged and
        # then retried once with the configured key.
        assert seen_metrics and all(auth is None for auth in seen_metrics)
        assert seen_health[:2] == [None, f"Bearer {key}"]
    finally:
        await server.stop()


async def test_auth_gated_metrics_without_key_stays_honest_auth_required() -> None:
    async def metrics(_: web.Request) -> web.Response:
        return web.json_response({"error": "auth"}, status=401)

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/version", _json_handler({"version": "0.11.2"}))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        scraper = MetricsScraper()
        prober = ServicesProber(
            targets=(ScanTarget(port=server.port, kinds=("vllm",)),),
            metrics=scraper,
        )
        try:
            payload = await prober.scan_once()
            (record,) = payload["servers"]
            await prober.refresh_metrics()
            assert record["kind"] == "vllm"
            assert record["auth_required"] is True
            assert "metrics" not in record
            assert scraper.outcome("vllm", server.port) == "auth_required"
        finally:
            await prober.stop()
    finally:
        await server.stop()


async def test_metrics_key_retry_redirect_does_not_leak_bearer() -> None:
    key = "sk-admin"
    observed: list[dict[str, str]] = []
    guarded = False

    async def external_handler(request: web.Request) -> web.Response:
        observed.append(dict(request.headers))
        return web.Response(text="redirected")

    external_app = web.Application()
    external_app.router.add_get("/leak", external_handler)
    external = await _serve(external_app)
    target = f"http://{LOOPBACK_HOST}:{external.port}/leak"

    async def metrics(request: web.Request) -> web.Response:
        if not guarded:
            return web.Response(
                text='vllm:prompt_tokens_total{model_name="m"} 10\n'
                'vllm:generation_tokens_total{model_name="m"} 2\n'
            )
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.Response(status=307, headers={"Location": target})

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/version", _json_handler({"version": "0.11.2"}))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    prober = ServicesProber(
        targets=(ScanTarget(port=server.port, kinds=("vllm",)),),
        metrics=MetricsScraper(),
        litellm_key=key,
    )
    try:
        payload = await prober.scan_once()
        (record,) = payload["servers"]
        assert record["kind"] == "vllm"
        guarded = True
        await prober.refresh_metrics()
        assert observed == []
        assert "metrics" not in record
    finally:
        await prober.stop()
        await server.stop()
        await external.stop()


async def test_triton_repository_post_redirect_not_followed() -> None:
    hits: list[str] = []

    async def external_handler(request: web.Request) -> web.Response:
        hits.append(str(request.rel_url))
        return web.json_response(TRITON_INDEX)

    external_app = web.Application()
    external_app.router.add_post("/redirected", external_handler)
    external = await _serve(external_app)
    target = f"http://{LOOPBACK_HOST}:{external.port}/redirected"

    async def index(_request: web.Request) -> web.Response:
        return web.Response(status=307, headers={"Location": target})

    app = web.Application()
    app.router.add_get("/v2/health/ready", _text_handler(""))
    app.router.add_post("/v2/repository/index", index)
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("triton",))
        assert hits == []
        (record,) = payload["servers"]
        assert record["kind"] == "triton"
        assert record["models"] == []
    finally:
        await server.stop()
        await external.stop()


async def test_triton_repository_index_post_sends_empty_json_object() -> None:
    captured: dict[str, Any] = {}

    async def index(request: web.Request) -> web.Response:
        captured["content_type"] = request.headers.get("Content-Type", "")
        captured["body"] = await request.json()
        return web.json_response(TRITON_INDEX)

    app = web.Application()
    app.router.add_get("/v2/health/ready", _text_handler(""))
    app.router.add_post("/v2/repository/index", index)
    server = await _serve(app)
    try:
        payload = await _scan_once(server.port, ("triton",))
        assert captured["body"] == {}
        assert str(captured["content_type"]).startswith("application/json")
        (record,) = payload["servers"]
        assert record["kind"] == "triton"
        assert {model["id"] for model in record["models"]} == {"torch_model", "dalle"}
    finally:
        await server.stop()


async def test_metrics_loop_runs_decoupled_from_scan() -> None:
    # start() runs BOTH loops: the scan caches the record, the metrics loop
    # fills the counters on its own cadence (first cycle immediate).
    metrics_body = (
        'vllm:prompt_tokens_total{model_name="m"} 1.5e+03\n'
        'vllm:generation_tokens_total{model_name="m"} 0\n'
    )
    app = web.Application()
    app.router.add_get("/server_info", _json_handler(VLLM_SERVER_INFO))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    app.router.add_get("/metrics", _text_handler(metrics_body))
    server = await _serve(app)
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=server.port, kinds=("vllm",)),),
            metrics=MetricsScraper(),
            metrics_interval=5.0,
        )
        # Test-speed cadence: the loop re-reads ``metrics_interval`` every
        # tick, so overriding the attribute proves the decoupled refresh
        # without waiting out the production clamp (tested separately).
        prober.metrics_interval = 0.2
        await prober.start()
        try:
            payload = prober.snapshot()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and "metrics" not in (
                payload["servers"][0] if payload["servers"] else {}
            ):
                await asyncio.sleep(0.05)
                payload = prober.snapshot()
            (record,) = payload["servers"]
            assert record["kind"] == "vllm"
            assert record["metrics"]["prompt_tokens"] == 1500.0
            assert payload["meta"]["metrics_interval"] == 0.2
        finally:
            await prober.stop()
        assert not prober.running
    finally:
        await server.stop()


# --------------------------------------------------------------------------
# T13: shared validation, duplicate suppression, options persistence
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad_probe", "fragment"),
    [
        ({"name": "x", "port": True}, "port"),
        ({"name": "x", "port": 0}, "between 1 and 65535"),
        ({"name": "x", "port": 65536}, "between 1 and 65535"),
        ({"name": "x", "port": 70000}, "between 1 and 65535"),
        ({"name": "x", "port": 80, "path": "v1/models"}, "start with '/'"),
        ({"name": "x", "port": 80, "path": "/v1/models?x=1"}, "valid URL path"),
        ({"name": "x", "port": 80, "path": "/v1 models"}, "whitespace"),
    ],
)
def test_apply_options_rejects_invalid_probe_without_mutation(
    bad_probe: dict[str, Any], fragment: str
) -> None:
    prober = ServicesProber(custom_probes=[CustomProbe("keep", 999)])
    prober.apply_options({"services": {"extra_ports": [6001]}})
    with pytest.raises(ValueError, match=fragment):
        prober.apply_options({"services": {"probes": [bad_probe], "extra_ports": []}})
    # Invalid block is rejected before any state mutation.
    assert prober.custom_probes == (CustomProbe("keep", 999),)
    assert [target.port for target in prober.extra_targets] == [6001]


@pytest.mark.parametrize(
    ("bad_probes", "fragment"),
    [
        ([{"port": 80}], "name"),
        ([{"name": "", "port": 80}], "name"),
        ([{"name": 123, "port": 80}], "name"),
        (["garbage"], "objects"),
        ([None], "objects"),
        ([[]], "objects"),
    ],
)
def test_apply_options_rejects_malformed_probe_entries(
    bad_probes: list[Any], fragment: str
) -> None:
    prober = ServicesProber(custom_probes=[CustomProbe("keep", 999)])
    prober.apply_options({"services": {"extra_ports": [6001]}})
    with pytest.raises(ValueError, match=fragment):
        prober.apply_options({"services": {"probes": bad_probes, "extra_ports": []}})
    # Malformed probe blocks are rejected before mutation — the existing
    # probes and extra ports stay intact.
    assert prober.custom_probes == (CustomProbe("keep", 999),)
    assert [target.port for target in prober.extra_targets] == [6001]


@pytest.mark.parametrize("bad_interval", [True, False, "30", float("nan"), 10**400])
def test_apply_options_rejects_invalid_interval(bad_interval: object) -> None:
    prober = ServicesProber()
    with pytest.raises(ValueError, match=r"services\.interval"):
        prober.apply_options({"services": {"interval": bad_interval}})
    assert prober.interval == 60.0


@pytest.mark.parametrize("bad_interval", [True, False, "30", float("nan"), float("inf"), 10**400])
def test_apply_options_rejects_invalid_metrics_interval(bad_interval: object) -> None:
    prober = ServicesProber()
    with pytest.raises(ValueError, match=r"services\.metrics_interval"):
        prober.apply_options({"services": {"metrics_interval": bad_interval}})
    assert prober.metrics_interval == 2.0


def test_persisted_huge_int_options_degrade_to_defaults(tmp_path: Path) -> None:
    """A persisted huge-int interval must not raise during load."""
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    options_file = state_dir / "services-options.json"
    options_file.write_text(
        json.dumps({"services": {"interval": 10**400, "metrics_interval": 10**400}}),
        encoding="utf-8",
    )
    prober = ServicesProber(state_dir=state_dir)
    assert prober.interval == 60.0
    assert prober.metrics_interval == 2.0


async def test_custom_probe_on_default_port_yields_one_record() -> None:
    app = web.Application()
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=server.port, kinds=("ollama",)),),
            custom_probes=[CustomProbe("custom", server.port)],
        )
        try:
            payload = await prober.scan_once()
        finally:
            await prober.stop()
        (record,) = payload["servers"]  # exactly one record for the port
        assert record["kind"] == "custom"
        assert record["port"] == server.port
        assert record["models"] == [{"id": "meta-llama/Llama-3-8B-Instruct"}]
    finally:
        await server.stop()


def test_persisted_options_survive_restart(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    prober = ServicesProber(state_dir=state_dir)
    prober.apply_options(
        {
            "services": {
                "interval": 30,
                "metrics_interval": 15,
                "litellm_key": "sk-secret",
                "litellm_port": 4000,
                "extra_ports": [6001],
                "probes": [{"name": "jan", "port": 1337, "path": "/v1/models"}],
            }
        }
    )
    options_file = state_dir / "services-options.json"
    assert options_file.is_file()
    assert options_file.stat().st_mode & 0o777 == 0o600

    restarted = ServicesProber(state_dir=state_dir)
    assert restarted.interval == 30.0
    assert restarted.metrics_interval == 15.0
    assert restarted.litellm_key == "sk-secret"
    assert restarted.litellm_port == 4000
    assert [target.port for target in restarted.extra_targets] == [6001]
    assert restarted.custom_probes == (CustomProbe("jan", 1337, "/v1/models"),)


async def test_persisted_extra_port_survives_overlapping_custom_probe(
    tmp_path: Path,
) -> None:
    app = web.Application()
    app.router.add_get("/server_info", _json_handler(VLLM_SERVER_INFO))
    app.router.add_get("/v1/models", _json_handler(VLLM_MODELS))
    server = await _serve(app)
    try:
        state_dir = tmp_path / "state"
        prober = ServicesProber(targets=(), state_dir=state_dir)
        prober.apply_options(
            {
                "services": {
                    "extra_ports": [server.port],
                    "probes": [{"name": "jan", "port": server.port, "path": "/v1/models"}],
                }
            }
        )
        # Requested extra port is preserved independently of the custom probe.
        assert [target.port for target in prober.extra_targets] == [server.port]

        restarted = ServicesProber(targets=(), state_dir=state_dir)
        assert [target.port for target in restarted.extra_targets] == [server.port]
        assert restarted.custom_probes == (CustomProbe("jan", server.port, "/v1/models"),)
        try:
            # Overlap is suppressed at scan time: exactly one custom record.
            payload = await restarted.scan_once()
            (record,) = payload["servers"]
            assert record["kind"] == "jan"
            assert record["port"] == server.port

            restarted.apply_options({"services": {"probes": []}})
            effective = [target.port for target in restarted._effective_targets()]
            assert effective == [server.port]
            payload = await restarted.scan_once()
            (record,) = payload["servers"]
            assert record["kind"] == "vllm"
            assert record["port"] == server.port
        finally:
            await restarted.stop()
    finally:
        await server.stop()
