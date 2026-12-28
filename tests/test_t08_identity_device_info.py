"""T08 regressions: identity refresh preservation, live device info, registry."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import Undefined
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.jolt import (
    _applied_capabilities,
    _async_options_updated,
    _async_refresh_identity,
    _identity_capabilities_signature,
    _setup_generations,
    get_runtime_data,
)
from custom_components.jolt.cluster import (
    ClusterIdentity,
    parse_cluster_identity,
)
from custom_components.jolt.const import IDENTITY_ENDPOINT
from custom_components.jolt.coordinator import JetsonCoordinator
from custom_components.jolt.entity import build_device_info
from custom_components.jolt.sensor import CpuUtilizationSensor
from tests.helpers import DEVICE_ID, STATUS_URL, agent_url
from tests.test_entities import (
    IDENTITY_PAYLOAD,
    _device,
    _registry_entries,
    _setup_entry,
    full_jtop_status_payload,
)
from tests.test_services_ha import mock_services, ollama_record, services_payload

REPO_ROOT = Path(__file__).resolve().parent.parent
CLIENT_DIR = REPO_ROOT / "client"
if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

from jolt_agent.identity import fallback_identity  # noqa: E402


class _EmptyIdentityApi:
    """Agent mock whose ``/identity`` fetch fails (empty payload)."""

    async def get_json(self, endpoint: str) -> dict[str, Any]:
        return {}


class _RaisingIdentityApi:
    """Agent mock whose ``/identity`` fetch raises."""

    async def get_json(self, endpoint: str) -> dict[str, Any]:
        raise OSError("identity unavailable")


class _PayloadIdentityApi:
    """Agent mock serving one fixed identity payload."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    async def get_json(self, endpoint: str) -> dict[str, Any]:
        return self._payload


def _register_dynamic_identity(
    aioclient_mock: AiohttpClientMocker,
    holder: dict[str, Any],
) -> None:
    """Register ``/identity`` from a mutable holder (first match wins)."""

    async def _side_effect(
        method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        if holder.get("status", 200) != 200:
            return AiohttpClientMockResponse(
                method="get",
                url=url,
                status=int(holder["status"]),
                json={"code": "unavailable", "message": "identity unavailable"},
            )
        return AiohttpClientMockResponse(
            method="get", url=url, json=dict(holder["payload"])
        )

    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), side_effect=_side_effect)


def _register_dynamic_status(
    aioclient_mock: AiohttpClientMocker,
    holder: dict[str, Any],
) -> None:
    """Register ``/status`` from a mutable holder (first match wins)."""

    async def _side_effect(
        method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            method="get",
            url=url,
            status=int(holder.get("status", 200)),
            json=dict(holder["payload"]),
        )

    aioclient_mock.get(STATUS_URL, side_effect=_side_effect)


