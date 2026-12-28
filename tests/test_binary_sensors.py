"""Binary sensor tests: the agent-connectivity sensor mirrors
the coordinator's 3×interval availability — and when it goes stale,
the telemetry entities follow to unavailable while the connectivity sensor
itself stays available and reports ``off``.
"""

from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt import get_runtime_data
from custom_components.jolt.binary_sensor import GpuNotDetectedBinarySensor
from custom_components.jolt.const import DOMAIN, IDENTITY_ENDPOINT
from custom_components.jolt.transport import AgentSnapshot
from tests.helpers import (
    DEVICE_ID,
    ENTRY_DATA,
    STATUS_URL,
    agent_url,
    valid_status_payload,
)
from tests.test_entities import (
    IDENTITY_PAYLOAD,
    OPTIONS,
    _registry_entries,
    _setup_entry,
    full_jtop_status_payload,
)

CONNECTED_SUFFIX = "agent_connected"


def _connected_state(hass: HomeAssistant, entry: MockConfigEntry):
    reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-{CONNECTED_SUFFIX}")
    assert reg is not None and reg.entity_id is not None
    return reg.entity_id, hass.states.get(reg.entity_id)


async def test_agent_connected_on_when_agent_reachable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A reachable agent: connectivity ``on`` with the canonical entity id shape."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=valid_status_payload()
    )

    entity_id, state = _connected_state(hass, entry)
    assert entity_id.startswith("binary_sensor.")
    assert entity_id.endswith("_agent_connected")
    assert state is not None
    assert state.state == "on"
    assert state.attributes["device_class"] == BinarySensorDeviceClass.CONNECTIVITY


async def test_agent_connected_off_when_agent_unreachable_at_setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A dead agent at setup: the entry stays loaded, connectivity ``off``."""
    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=IDENTITY_PAYLOAD)
    aioclient_mock.get(STATUS_URL, status=503)
    entry = MockConfigEntry(
        domain=DOMAIN, data=dict(ENTRY_DATA), unique_id=DEVICE_ID, options=dict(OPTIONS)
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    _, state = _connected_state(hass, entry)
    assert state is not None
    # The entity itself never goes unavailable — its state IS the signal.
    assert state.state == "off"


async def test_agent_connected_recovers_and_entities_appear(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Setup against a dead agent, then recovery: ``on`` + sensors appear."""
    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=IDENTITY_PAYLOAD)
    aioclient_mock.get(STATUS_URL, status=503)
    entry = MockConfigEntry(
        domain=DOMAIN, data=dict(ENTRY_DATA), unique_id=DEVICE_ID, options=dict(OPTIONS)
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = get_runtime_data(entry).coordinator
    _, state = _connected_state(hass, entry)
    assert state is not None and state.state == "off"
    # No snapshot yet — no telemetry entities exist.
    assert not any(
        key.endswith("_cpu_utilization") for key in _registry_entries(hass, entry)
    )

    aioclient_mock.clear_requests()
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    _, state = _connected_state(hass, entry)
    assert state is not None and state.state == "on"
    # The first good frame materialises the served sections' entities.
    assert f"{DEVICE_ID}-cpu_utilization" in _registry_entries(hass, entry)


async def test_stale_agent_flips_connectivity_off_and_entities_unavailable(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """3×interval without a success: telemetry unavailable, connectivity off."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    coordinator = get_runtime_data(entry).coordinator
    assert coordinator.available

    # OPTIONS poll interval is 60 s -> availability window 3×60 = 180 s.
    aioclient_mock.clear_requests()
    aioclient_mock.get(STATUS_URL, status=503)
    freezer.tick(181)
    await coordinator.async_refresh()  # fails — no success lands
    await hass.async_block_till_done()
    assert not coordinator.available

    _, state = _connected_state(hass, entry)
    assert state is not None
    assert state.state == "off"  # reports the failure, never goes unavailable

    cpu_reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-cpu_utilization")
    assert cpu_reg is not None and cpu_reg.entity_id is not None
    assert hass.states.get(cpu_reg.entity_id).state == "unavailable"

    # Recovery is automatic on the next good snapshot.
    aioclient_mock.clear_requests()
    aioclient_mock.get(STATUS_URL, json=full_jtop_status_payload())
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.available
    _, state = _connected_state(hass, entry)
    assert state is not None and state.state == "on"
    assert hass.states.get(cpu_reg.entity_id).state == "8.0"


# ------------------------------------------------- Ⓓ gpu-not-detected --


async def test_gpu_not_detected_diagnostic_entity(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Ⓓ gpu-not-detected: registered registry-disabled —
    the latched-GPU state itself is asserted at unit level below (a
    disabled entity carries no state until enabled)."""
    from homeassistant.helpers import entity_registry as er

    payload = valid_status_payload()
    payload["meta"]["capabilities"]["gpu_available"] = False
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)

    reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-gpu_not_detected")
    assert reg is not None and reg.entity_id is not None
    assert reg.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(reg.entity_id) is None  # disabled: no state churn


async def test_gpu_not_detected_absent_without_capability(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """No ``gpu_available`` capability (e.g. the Spark provider) ⇒ no entity
    — unknown is never an invented diagnostic."""
    entry = await _setup_entry(hass, aioclient_mock)  # caps lack the key
    assert f"{DEVICE_ID}-gpu_not_detected" not in _registry_entries(hass, entry)


def test_gpu_not_detected_is_on_follows_the_live_capability() -> None:
    """Unit: ``is_on`` reads the LIVE snapshot — a latch recovery flips the
    diagnostic without a reload; a missing key is unknown, never a problem."""

    class _FakeCoordinator:
        def __init__(self, snapshot: object) -> None:
            self.data = snapshot
            self.available = True

    def make(caps: dict[str, object]) -> GpuNotDetectedBinarySensor:
        snapshot = AgentSnapshot(
            agent="0.1.0",
            device_id=DEVICE_ID,
            uptime=1.0,
            interval=1.0,
            capabilities=caps,  # type: ignore[arg-type]
            sections={},
            errors={},
        )
        return GpuNotDetectedBinarySensor(
            _FakeCoordinator(snapshot),  # type: ignore[arg-type]
            device_id=DEVICE_ID,
            identity={},
            suffix="gpu_not_detected",
        )

    assert make({"gpu_available": False}).is_on is True
    assert make({"gpu_available": True}).is_on is False
    assert make({}).is_on is False  # unknown ≠ latched
