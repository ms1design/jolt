"""HA-side renderings of the contract pitfalls.

Every pitfall has a named agent-side test in ``client/tests/test_pitfalls.py``.
These are the thin HA-visible counterparts — the shared mechanisms
(``None`` → unavailable, stale series disappearing) are already asserted in
``tests/test_entities.py``, so nothing is duplicated 1:1.

Bullet → test map:

- sections fail independently (null + errors map)
  → ``test_section_errors_render_in_isolation`` (below); the hourly log
    throttle itself is transport-side
- all-zero CPU sample ≠ 100% (parser guard)
  → ``test_zero_cpu_renders_zero_available`` (below)
- ``engine cur = None`` → unavailable, not 0
  → ``test_engine_none_load_renders_unavailable`` (below)
- dynamic zone discovery, removed zones not frozen
  → tests/test_entities.py: ``test_stale_zone_disappears_on_data_change`` /
    ``test_dynamic_core_appears_on_data_change`` (cross-referenced, not redone)
- Jetson Thor NVML latch (upstream bug: GPU available, NVML empty)
  → ``test_thor950_latched_gpu_renders_unavailable`` (below)
- DGX Spark UMA fallback (no NVML GPU memory)
  → ``test_spark_uma_sections_never_invent_readings`` (below)
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt import get_runtime_data
from tests.helpers import DEVICE_ID
from tests.test_entities import (
    _enable_detail_sensors,
    _registry_entries,
    _setup_entry,
    full_jtop_status_payload,
    spark_status_payload,
)


def _suffixes(hass: HomeAssistant, entry: Any) -> set[str]:
    """The registered unique-id suffixes of the entry."""
    return {key.removeprefix(f"{DEVICE_ID}-") for key in _registry_entries(hass, entry)}


def _state(hass: HomeAssistant, entry: Any, suffix: str):
    reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-{suffix}")
    if reg is None or reg.entity_id is None:
        return None
    return hass.states.get(reg.entity_id)


async def test_section_errors_render_in_isolation(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """One bad section must not zero the payload — a null section +
    ``errors`` entry removes exactly that section's entities; everything
    else renders untouched and the errors map survives into the snapshot."""
    payload = full_jtop_status_payload()
    payload["sections"]["power"] = None  # the INA3221 read exploded
    payload["errors"] = {
        "power": {
            "code": "provider_down",
            "message": "INA3221 read exploded",
            "retryable": True,
        }
    }
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)

    # The failed section leaves no power entities behind (the control platforms
    # ``power_mode`` select is a control entity, not a rail) …
    suffixes = _suffixes(hass, entry)
    assert not {"power_vdd_in", "power_vdd_cpu_gpu_cv", "power_total"} & suffixes
    # … while every other section renders untouched.
    assert _state(hass, entry, "cpu_utilization").state == "8.0"
    assert _state(hass, entry, "temperature_cpu").state == "48.5"
    assert _state(hass, entry, "memory_used").state is not None
    # The errors map survives parsing (the log throttle reads it).
    snapshot = get_runtime_data(entry).coordinator.data
    assert snapshot is not None
    assert snapshot.errors["power"].code == "provider_down"


async def test_zero_cpu_renders_zero_available(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """All-zero CPU sample ≠ 100% — the parser guard lives agent-side;
    the HA contract is that a falsy ``0.0`` is still a reading: it renders
    ``0.0``, never unavailable and never 100."""
    payload = full_jtop_status_payload()
    payload["sections"]["cpu"]["total"]["user"] = 0.0
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)

    cpu = _state(hass, entry, "cpu_utilization")
    assert cpu is not None
    assert cpu.state == "0.0"
    assert cpu.state != "unavailable"


async def test_engine_none_load_renders_unavailable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An engine whose load is ``None`` renders unavailable for that
    cycle, never 0 (the jtop payload serves APE/NVDEC ``load: null``,
    VIC 4.0). Engine rows are enabled whenever the section is served —
    the pre-flip enable-by-registry dance is gone; disabled-registry
    healing is the migration's job (test_entities)."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    await _enable_detail_sensors(
        hass,
        entry,
        "engine_ape_load",
        "engine_nvdec_load",
        "engine_vic_load",
    )

    for suffix in ("engine_ape_load", "engine_nvdec_load", "engine_vic_load"):
        reg = _registry_entries(hass, entry)[f"{DEVICE_ID}-{suffix}"]
        assert reg.disabled_by is None

    assert _state(hass, entry, "engine_ape_load").state == "unavailable"
    assert _state(hass, entry, "engine_nvdec_load").state == "unavailable"
    assert _state(hass, entry, "engine_vic_load").state == "4.0"


async def test_thor950_latched_gpu_renders_unavailable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Jetson Thor NVML latch — the GPU latches as an EMPTY section present
    with ``gpu_available`` false: the gpu entities exist but report
    unavailable, and the latched GPU darkens nothing else."""
    payload = full_jtop_status_payload()
    payload["sections"]["gpu"] = {}  # present, never hidden
    payload["meta"] = {
        **payload["meta"],
        "capabilities": {**payload["meta"]["capabilities"], "gpu_available": False},
    }
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)

    for suffix in ("gpu_utilization", "gpu_frequency"):
        gpu = _state(hass, entry, suffix)
        assert gpu is not None, suffix
        assert gpu.state == "unavailable"
    assert _state(hass, entry, "cpu_utilization").state == "8.0"


async def test_spark_uma_sections_never_invent_readings(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """DGX Spark UMA — the gpu record carries no NVML memory key and
    ``engines`` degrades to null WITHOUT an errors entry (unknown-section
    rule): no engine entities, empty errors, gpu/memory render from the
    flat records."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=spark_status_payload()
    )
    snapshot = get_runtime_data(entry).coordinator.data
    assert snapshot is not None
    assert snapshot.errors == {}  # null engines without an error entry
    gpu_section = snapshot.sections["gpu"]
    assert gpu_section is not None and "memory" not in gpu_section

    suffixes = _suffixes(hass, entry)
    assert not any(suffix.startswith("engine_") for suffix in suffixes)
    gpu = _state(hass, entry, "gpu_utilization")
    assert gpu is not None and gpu.state == "33.0"
    memory = _state(hass, entry, "memory_used")
    assert memory is not None and memory.state == "48.83"
    assert entry.state is ConfigEntryState.LOADED
