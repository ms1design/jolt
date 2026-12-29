"""Inference-services tests: the second slow coordinator, the
30 s port-flap grace, and the contract detection entity family
(presence/models/loaded per server).

Conversation agents are descoped (user requirement, 2026-12-13): the LLM
detection exists to serve the metrics read only — no conversation platform
exists, so this suite covers the detection layer alone.

Acceptance mapping:

- coordinator separation — services outage never touches the telemetry
  coordinator or its entities (``test_services_outage_*``).
- entity add/remove on server appear/vanish with grace — registry level
  (``test_service_entities_appear_vanish``) + the pure tracker unit tests.

The e2e tests patch ``SERVICES_GRACE_SECONDS`` to 0 (the platform reads the
module constant at sync construction) so the grace window does not eat the
test runtime; the grace semantics themselves are unit-tested with a scripted
clock.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.jolt import get_runtime_data
from custom_components.jolt.api import AgentPayloadError
from custom_components.jolt.const import SERVICES_ENDPOINT
from custom_components.jolt.services_coordinator import (
    ServerGraceTracker,
    ServerRecord,
    parse_services_payload,
    resolve_metrics_interval,
    resolve_services_interval,
)
from custom_components.jolt.services_entities import loaded_model_id
from tests.helpers import DEVICE_ID, agent_url, valid_status_payload
from tests.test_entities import (
    IDENTITY_PAYLOAD,
    OPTIONS,
    _registry_entries,
    _setup_entry,
    _state,
)

# ---------------------------------------------------------------- helpers --

SERVICES_URL = agent_url(SERVICES_ENDPOINT)


def services_payload(*servers: dict[str, Any]) -> dict[str, Any]:
    """A  payload from the given server records."""
    return {
        "servers": list(servers),
        "meta": {
            "interval": 60,
            "last_scan": "2026-12-12T00:00:00+00:00",
            "changes": 0,
        },
    }


def ollama_record(port: int = 11434, **overrides: Any) -> dict[str, Any]:
    """An OpenAI-compatible ollama record with two models (one loaded)."""
    record: dict[str, Any] = {
        "kind": "ollama",
        "port": port,
        "version": "0.5.7",
        "auth_required": False,
        "models": [
            {"id": "llama3", "loaded": True},
            {"id": "mistral", "loaded": False},
        ],
        "api": "openai",
    }
    record.update(overrides)
    return record


def mock_services(aioclient_mock: AiohttpClientMocker, holder: dict[str, Any]) -> None:
    """Register a services mock whose response reads the mutable holder.

    ``holder["payload"]`` / ``holder["status"]`` let a test flip the served
    scan between refreshes without re-registering (the mocker matches the
    first registration and never consumes it).
    """

    async def _side_effect(
        method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            method="get",
            url=url,
            status=int(holder.get("status", 200)),
            json=dict(holder["payload"]),
        )

    aioclient_mock.get(SERVICES_URL, side_effect=_side_effect)


async def _setup_services_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    holder: dict[str, Any],
    **kwargs: Any,
) -> Any:
    """Set up the entry with a services scan wired through the holder."""
    mock_services(aioclient_mock, holder)
    return await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=valid_status_payload(),
        identity_payload=IDENTITY_PAYLOAD,
        **kwargs,
    )


def _registry_by_suffix(hass: HomeAssistant, entry: Any) -> dict[str, Any]:
    """Registry entries keyed by unique_id (test_entities helper)."""
    return _registry_entries(hass, entry)


# ------------------------------------------------------- pure unit tests --


class _Clock:
    """Scripted monotonic clock for the grace tracker."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _record(kind: str = "ollama", port: int = 11434) -> ServerRecord:
    return ServerRecord(
        kind=kind,
        port=port,
        version=None,
        auth_required=False,
        models=({"id": "llama3"},),
        api="openai",
    )


def test_resolve_services_interval_default_and_clamp() -> None:
    """Default 60 s; clamped to 30–600 s; garbage/NaN fall back."""
    assert resolve_services_interval({}) == 60.0
    assert resolve_services_interval({"services_scan_interval": 5}) == 30.0
    assert resolve_services_interval({"services_scan_interval": 9999}) == 600.0
    assert resolve_services_interval({"services_scan_interval": 120}) == 120.0
    assert resolve_services_interval({"services_scan_interval": "garbage"}) == 60.0
    assert resolve_services_interval({"services_scan_interval": float("nan")}) == 60.0
    assert resolve_services_interval({"services_scan_interval": 10**400}) == 60.0