def _counting_reload(hass: HomeAssistant, monkeypatch: Any) -> list[str]:
    """Wrap ``async_reload`` to record every call while still reloading for real."""
    original_reload = hass.config_entries.async_reload
    reloads: list[str] = []

    async def _reload(entry_id: str) -> bool:
        reloads.append(entry_id)
        return await original_reload(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_reload", _reload)
    return reloads


async def test_failed_identity_refresh_preserves_identity_and_live_reader(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A failed ``/identity`` refresh leaves the live identity intact."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    runtime = get_runtime_data(entry)
    previous = dict(runtime.identity)
    sensor = CpuUtilizationSensor(
        runtime.coordinator,
        device_id=DEVICE_ID,
        identity=previous,
        suffix="cpu_utilization",
    )

    await _async_refresh_identity(hass, entry, _EmptyIdentityApi())  # type: ignore[arg-type]
    assert dict(runtime.identity) == previous
    assert runtime.identity["module"] == IDENTITY_PAYLOAD["module"]
    assert sensor.live_identity["module"] == IDENTITY_PAYLOAD["module"]
    assert sensor.device_info.name == IDENTITY_PAYLOAD["module"]

    await _async_refresh_identity(hass, entry, _RaisingIdentityApi())  # type: ignore[arg-type]
    assert dict(runtime.identity) == previous
    assert sensor.device_info.name == IDENTITY_PAYLOAD["module"]


async def test_sparse_fallback_identity_refresh_preserves_known_identity(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Degraded-boot fallback must not wipe known runtime identity/device info."""
    populated = dict(
        IDENTITY_PAYLOAD,
        hostname="dgx-spark-test",
        memory_total_gib=127.9,
        cluster={
            "score": 6,
            "signals": {"qsfp_200g_link": ["enp1s0"]},
            "peers": ["10.20.0.2"],
            "eligible": True,
        },
    )
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=full_jtop_status_payload(),
        identity_payload=populated,
    )
    runtime = get_runtime_data(entry)
    before = dict(runtime.identity)
    before_cluster = parse_cluster_identity(runtime.identity)
    assert before_cluster == ClusterIdentity(
        score=6, peers=("10.20.0.2",), eligible=True
    )
    before_device = _device(hass, entry)
    sensor = CpuUtilizationSensor(
        runtime.coordinator,
        device_id=DEVICE_ID,
        identity=before,
        suffix="cpu_utilization",
    )

    # /identity serving the agent's degraded-boot fallback: hardware fields
    # None, sources == [], plus the app-layer rev/capabilities additions.
    fallback = fallback_identity(device_id=DEVICE_ID)
    fallback["rev"] = 2
    fallback["capabilities"] = dict(IDENTITY_PAYLOAD["capabilities"])
    assert fallback["sources"] == []
    assert fallback["module"] is None and fallback["model"] is None

    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(fallback),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()

    for key in ("module", "model", "serial", "p_number", "hostname", "sources"):
        assert runtime.identity[key] == populated[key]
    assert runtime.identity["cluster"] == populated["cluster"]
    assert parse_cluster_identity(runtime.identity) == before_cluster
    assert sensor.live_identity["module"] == populated["module"]
    assert sensor.device_info.name == populated["module"]
    assert sensor.device_info.serial_number == populated["serial"]
    device = _device(hass, entry)
    assert device.name == before_device.name
    assert device.model == before_device.model
    assert device.serial_number == before_device.serial_number
    assert device.sw_version == before_device.sw_version
    assert device.hw_version == before_device.hw_version

    # A later substantive identity still replaces/updates everything.
    refreshed = dict(
        IDENTITY_PAYLOAD,
        module="NVIDIA Jetson AGX Orin",
        model="NVIDIA AGX Orin",
        serial="NEW-SERIAL",
        p_number="p3701-0000",
        hostname="spark-refreshed",
        cluster={
            "score": 8,
            "signals": {"qsfp_200g_link": ["enp2s0"]},
            "peers": ["10.20.0.3"],
            "eligible": True,
        },
    )
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(refreshed),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()

    assert dict(runtime.identity) == refreshed
    assert runtime.identity["module"] == "NVIDIA Jetson AGX Orin"
    assert runtime.identity["serial"] == "NEW-SERIAL"
    assert runtime.identity["hostname"] == "spark-refreshed"
    assert parse_cluster_identity(runtime.identity) == ClusterIdentity(
        score=8, peers=("10.20.0.3",), eligible=True
    )
    assert sensor.device_info.name == "NVIDIA Jetson AGX Orin"
    assert sensor.device_info.serial_number == "NEW-SERIAL"
    device = _device(hass, entry)
    assert device.name == "NVIDIA Jetson AGX Orin"
    assert device.model == "Jetson AGX Orin p3701-0000"
    assert device.serial_number == "NEW-SERIAL"


async def test_sparse_fallback_refreshes_operational_metadata_and_reloads(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """Sparse fallback still applies changed capabilities/agent version."""
    populated = dict(
        IDENTITY_PAYLOAD,
        hostname="dgx-spark-test",
        memory_total_gib=127.9,
        cluster={
            "score": 6,
            "signals": {"qsfp_200g_link": ["enp1s0"]},
            "peers": ["10.20.0.2"],
            "eligible": True,
        },
    )
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=full_jtop_status_payload(),
        identity_payload=populated,
    )
    runtime = get_runtime_data(entry)
    before = dict(runtime.identity)
    before_cluster = parse_cluster_identity(runtime.identity)
    reloads: list[str] = []

    async def _fake_reload(entry_id: str) -> bool:
        reloads.append(entry_id)
        return True

    monkeypatch.setattr(hass.config_entries, "async_reload", _fake_reload)
    caps_a = dict(IDENTITY_PAYLOAD["capabilities"])
    caps_b = {**caps_a, "controls": ["fan"]}

    fallback = fallback_identity(device_id=DEVICE_ID)
    fallback["rev"] = 7
    fallback["capabilities"] = caps_b
    fallback["agent"] = "9.9.9"
    fallback["agent_semver"] = "9.9.9"

    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(fallback),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()

    assert reloads == [entry.entry_id]
    assert runtime.identity["capabilities"] == caps_b
    assert runtime.identity["rev"] == 7
    assert runtime.identity["agent"] == "9.9.9"
    assert runtime.identity["agent_semver"] == "9.9.9"
    assert _identity_capabilities_signature(runtime.identity) == (
        _identity_capabilities_signature({"capabilities": caps_b})
    )
    for key in ("module", "model", "serial", "p_number", "hostname", "sources"):
        assert runtime.identity[key] == before[key]
    assert parse_cluster_identity(runtime.identity) == before_cluster

    # A repeated sparse notice with the same capability set is deduped.
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(fallback),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]


async def test_successful_identity_refresh_updates_live_entity_and_device(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Existing entities resolve live runtime identity, never a stale dict."""
    old_identity = dict(
        IDENTITY_PAYLOAD,
        module="NVIDIA Old Module",
        model="Old Model",
        serial="OLD-SERIAL",
    )
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=full_jtop_status_payload(),
        identity_payload=old_identity,
    )
    runtime = get_runtime_data(entry)
    captured_copy = dict(runtime.identity)
    sensor = CpuUtilizationSensor(
        runtime.coordinator,
        device_id=DEVICE_ID,
        identity=captured_copy,
        suffix="cpu_utilization",
    )
    assert sensor.device_info.name == "NVIDIA Old Module"

    new_identity = dict(
        IDENTITY_PAYLOAD,
        module="NVIDIA New Module",
        model="New Model",
        serial="NEW-SERIAL",
    )
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(new_identity),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()

    info = sensor.device_info
    assert info.name == "NVIDIA New Module"
    assert info.serial_number == "NEW-SERIAL"
    assert captured_copy["module"] == "NVIDIA Old Module"  # captured dict not mutated
    device = _device(hass, entry)
    assert device.name == "NVIDIA New Module"
    assert device.serial_number == "NEW-SERIAL"


async def test_registry_retains_fields_when_entity_reregisters_missing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Missing DeviceInfo fields stay Undefined and never clear the registry."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    before = _device(hass, entry)
    assert before.hw_version == "350-13767-3000 A00"
    assert before.model is not None
    assert before.serial_number is not None
    assert before.sw_version is not None
    assert before.name == IDENTITY_PAYLOAD["module"]

    missing_identity = build_device_info({}, None, DEVICE_ID)
    for field in ("name", "model", "serial_number", "sw_version", "hw_version"):
        assert getattr(missing_identity, field) is Undefined
    missing_board = build_device_info(IDENTITY_PAYLOAD, None, DEVICE_ID)
    assert missing_board.hw_version is Undefined

    registry = dr.async_get(hass)
    registry.async_get_or_create(
        config_entry_id=entry.entry_id, **missing_identity.as_dict()
    )
    registry.async_get_or_create(
        config_entry_id=entry.entry_id, **missing_board.as_dict()
    )

    after = _device(hass, entry)
    assert after.name == before.name
    assert after.model == before.model
    assert after.serial_number == before.serial_number
    assert after.sw_version == before.sw_version
    assert after.hw_version == before.hw_version


async def test_llm_service_entity_does_not_clear_hw_version(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A JetsonServicesEntity carries the telemetry board's ``hw_version``."""
    holder: dict[str, Any] = {"payload": services_payload(ollama_record())}
    mock_services(aioclient_mock, holder)
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )

    assert f"{DEVICE_ID}-llm_ollama_11434_models" in _registry_entries(hass, entry)
    device = _device(hass, entry)
    assert device.hw_version == "350-13767-3000 A00"
    assert device.name == IDENTITY_PAYLOAD["module"]
    assert device.serial_number == IDENTITY_PAYLOAD["serial"]


async def test_capability_change_triggers_one_bounded_reload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """A capability transition reloads once; repeated matching notices stay bounded."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    runtime = get_runtime_data(entry)
    reloads: list[str] = []

    async def _fake_reload(entry_id: str) -> bool:
        reloads.append(entry_id)
        return True

    monkeypatch.setattr(hass.config_entries, "async_reload", _fake_reload)

    caps_a = dict(IDENTITY_PAYLOAD["capabilities"])
    caps_b = {**caps_a, "controls": ["fan"]}
    caps_c = {**caps_a, "controls": ["fan", "nvpmodel"]}
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(dict(IDENTITY_PAYLOAD, capabilities=caps_b)),  # type: ignore[arg-type]
    )
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(dict(IDENTITY_PAYLOAD, capabilities=caps_c)),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]
    assert runtime.identity["capabilities"] == caps_c

    # A repeated notice carrying the already-applied capability set does not
    # start another reload loop.
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(dict(IDENTITY_PAYLOAD, capabilities=caps_c)),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]


async def test_coalesced_capabilities_reverse_transition_reloads_again(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """Coalesced B→C stores C, so a later C→B transition reloads again."""
    holder: dict[str, Any] = {"payload": dict(IDENTITY_PAYLOAD), "status": 200}
    _register_dynamic_identity(aioclient_mock, holder)
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    reloads = _counting_reload(hass, monkeypatch)

    caps_a = dict(IDENTITY_PAYLOAD["capabilities"])
    caps_b = {**caps_a, "controls": ["fan"]}
    caps_c = {**caps_a, "controls": ["fan", "nvpmodel"]}
    # Coalesced B then C before the reload task runs; the reload adopts C.
    holder["payload"] = dict(IDENTITY_PAYLOAD, capabilities=caps_c)
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(dict(IDENTITY_PAYLOAD, capabilities=caps_b)),  # type: ignore[arg-type]
    )
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(dict(IDENTITY_PAYLOAD, capabilities=caps_c)),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]
    assert get_runtime_data(entry).identity["capabilities"] == caps_c

    # A later legitimate C→B transition must reload again (applied sig is C).
    holder["payload"] = dict(IDENTITY_PAYLOAD, capabilities=caps_b)
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(dict(IDENTITY_PAYLOAD, capabilities=caps_b)),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id, entry.entry_id]
    assert get_runtime_data(entry).identity["capabilities"] == caps_b


async def test_failed_reload_retries_on_next_refresh(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """A failed reload does not record a signature; the next refresh retries."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    reloads: list[str] = []
    results = iter([False, True])

    async def _fake_reload(entry_id: str) -> bool:
        reloads.append(entry_id)
        return next(results)

    monkeypatch.setattr(hass.config_entries, "async_reload", _fake_reload)
    caps_b = {
        **IDENTITY_PAYLOAD["capabilities"],
        "controls": ["fan", "nvpmodel"],
    }
    payload = dict(IDENTITY_PAYLOAD, capabilities=caps_b)
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(payload),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]

    # Retry for the same capability set (previous reload failed).
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(payload),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id, entry.entry_id]

    # Successful retry recorded B; repeating it stays deduped.
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(payload),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id, entry.entry_id]


async def test_reload_setup_identity_failure_retries_on_next_hello(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """A reload whose setup identity fetch fails retries on the next refresh."""
    holder: dict[str, Any] = {"payload": dict(IDENTITY_PAYLOAD), "status": 200}
    _register_dynamic_identity(aioclient_mock, holder)
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    reloads = _counting_reload(hass, monkeypatch)

    caps_b = {
        **IDENTITY_PAYLOAD["capabilities"],
        "controls": ["fan", "nvpmodel"],
    }
    payload_b = dict(IDENTITY_PAYLOAD, capabilities=caps_b)

    # The reload's setup /identity fetch fails ⇒ setup identity is empty.
    holder["status"] = 503
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(payload_b),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]
    assert get_runtime_data(entry).identity == {}

    # A later successful hello refresh with caps B reloads again.
    holder["status"] = 200
    holder["payload"] = payload_b
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(payload_b),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id, entry.entry_id]
    assert get_runtime_data(entry).identity["capabilities"] == caps_b


@pytest.mark.parametrize(
    "capabilities", [None, "not-a-mapping"], ids=["omitted", "non-mapping"]
)
async def test_missing_capabilities_triggers_reload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
    capabilities: Any,
) -> None:
    """A non-empty identity omitting/malforming capabilities counts as removal."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    reloads: list[str] = []

    async def _fake_reload(entry_id: str) -> bool:
        reloads.append(entry_id)
        return True

    monkeypatch.setattr(hass.config_entries, "async_reload", _fake_reload)
    payload = dict(IDENTITY_PAYLOAD, module="NVIDIA No Caps Module")
    if capabilities is None:
        payload.pop("capabilities", None)
    else:
        payload["capabilities"] = capabilities

    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(payload),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]
    assert _device(hass, entry).name == "NVIDIA No Caps Module"

    # Re-applying the same empty capability view is deduped.
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(payload),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]


async def test_capability_change_and_options_update_coalesce_one_reload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """Capability and options triggers share one pending reload."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    reloads: list[str] = []

    async def _fake_reload(entry_id: str) -> bool:
        reloads.append(entry_id)
        return True

    monkeypatch.setattr(hass.config_entries, "async_reload", _fake_reload)
    caps_b = {
        **IDENTITY_PAYLOAD["capabilities"],
        "controls": ["fan", "nvpmodel"],
    }
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(dict(IDENTITY_PAYLOAD, capabilities=caps_b)),  # type: ignore[arg-type]
    )
    await _async_options_updated(hass, entry)
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]