def test_resolve_metrics_interval_default_and_clamp() -> None:
    """Default 5 s; clamped to 1–60 s; bools/garbage/NaN fall back."""
    assert resolve_metrics_interval({}) == 5.0
    assert resolve_metrics_interval({"metrics_interval": 1}) == 1.0
    assert resolve_metrics_interval({"metrics_interval": 0.5}) == 1.0
    assert resolve_metrics_interval({"metrics_interval": 120}) == 60.0
    assert resolve_metrics_interval({"metrics_interval": 15}) == 15.0
    # Explicit stored user values keep their stored value (no silent backfill).
    assert resolve_metrics_interval({"metrics_interval": 10}) == 10.0
    assert resolve_metrics_interval({"metrics_interval": True}) == 5.0
    assert resolve_metrics_interval({"metrics_interval": False}) == 5.0
    assert resolve_metrics_interval({"metrics_interval": "garbage"}) == 5.0
    assert resolve_metrics_interval({"metrics_interval": float("nan")}) == 5.0
    assert resolve_metrics_interval({"metrics_interval": float("inf")}) == 5.0
    assert resolve_metrics_interval({"metrics_interval": 10**400}) == 5.0


def test_parse_services_payload_typed() -> None:
    """The payload parses into typed records; malformed rows skip."""
    snapshot = parse_services_payload(services_payload(ollama_record()))
    (server,) = snapshot.servers
    assert server.key == ("ollama", 11434)
    assert server.api == "openai"
    assert server.auth_required is False
    assert [model["id"] for model in server.models] == ["llama3", "mistral"]
    assert loaded_model_id(server) == "llama3"
    assert snapshot.meta["interval"] == 60

    # A missing servers list is a contract violation; a malformed row skips.
    with pytest.raises(AgentPayloadError, match="servers"):
        parse_services_payload({"meta": {}})
    snapshot = parse_services_payload({"servers": [{"kind": "x"}, "junk"]})
    assert snapshot.servers == ()


def test_grace_tracker_add_grace() -> None:
    """A server gains entities only after the 30 s present-grace (port-flap)."""
    clock = _Clock()
    tracker = ServerGraceTracker(grace=30.0, now=clock)
    record = _record()

    decision = tracker.sync([record])
    assert decision.entities == {}
    assert decision.newly_confirmed == frozenset()

    clock.advance(29.9)
    assert tracker.sync([record]).entities == {}

    clock.advance(0.2)
    decision = tracker.sync([record])
    assert record.key in decision.entities
    assert decision.newly_confirmed == frozenset({record.key})


def test_grace_tracker_remove_grace() -> None:
    """Entities survive a disappearance for one grace window, then go."""
    clock = _Clock()
    tracker = ServerGraceTracker(grace=30.0, now=clock)
    record = _record()
    tracker.sync([record])  # t=0: first seen
    clock.advance(30.0)
    decision = tracker.sync([record])  # t=30: confirmed
    assert record.key in decision.entities

    clock.advance(1.0)  # t=31: vanishes
    decision = tracker.sync([])
    assert record.key in decision.entities  # still within the remove grace
    assert decision.removed == frozenset()

    clock.advance(29.0)  # t=60: still inside the window
    assert record.key in tracker.sync([]).entities

    clock.advance(1.0)  # t=61: grace expired
    decision = tracker.sync([])
    assert decision.removed == frozenset({record.key})
    assert record.key not in decision.entities


def test_grace_tracker_flaps_never_spawn_and_never_drop() -> None:
    """A pre-grace flap never spawns; a post-active reappearance cancels removal."""
    clock = _Clock()
    tracker = ServerGraceTracker(grace=30.0, now=clock)
    record = _record()

    # Appears, flaps away before the add grace: no entity, no removal event.
    tracker.sync([record])
    clock.advance(10.0)
    decision = tracker.sync([])
    assert decision.entities == {}
    assert decision.removed == frozenset()

    # Confirmed, then flaps: reappearing within the remove grace keeps it.
    clock.advance(30.0)
    assert record.key in tracker.sync([record]).entities
    clock.advance(5.0)
    assert tracker.sync([]).entities  # absent-grace keeps the entity
    clock.advance(1.0)
    decision = tracker.sync([record])
    assert record.key in decision.entities
    assert decision.removed == frozenset()


def test_grace_tracker_model_refresh_without_recreation() -> None:
    """Model-list changes update the record in place — no entity churn."""
    clock = _Clock()
    tracker = ServerGraceTracker(grace=30.0, now=clock)
    tracker.sync([_record()])  # t=0: first seen
    clock.advance(30.0)
    first = tracker.sync([_record()]).entities[("ollama", 11434)]

    updated = ServerRecord(
        kind="ollama",
        port=11434,
        version="0.6.0",
        auth_required=False,
        models=({"id": "llama3"}, {"id": "mistral"}),
        api="openai",
    )
    clock.advance(60.0)
    decision = tracker.sync([updated])
    assert decision.removed == frozenset()
    assert decision.newly_confirmed == frozenset()
    assert decision.entities[("ollama", 11434)].models == updated.models
    assert first is not decision.entities[("ollama", 11434)]


# ------------------------------------------------- coordinator separation --


async def test_services_outage_never_touches_telemetry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A services outage is NOT a telemetry gap (/).

    The services coordinator fails (HTTP 500) while the telemetry
    coordinator keeps its snapshot and availability; telemetry entities
    stay in their states and the entry stays loaded.
    """
    holder: dict[str, Any] = {"payload": services_payload(ollama_record())}
    entry = await _setup_services_entry(hass, aioclient_mock, holder)
    runtime = get_runtime_data(entry)
    services = runtime.services
    assert services is not None
    telemetry = runtime.coordinator

    assert telemetry.available
    assert services.available
    assert services.data is not None
    assert services.data.servers[0].key == ("ollama", 11434)

    holder["status"] = 500
    await services.async_refresh()
    await hass.async_block_till_done()

    # The services side failed...
    assert not services.last_update_success
    assert entry.state is ConfigEntryState.LOADED
    # ...and the telemetry side never noticed: same data, still available.
    assert telemetry.available
    assert telemetry.data is not None
    assert telemetry.data.sections["cpu"] == {"total": {"user": 12.5}}
    cpu_state = _state(hass, entry, "cpu_utilization")
    assert cpu_state is not None
    assert cpu_state.state == "12.5"


# ------------------------------------------------ entity add/remove (grace) --


async def test_service_entities_appear_vanish(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Servers appearing/vanishing adjust the entity set (30 s grace = 0 here).

    The grace window itself is unit-tested above; with it patched to zero
    the registry-level reconciliation is exercised end to end: a served
    server grows binary sensor + models sensor + loaded-model sensor; a
    vanishing one loses them all.
    """
    monkeypatch.setattr(
        "custom_components.jolt.services_entities.SERVICES_GRACE_SECONDS", 0.0
    )
    holder: dict[str, Any] = {"payload": services_payload(ollama_record(port=11434))}
    entry = await _setup_services_entry(hass, aioclient_mock, holder)
    runtime = get_runtime_data(entry)
    services = runtime.services
    assert services is not None

    appeared = _registry_by_suffix(hass, entry)
    suffixes = {
        "llm_ollama_11434",  # binary sensor
        "llm_ollama_11434_models",
        "llm_ollama_11434_loaded_model",
    }
    unique_ids = {f"{DEVICE_ID}-{suffix}" for suffix in suffixes}
    assert unique_ids <= set(appeared)

    # The models sensor counts; the loaded-model sensor names the loaded one.
    models_reg = appeared[f"{DEVICE_ID}-llm_ollama_11434_models"]
    assert models_reg.entity_id is not None
    state = hass.states.get(models_reg.entity_id)
    assert state is not None
    assert state.state == "2"
    assert state.attributes["models"][0]["id"] == "llama3"

    # The server vanishes -> every one of its entities goes with it.
    holder["payload"] = services_payload()
    await services.async_refresh()
    await hass.async_block_till_done()

    vanished = _registry_by_suffix(hass, entry)
    assert not (unique_ids & set(vanished))
    for unique_id in unique_ids:
        reg = appeared[unique_id]
        assert reg.entity_id is not None
        assert hass.states.get(reg.entity_id) is None