async def test_options_update_then_unchanged_refresh_still_reloads(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """An options reload is not cancelled by a concurrent unchanged-caps refresh."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    reloads: list[str] = []

    async def _fake_reload(entry_id: str) -> bool:
        reloads.append(entry_id)
        return True

    monkeypatch.setattr(hass.config_entries, "async_reload", _fake_reload)
    await _async_options_updated(hass, entry)
    # Refresh carrying the setup capabilities before the scheduled task runs.
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(dict(IDENTITY_PAYLOAD)),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]


async def test_setup_signature_captured_before_live_refresh_reconciles(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """A refresh landing during setup awaits reconciles via follow-up reload."""
    caps_d = {**IDENTITY_PAYLOAD["capabilities"], "controls": ["fan"]}
    caps_e = {
        **IDENTITY_PAYLOAD["capabilities"],
        "controls": ["fan", "jetson_clocks"],
    }
    status_d = full_jtop_status_payload()
    status_d["meta"] = {**status_d["meta"], "capabilities": caps_d}
    status_e = full_jtop_status_payload()
    status_e["meta"] = {**status_e["meta"], "capabilities": caps_e}
    payload_e = dict(IDENTITY_PAYLOAD, capabilities=caps_e)
    status_holder: dict[str, Any] = {"payload": status_d, "status": 200}
    _register_dynamic_status(aioclient_mock, status_holder)
    identity_holder: dict[str, Any] = {
        "payload": dict(IDENTITY_PAYLOAD, capabilities=caps_d),
        "status": 200,
    }
    _register_dynamic_identity(aioclient_mock, identity_holder)
    reloads = _counting_reload(hass, monkeypatch)

    original_first_refresh = JetsonCoordinator.async_config_entry_first_refresh
    injected = {"done": False}

    async def _first_refresh_with_notice(coord: JetsonCoordinator) -> None:
        await original_first_refresh(coord)
        if injected["done"]:
            return
        injected["done"] = True
        # SSE notice lands during a setup await after the setup identity fetch
        # and before platform forwarding: live identity mutates to E, while
        # the coordinator still serves the old D capability snapshot.
        status_holder["payload"] = status_e
        identity_holder["payload"] = payload_e
        await _async_refresh_identity(
            hass,
            coord.config_entry,
            _PayloadIdentityApi(payload_e),  # type: ignore[arg-type]
        )

    monkeypatch.setattr(
        JetsonCoordinator,
        "async_config_entry_first_refresh",
        _first_refresh_with_notice,
    )

    entry = await _setup_entry(hass, aioclient_mock)

    assert reloads == [entry.entry_id]
    assert f"{DEVICE_ID}-jetson_clocks_switch" in _registry_entries(hass, entry)
    assert _applied_capabilities(hass)[
        entry.entry_id
    ] == _identity_capabilities_signature(payload_e)

    # Repeated matching E notices are deduped after the reconciled reload.
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(payload_e),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]


async def test_applied_capabilities_record_popped_on_unload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Unloading the entry drops its applied-capability record."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    assert entry.entry_id in _applied_capabilities(hass)
    assert entry.entry_id in _setup_generations(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.entry_id not in _applied_capabilities(hass)
    assert entry.entry_id not in _setup_generations(hass)


async def test_failed_platform_forward_retries_on_next_refresh(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """A failed platform forward during reload does not poison the signature."""
    holder: dict[str, Any] = {"payload": dict(IDENTITY_PAYLOAD), "status": 200}
    _register_dynamic_identity(aioclient_mock, holder)
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    reloads = _counting_reload(hass, monkeypatch)

    caps_b = {
        **IDENTITY_PAYLOAD["capabilities"],
        "controls": ["fan", "nvpmodel"],
    }
    payload_b = dict(IDENTITY_PAYLOAD, capabilities=caps_b)
    holder["payload"] = payload_b

    original_forward = hass.config_entries.async_forward_entry_setups
    attempts = {"count": 0}

    async def _forward_once_failing(entry_arg: Any, platforms: Any) -> Any:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("platform forward failed")
        return await original_forward(entry_arg, platforms)

    monkeypatch.setattr(
        hass.config_entries,
        "async_forward_entry_setups",
        _forward_once_failing,
    )

    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(payload_b),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]

    # The failed reload setup recorded nothing; a later refresh with the same
    # capabilities retries the reload.
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(payload_b),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id, entry.entry_id]


async def test_capability_refresh_during_reload_forward_reconciles(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """A refresh during platform forward must not overwrite the built signature."""
    caps_d = {**IDENTITY_PAYLOAD["capabilities"], "controls": ["fan"]}
    caps_e = {
        **IDENTITY_PAYLOAD["capabilities"],
        "controls": ["fan", "jetson_clocks"],
    }
    status_d = full_jtop_status_payload()
    status_d["meta"] = {**status_d["meta"], "capabilities": caps_d}
    status_holder: dict[str, Any] = {"payload": status_d, "status": 200}
    _register_dynamic_status(aioclient_mock, status_holder)
    identity_holder: dict[str, Any] = {
        "payload": dict(IDENTITY_PAYLOAD, capabilities=caps_d),
        "status": 200,
    }
    _register_dynamic_identity(aioclient_mock, identity_holder)
    entry = await _setup_entry(hass, aioclient_mock)
    assert f"{DEVICE_ID}-jetson_clocks_switch" not in _registry_entries(hass, entry)
    reloads = _counting_reload(hass, monkeypatch)

    original_forward = hass.config_entries.async_forward_entry_setups
    injected = {"done": False}

    async def _forward_with_refresh(entry_arg: Any, platforms: Any) -> Any:
        if not injected["done"]:
            injected["done"] = True
            status_e = full_jtop_status_payload()
            status_e["meta"] = {**status_e["meta"], "capabilities": caps_e}
            status_holder["payload"] = status_e
            identity_holder["payload"] = dict(IDENTITY_PAYLOAD, capabilities=caps_e)
            # SSE notice arrives while platforms are forwarding: live identity
            # is E, while this setup's platforms still build against D.
            await _async_refresh_identity(
                hass,
                entry_arg,
                _PayloadIdentityApi(identity_holder["payload"]),  # type: ignore[arg-type]
            )
        return await original_forward(entry_arg, platforms)

    monkeypatch.setattr(
        hass.config_entries,
        "async_forward_entry_setups",
        _forward_with_refresh,
    )

    # Options force-reload builds platforms for D; the in-flight E request
    # schedules the follow-up reload that reconciles the capability-gated set.
    await _async_options_updated(hass, entry)
    await hass.async_block_till_done()

    assert reloads == [entry.entry_id, entry.entry_id]
    assert f"{DEVICE_ID}-jetson_clocks_switch" in _registry_entries(hass, entry)
    assert _applied_capabilities(hass)[
        entry.entry_id
    ] == _identity_capabilities_signature(dict(IDENTITY_PAYLOAD, capabilities=caps_e))

    # The reconciled E signature dedupes repeated E notices (no reload loop).
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(dict(IDENTITY_PAYLOAD, capabilities=caps_e)),  # type: ignore[arg-type]
    )
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id, entry.entry_id]


async def test_unload_during_pending_reload_does_not_resurrect_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """A pending reload task is cancelled on unload and never re-setups."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    reloads = _counting_reload(hass, monkeypatch)
    caps_b = {
        **IDENTITY_PAYLOAD["capabilities"],
        "controls": ["fan", "nvpmodel"],
    }
    await _async_refresh_identity(
        hass,
        entry,
        _PayloadIdentityApi(dict(IDENTITY_PAYLOAD, capabilities=caps_b)),  # type: ignore[arg-type]
    )
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert reloads == []