async def test_round14_loaded_model_gate_matrix(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """the loaded-model row exists ONLY for kinds with real
    load/unload semantics — ollama (``/api/ps``) and triton (repository
    ``state``). vllm (served == loaded, static) and litellm (proxy, always
    None) get no row; their other services rows stay untouched."""
    monkeypatch.setattr(
        "custom_components.jolt.services_entities.SERVICES_GRACE_SECONDS", 0.0
    )
    vllm = {
        "kind": "vllm",
        "port": 6001,
        "version": "0.6.4",
        "auth_required": False,
        "models": [{"id": "qwen"}],
        "api": "openai",
    }
    litellm = {
        "kind": "litellm",
        "port": 8000,
        "version": None,
        "auth_required": False,
        "models": [{"id": "gpt-4o"}],
        "api": "openai",
    }
    triton = {
        "kind": "triton",
        "port": 8001,
        "version": None,
        "auth_required": False,
        "models": [
            {"id": "torch_model", "state": "READY", "versions": ["1"]},
            {"id": "dalle", "state": "UNAVAILABLE"},
        ],
        "api": "kserve",
    }
    holder: dict[str, Any] = {
        "payload": services_payload(ollama_record(), vllm, litellm, triton)
    }
    entry = await _setup_services_entry(hass, aioclient_mock, holder)
    appeared = _registry_by_suffix(hass, entry)

    # Capable kinds: the row exists (the entity is disabled-by-default, so
    # the naming semantics live in the ``loaded_model_id`` unit tests).
    for suffix in ("llm_ollama_11434_loaded_model", "llm_triton_8001_loaded_model"):
        reg = appeared.get(f"{DEVICE_ID}-{suffix}")
        assert reg is not None and reg.entity_id is not None, suffix

    # Non-capable kinds: no loaded-model row — everything else stays.
    for suffix in ("llm_vllm_6001_loaded_model", "llm_litellm_8000_loaded_model"):
        assert f"{DEVICE_ID}-{suffix}" not in appeared, suffix
    for suffix in (
        "llm_ollama_11434_models",
        "llm_vllm_6001_models",
        "llm_litellm_8000_models",
    ):
        assert f"{DEVICE_ID}-{suffix}" in appeared, suffix


async def test_services_setup_sweeps_stale_llm_registry_rows(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A re-classified/retired server's llm rows do not linger in the registry.

    Setup-time sweep: rows whose ``(kind, port)`` is absent from the current
    snapshot (e.g. an ``unknown`` row re-detected as ``vllm``) are removed;
    rows of live servers and legacy port-less rows stay untouched.
    """
    from homeassistant.helpers import entity_registry as er

    from custom_components.jolt.const import DOMAIN

    monkeypatch.setattr(
        "custom_components.jolt.services_entities.SERVICES_GRACE_SECONDS", 0.0
    )
    stale_unknown = {
        "kind": "unknown",
        "port": 8001,
        "version": None,
        "auth_required": False,
        "models": [],
        "api": "unknown",
    }
    holder: dict[str, Any] = {
        "payload": services_payload(ollama_record(11434), stale_unknown)
    }
    entry = await _setup_services_entry(hass, aioclient_mock, holder)
    appeared = _registry_by_suffix(hass, entry)
    assert f"{DEVICE_ID}-llm_unknown_8001_models" in appeared
    assert f"{DEVICE_ID}-llm_ollama_11434_models" in appeared

    # Seed a legacy port-less row — the sweep must leave it alone.
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor", DOMAIN, f"{DEVICE_ID}-llm_legacykind", config_entry=entry
    )

    # Re-scan: 8001 is now vllm; unknown rows must disappear on reload.
    vllm_8001 = {
        "kind": "vllm",
        "port": 8001,
        "version": "0.33.0",
        "auth_required": False,
        "models": [{"id": "google/embeddinggemma-2"}],
        "api": "openai",
    }
    holder["payload"] = services_payload(ollama_record(11434), vllm_8001)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    current = _registry_by_suffix(hass, entry)
    for suffix in (
        "llm_unknown_8001",
        "llm_unknown_8001_models",
        "llm_unknown_8001_tokens_per_second",
    ):
        assert f"{DEVICE_ID}-{suffix}" not in current, suffix
    assert f"{DEVICE_ID}-llm_vllm_8001_models" in current
    assert f"{DEVICE_ID}-llm_ollama_11434_models" in current
    assert f"{DEVICE_ID}-llm_legacykind" in current


async def test_services_scan_disabled_creates_no_coordinator(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """``services_scan_enabled: False`` creates NO
    ServicesCoordinator — the toggle is honoured, and the platforms degrade
    gracefully on ``runtime.services is None`` (no llm entities, entry still
    loads on telemetry)."""
    entry = await _setup_services_entry(
        hass,
        aioclient_mock,
        {},
        options={**OPTIONS, "services_scan_enabled": False},
    )
    runtime = get_runtime_data(entry)
    assert runtime.services is None
    llm_suffixes = [
        unique_id
        for unique_id in _registry_by_suffix(hass, entry)
        if "-llm_" in unique_id
    ]
    assert llm_suffixes == []
    # Telemetry is untouched: the cpu entity still renders.
    assert f"{DEVICE_ID}-cpu_utilization" in _registry_by_suffix(hass, entry)


def test_loaded_model_id_full_matrix() -> None:
    """Every branch of the loaded-model resolution."""
    from custom_components.jolt.services_entities import loaded_model_id

    assert loaded_model_id(None) is None

    # proxy: no resident weights — honest unknown
    litellm = ServerRecord(
        kind="litellm",
        port=1,
        version=None,
        auth_required=False,
        models=(),
        api="openai",
    )
    assert loaded_model_id(litellm) is None

    # vllm: first well-formed id wins, malformed entries skipped
    vllm_hit = ServerRecord(
        kind="vllm",
        port=2,
        version=None,
        auth_required=False,
        models=("junk", {"id": 42}, {"id": "qwen", "loaded": True}),
        api="openai",
    )
    assert loaded_model_id(vllm_hit) == "qwen"

    vllm_empty = ServerRecord(
        kind="vllm", port=3, version=None, auth_required=False, models=(), api="openai"
    )

    assert loaded_model_id(vllm_empty) is None

    # ollama-family: loaded flag or trason READY state
    ollama_loaded = ServerRecord(
        kind="ollama",
        port=4,
        version=None,
        auth_required=False,
        models=({"id": "a"}, {"id": "b", "loaded": True}),
        api="openai",
    )
    assert loaded_model_id(ollama_loaded) == "b"

    triton_ready = ServerRecord(
        kind="triton",
        port=5,
        version=None,
        auth_required=False,
        models=({"id": "a"}, {"id": "b", "state": "READY"}),
        api="http",
    )
    assert loaded_model_id(triton_ready) == "b"

    nothing = ServerRecord(
        kind="ollama",
        port=6,
        version=None,
        auth_required=False,
        models=(),
        api="openai",
    )
    assert loaded_model_id(nothing) is None


def test_parse_services_payload_malformed_deep() -> None:
    """The defensive mirror: non-object payloads and junk rows skip."""
    from custom_components.jolt.api import AgentPayloadError
    from custom_components.jolt.services_coordinator import parse_services_payload

    with pytest.raises(AgentPayloadError):
        parse_services_payload("not an object")
    with pytest.raises(AgentPayloadError):
        parse_services_payload({"servers": "nope"})
    # junk rows skip; bool ports are not ports
    snapshot = parse_services_payload(
        {
            "servers": [
                "junk",
                {"kind": ""},
                {"kind": "ollama", "port": True},
                ollama_record(port=9000),
            ]
        }
    )
    (only,) = snapshot.servers
    assert only.key == ("ollama", 9000)


def test_find_record_helpers_none_paths() -> None:
    """The lookup helpers: empty snapshot and miss paths."""
    from custom_components.jolt.services_coordinator import (
        find_record,
        find_record_by_kind,
    )

    assert find_record(None, "ollama", 1) is None
    assert find_record_by_kind(None, "ollama") is None
    snapshot = parse_services_payload(services_payload(ollama_record(port=9001)))
    assert find_record(snapshot, "vllm", 9001) is None
    assert find_record_by_kind(snapshot, "vllm") is None
    assert find_record(snapshot, "ollama", 9001) is not None
    assert find_record_by_kind(snapshot, "ollama") is not None
