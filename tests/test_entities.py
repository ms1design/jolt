"""F2 sensor entity tests: names/units/device-classes/states,
Ⓓ registry flags, device-registry payload, None→unavailable, stale series
disappearing, dynamic keys, and the default-enabled entity-count guard.

Fixtures mirror the agent's recorded section shapes (client
goldens): the jtop provider shape and the DGX Spark flat shape — the
integration must understand both.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt.const import (
    API_V1_PREFIX,
    DOMAIN,
    IDENTITY_ENDPOINT,
    SERVICES_OPTIONS_ENDPOINT,
)
from custom_components.jolt.sensor import CpuUtilizationSensor
from custom_components.jolt.transport import parse_status_payload
from tests.helpers import (
    DEVICE_ID,
    ENTRY_DATA,
    STATUS_URL,
    agent_url,
    device_by_identifier,
    valid_status_payload,
)

# Poll mode with a long interval: no background refresh competes with the
# data-change assertions below (the default mode would tick every 1 s).
OPTIONS: dict[str, Any] = {"mode": "poll", "interval": 60}

IDENTITY_PAYLOAD: dict[str, Any] = {
    "agent": "0.1.0",
    "agent_semver": "0.1.0",
    "module": "NVIDIA Jetson Orin Nano (Developer kit)",
    "model": "NVIDIA Orin Nano Developer Kit",
    "p_number": "p3767-0005",
    "serial": "1426025000001",
    "soc": "tegra234",
    "l4t": "R36.4 (release)",
    "jetpack": "6.2",
    "sources": ["jtop"],
    "device_id": DEVICE_ID,
    "rev": 1,
    "capabilities": {
        "providers": ["jtop"],
        "controls": ["fan", "nvpmodel", "jetson_clocks"],
        "nvpmodel_models": [
            {"id": 0, "name": "MODE_0W", "requires_reboot": True},
            {"id": 1, "name": "MAXN SUPER", "requires_reboot": False},
        ],
        "family": "p3767",
        "gpu_available": True,
        "jetson_clocks": False,
    },
}

META: dict[str, Any] = {
    "agent": "0.1.0",
    "device_id": DEVICE_ID,
    "uptime": 3600.5,
    "interval": 2.0,
    "capabilities": IDENTITY_PAYLOAD["capabilities"],
}

SPARK_META: dict[str, Any] = {
    "agent": "0.1.0",
    "device_id": DEVICE_ID,
    "uptime": 3600.5,
    "interval": 2.0,
    "capabilities": {
        "providers": ["spark"],
        "controls": ["power", "drop_caches", "fan", "suspend"],
        "nvpmodel_models": [],
        "family": "dgx-spark",
    },
}


def full_jtop_status_payload() -> dict[str, Any]:
    """A schema-conformant status payload in the jtop provider's shapes.

    Values mirror the client's recorded fixtures (Orin Nano devkit): power
    rails/total already in W (the agent converts mW), offline cores/rails/
    zones dropped agent-side, EMC present.
    """
    return {
        "meta": META,
        "sections": {
            "stats": {
                "uptime": 5085.0,
                "CPU1": 7.0,
                "GPU": 12.5,
                "Fan pwmfan0": 35.0,
                "Temp cpu": 48.5,
                "jetson_clocks": "OFF",
                "nvp model": "MAXN SUPER",
            },
            "cpu": {
                "total": {
                    "user": 8.0,
                    "nice": 0.0,
                    "system": 3.0,
                    "idle": 89.0,
                    "governor": "orie",
                },
                "cores": {
                    "0": {
                        "user": 5.0,
                        "governor": "orie",
                        "freq": {"min": 408000, "max": 1200000, "cur": 1200000},
                    },
                    "1": {
                        "user": 3.0,
                        "governor": "orie",
                        "freq": {"min": 408000, "max": 1200000, "cur": 408000},
                    },
                    "2": {"user": 2.0},
                    "3": {"user": 1.0},
                    "4": {"user": 1.0},
                },
                "processes": [],
            },
            "gpu": {
                "GPU": {
                    "type": "integrated",
                    "status": {"load": 12.5},
                    "freq": {
                        "governor": "rpmsg",
                        "min": 0,
                        "max": 921600,
                        "cur": 614400,
                    },
                }
            },
            "memory": {
                "RAM": {
                    "tot": 7746560,
                    "used": 3254680,
                    "available": 4491880,
                    "free": 1048576,
                },
                "SWAP": {"tot": 0, "used": 0},
                "EMC": {
                    "online": True,
                    "val": 31,
                    "cur": 2133000,
                    "max": 2133000,
                    "min": 216000,
                },
            },
            "temperature": {
                "zones": [
                    {"name": "cpu", "temp_c": 48.5},
                    {"name": "gpu", "temp_c": 45.0},
                    {"name": "tstat", "temp_c": 44.5},
                    {"name": "ao", "temp_c": 43.0},
                    {"name": "tdiode", "temp_c": 41.5},
                ]
            },
            "power": {
                "total_w": 6.584,
                "rails": {"VDD_IN": 4.228, "VDD_CPU_GPU_CV": 2.356},
            },
            "fan": {
                "pwmfan": {
                    "speed": [35.0],
                    "rpm": [2100.0],
                    "profile": "quiet",
                    "governor": "platform",
                }
            },
            "engines": {
                "APE": {"min": 0, "max": 1000000, "cur": 921600, "load": None},
                "VIC": {"min": 0, "max": 800000, "cur": 0, "load": 4.0},
                "NVDEC": {"min": 0, "max": 614400, "cur": 0, "load": None},
            },
            "disk": {"total": 59.31, "used": 12.7, "available": 43.56, "unit": "G"},
            # canonical flat board section
            "board": {
                "hostname": "orin-dev",
                "ip": "192.168.1.50",
                "system": "Linux",
                "machine": "aarch64",
                "release": "5.15.148-tegra",
                "distribution": "Ubuntu 20.04.6 LTS",
                "module": "NVIDIA Jetson Orin Nano (Developer kit)",
                "model": "NVIDIA Orin Nano Developer Kit",
                "part_number": "699-13767-0005-3000",
                "p_number": "p3767-0005",
                "serial_number": "1426025000001",
                "board_ids": ["350-13767-3000 A00"],
                "soc": "tegra234",
                "cuda_arch_bin": "8.7;11.4",
                "l4t": "R36.4 (release)",
                "jetpack": "6.2",
                "cuda": "12.6",
                "cudnn": "8.7.0",
                "tensorrt": "10.3.0",
                "vpi": "3.2",
                "opencv": "4.6.0",
                "memory_total_mib": 7564.0,
                "swap_total_mib": 0.0,
            },
        },
        "errors": {},
    }


def spark_status_payload() -> dict[str, Any]:
    """A schema-conformant status payload in the DGX Spark provider's shapes.

    Flat cpu ``cpu_N`` keys, flat gpu record, MiB memory, ``zones`` list
    temperatures, ``total_w`` power, flat fan rpm list, per-mount disk list,
    no engines/stats flags (fallback B).
    """
    return {
        "meta": SPARK_META,
        "sections": {
            "stats": {
                "state": "running",
                "uptime_s": 5085.0,
                "boot_time": "2026-12-12T09:00:00+00:00",
            },
            "cpu": {
                "total": {"user": 12.0, "system": 3.0, "idle": 85.0},
                "cpu_0": {"user": 20.0, "system": 5.0, "idle": 75.0},
                "cpu_1": {"user": 4.0, "system": 1.0, "idle": 95.0},
            },
            "gpu": {
                "name": "GB10",
                "load": 33,
                "temperature_c": 50,
                "power_w": 45.2,
                "clocks": {"sm": 1500, "sm_max": 2400, "mem": 2000},
            },
            "memory": {
                "total_mib": 114000.0,
                "used_mib": 50000.0,
                "used_percent": 43.9,
                "swap_total_mib": 0.0,
                "swap_used_mib": 0.0,
                "swap_used_percent": 0.0,
            },
            "temperature": {
                "zones": [
                    {"name": "CPU", "temp_c": 55.0},
                    {"name": "GPU", "temp_c": 52.0},
                ]
            },
            "power": {"total_w": 45.2, "rails": {}},
            "fan": {"rpm": [1800], "pwm": [62.7]},
            "disk": {
                "mounts": [
                    {
                        "device": "/dev/nvme0n1p1",
                        "mount": "/",
                        "total_bytes": 3.8e12,
                        "used_bytes": 1.9e12,
                        "used_percent": 50.0,
                    },
                    {
                        # bind mounts of the SAME device — the
                        # integration must collapse these defensively
                        "device": "/dev/nvme0n1p1",
                        "mount": "/etc/hostname",
                        "total_bytes": 3.8e12,
                        "used_bytes": 1.9e12,
                        "used_percent": 50.0,
                    },
                    {
                        "device": "/dev/nvme0n1p1",
                        "mount": "/etc/hosts",
                        "total_bytes": 3.8e12,
                        "used_bytes": 1.9e12,
                        "used_percent": 50.0,
                    },
                    {
                        "device": "/dev/nvme0n1p2",
                        "mount": "/home",
                        "total_bytes": 1.0e12,
                        "used_bytes": 2.5e11,
                        "used_percent": 25.0,
                    },
                ]
            },
            "board": {
                "hostname": "dgx-dev",
                "machine": "aarch64",
                "model": "DGX Station",
                "board_ids": ["DGX-SPARK-0001"],
                "memory_total_mib": 131072.0,
            },
            "engines": None,
        },
        "errors": {},
    }


async def _setup_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    *,
    status_payload: dict[str, Any] | None = None,
    identity_payload: dict[str, Any] | None = IDENTITY_PAYLOAD,
    title: str = "Jetson test",
    options: dict[str, Any] | None = None,
    control_state: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Set up one entry with identity + status mocked; returns the entry.

    The persisted-control-state read-back (``GET
    /api/v1/control/jetson_clocks`` — is always
    mocked: ``control_state`` overrides the default ``{"boot": false}``,
    and a test wanting another answer registers its own mock BEFORE this
    call (first-registered match wins in aioresponses). The
    services-options push (always sent at setup) gets the same default
    treatment — a test asserting the push registers its capture mock
    BEFORE this call.
    """
    if identity_payload is not None:
        aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=identity_payload)
    else:
        aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), status=500)
    aioclient_mock.get(STATUS_URL, json=status_payload or valid_status_payload())
    aioclient_mock.get(
        agent_url(f"{API_V1_PREFIX}/control/jetson_clocks"),
        json=control_state if control_state is not None else {"boot": False},
    )
    aioclient_mock.post(
        agent_url(SERVICES_OPTIONS_ENDPOINT), json={"servers": [], "meta": {}}
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=dict(ENTRY_DATA),
        unique_id=DEVICE_ID,
        title=title,
        options=dict(options if options is not None else OPTIONS),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _registry_entries(
    hass: HomeAssistant, entry: MockConfigEntry
) -> dict[str, er.RegistryEntry]:
    """All registry entries of the entry, keyed by unique_id."""
    ent_reg = er.async_get(hass)
    return {
        reg.unique_id: reg
        for reg in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
    }


def _device(hass: HomeAssistant, entry: MockConfigEntry) -> dr.DeviceEntry:
    """The single device of the entry."""
    device = device_by_identifier(hass, (DOMAIN, DEVICE_ID))
    assert device is not None
    return device


def _state(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> State | None:
    """The state of ``<device_id>-<suffix>`` (None when not registered)."""
    reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-{suffix}")
    if reg is None or reg.entity_id is None:
        return None
    return hass.states.get(reg.entity_id)


def _entity_id(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> str | None:
    reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-{suffix}")
    return reg.entity_id if reg is not None else None


async def _enable_detail_sensors(
    hass: HomeAssistant, entry: MockConfigEntry, *suffixes: str
) -> None:
    """Opt in registry-disabled detail sensors for one test entry."""
    registry = er.async_get(hass)
    entries = _registry_entries(hass, entry)
    changed = False
    for suffix in suffixes:
        reg = entries.get(f"{DEVICE_ID}-{suffix}")
        if (
            reg is not None
            and reg.entity_id is not None
            and reg.disabled_by is not None
        ):
            registry.async_update_entity(reg.entity_id, disabled_by=None)
            changed = True
    if changed:
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()


# ------------------------------------------------------------- device info --


async def test_device_model_vram_segment_and_pnumber_dedup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """CR4: the vram branch -- ``memory_total_gib`` appends ``<GB>`` after
    the sans-manufacturer name; the p-number dedups against the name
    (already-contained => not repeated); zero/absent => no segment.
    """
    identity = dict(
        IDENTITY_PAYLOAD,
        memory_total_gib=127.9,  # unified-MemTotal GiB => 128GB segment
    )
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        identity_payload=identity,
        status_payload=full_jtop_status_payload(),
    )
    device = _device(hass, entry)
    # name sans vendor + vram; p-number trails (not contained in name)
    assert device.model == "Jetson Orin Nano (Developer kit) 128GB p3767-0005"


async def test_device_model_pnumber_dedup_and_zero_vram(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """p-number already inside the name => not repeated; zero vram => no
    segment (a fresh hass: the registry device is per-test)."""
    identity = dict(
        IDENTITY_PAYLOAD,
        module="NVIDIA Jetson GB10",
        p_number="GB10",
        memory_total_gib=0,
    )
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        identity_payload=identity,
        status_payload=full_jtop_status_payload(),
    )
    device = _device(hass, entry)
    assert device.model == "Jetson GB10"


async def test_device_registry_payload_from_identity(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Device payload: name=Module, model=P-Number+Module, serial, sw, hw."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    device = _device(hass, entry)

    assert device.name == "NVIDIA Jetson Orin Nano (Developer kit)"
    # model = <name sans manufacturer> <p-number>: the vendor reads once,
    # under ``by <manufacturer>`` (user-facing device-info contract).
    assert device.model == "Jetson Orin Nano (Developer kit) p3767-0005"
    assert device.serial_number == "1426025000001"
    assert device.sw_version == "Jetpack 6.2 / L4T R36.4 (release)"
    assert device.hw_version == "350-13767-3000 A00"
    # The registry row carries the brand: identity override, else the
    # integration constant — the Devices page must not read <unknown>.
    assert device.manufacturer == "NVIDIA"
    assert device.via_device_id is None  # one entry per host — no via hub
    assert (DOMAIN, DEVICE_ID) in device.identifiers


async def test_device_manufacturer_from_identity_when_served(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Item 6: an identity ``manufacturer`` field populates the registry row."""
    identity = dict(IDENTITY_PAYLOAD, manufacturer="NVIDIA")
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=full_jtop_status_payload(),
        identity_payload=identity,
    )
    device = _device(hass, entry)

    assert device.manufacturer == "NVIDIA"


async def test_device_name_falls_back_to_model_when_module_empty(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Module='' (DGX Spark) ⇒ name and model fall back to Model."""
    identity = dict(IDENTITY_PAYLOAD, module="", p_number="", model="DGX Station GB10")
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=full_jtop_status_payload(),
        identity_payload=identity,
    )
    device = _device(hass, entry)

    assert device.name == "DGX Station GB10"
    assert device.model == "DGX Station GB10"


async def test_identity_fetch_failure_degrades_to_entry_title(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A failing identity fetch never blocks setup; the title is the fallback."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=full_jtop_status_payload(),
        identity_payload=None,
        title="Jetson fallback",
    )
    device = _device(hass, entry)

    assert device.name == "Jetson fallback"
    assert device.model is None
    # Telemetry still flows — the board section still carries BoardIDs.
    assert _state(hass, entry, "cpu_utilization") is not None
    assert device.hw_version == "350-13767-3000 A00"


# ------------------------------------------------------------- scalar rows --


async def test_scalar_sensor_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """CPU/GPU/memory/swap scalars: states, units, device classes, classes."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )

    cpu = _state(hass, entry, "cpu_utilization")
    assert cpu is not None
    assert cpu.state == "8.0"
    assert cpu.attributes["unit_of_measurement"] == "%"
    assert cpu.attributes["state_class"] == "measurement"
    assert cpu.attributes["friendly_name"].endswith("cpu utilization")

    gpu = _state(hass, entry, "gpu_utilization")
    assert gpu is not None and gpu.state == "12.5"
    assert gpu.attributes["unit_of_measurement"] == "%"

    freq = _state(hass, entry, "gpu_frequency")
    assert freq is not None
    assert freq.state == "614.4"  # 614400 kHz -> MHz
    assert freq.attributes["unit_of_measurement"] == "MHz"
    assert freq.attributes["min_mhz"] == 0.0
    assert freq.attributes["max_mhz"] == 921.6

    memory = _state(hass, entry, "memory_used")
    assert memory is not None
    assert float(memory.state) == round(3254680 / 1024 / 1024, 2)
    assert memory.attributes["unit_of_measurement"] == "GiB"
    assert memory.attributes["percent"] == round(100 * 3254680 / 7746560, 1)
    assert memory.attributes["total_gib"] == round(7746560 / 1024 / 1024, 2)

    swap = _state(hass, entry, "swap_used")
    assert swap is not None and swap.state == "0.0"
    assert swap.attributes["unit_of_measurement"] == "GiB"


async def test_temperature_and_power_zone_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Temperature zones + power rails/total per the unit table."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )

    cpu_temp = _state(hass, entry, "temperature_cpu")
    assert cpu_temp is not None
    assert cpu_temp.state == "48.5"
    assert cpu_temp.attributes["device_class"] == SensorDeviceClass.TEMPERATURE
    assert cpu_temp.attributes["unit_of_measurement"] == "°C"

    # Offline zones were dropped agent-side — no entity ever existed for them.
    assert _entity_id(hass, entry, "temperature_tboard") is None

    await _enable_detail_sensors(hass, entry, "power_vdd_in")
    rail = _state(hass, entry, "power_vdd_in")
    assert rail is not None
    assert rail.state == "4.23"
    assert rail.attributes["device_class"] == SensorDeviceClass.POWER
    assert rail.attributes["unit_of_measurement"] == "W"

    total = _state(hass, entry, "power_total")
    assert total is not None and total.state == "6.58"


async def test_temperature_zone_limits_attributes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """``zones`` list payloads expose per-zone thermal limits as attributes;
    zones without limits omit the keys and the history ring stays."""
    payload = full_jtop_status_payload()
    payload["sections"]["temperature"] = {
        "zones": [
            {"name": "cpu", "temp_c": 48.5, "max_temp_c": 95.0, "crit_temp_c": 97.0},
            {"name": "tstat", "temp_c": 44.5},
            {"name": "tampered", "temp_c": 47.0, "max_temp_c": 0, "crit_temp_c": -5},
        ]
    }
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)

    cpu = _state(hass, entry, "temperature_cpu")
    assert cpu is not None
    assert cpu.state == "48.5"
    assert cpu.attributes["max_temp_c"] == 95.0
    assert cpu.attributes["crit_temp_c"] == 97.0
    assert "history" in cpu.attributes

    tstat = _state(hass, entry, "temperature_tstat")
    assert tstat is not None
    assert tstat.state == "44.5"
    assert "max_temp_c" not in tstat.attributes
    assert "crit_temp_c" not in tstat.attributes
    assert "history" in tstat.attributes

    tampered = _state(hass, entry, "temperature_tampered")
    assert tampered is not None
    assert tampered.state == "47.0"
    assert "max_temp_c" not in tampered.attributes
    assert "crit_temp_c" not in tampered.attributes


async def test_temperature_zone_limits_legacy_jtop_shape(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Legacy jtop temperature dicts (``max``/``crit`` keys) expose the same
    ``max_temp_c``/``crit_temp_c`` attributes; absent limits stay omitted."""
    payload = full_jtop_status_payload()
    payload["sections"]["temperature"] = {
        "cpu": {"online": True, "temp": 48.5, "max": 95.0, "crit": 97.0},
        "tstat": {"online": True, "temp": 44.5},
        "tampered": {"online": True, "temp": 47.0, "max": 0, "crit": -5},
    }
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)

    cpu = _state(hass, entry, "temperature_cpu")
    assert cpu is not None
    assert cpu.state == "48.5"
    assert cpu.attributes["max_temp_c"] == 95.0
    assert cpu.attributes["crit_temp_c"] == 97.0

    tstat = _state(hass, entry, "temperature_tstat")
    assert tstat is not None
    assert "max_temp_c" not in tstat.attributes
    assert "crit_temp_c" not in tstat.attributes

    tampered = _state(hass, entry, "temperature_tampered")
    assert tampered is not None
    assert tampered.state == "47.0"
    assert "max_temp_c" not in tampered.attributes
    assert "crit_temp_c" not in tampered.attributes


async def test_fan_sensor_tracks_snapshot_updates(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Fan speed + pwm_percent must follow the latest snapshot, not freeze
    at entity creation (jtop controller shape)."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    fan = _state(hass, entry, "fan_speed")
    assert fan is not None and fan.state == "2100.0"
    assert fan.attributes["pwm_percent"] == 35.0

    snapshot = parse_status_payload(full_jtop_status_payload())
    sections = dict(snapshot.sections)
    sections["fan"] = {"pwmfan": {"speed": [45.2], "rpm": [2500.0], "profile": "quiet"}}
    coordinator = entry.runtime_data.coordinator
    coordinator.async_set_updated_data(replace(snapshot, sections=sections))
    await hass.async_block_till_done()

    fan = _state(hass, entry, "fan_speed")
    assert fan is not None
    assert fan.state == "2500.0"
    assert fan.attributes["pwm_percent"] == 45.2


async def test_fan_stats_and_disk_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Fan speed, disk usage, uptime — and the mirror trio stays GONE.

    Consolidation round item 1 (pre-1.0 removals): fan_profile /
    jetson_clocks / nvpmodel sensors no longer exist — the fan entity owns
    the preset, the switch owns the jc state, the select owns the mode.
    """
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )

    fan_speed = _state(hass, entry, "fan_speed")
    assert fan_speed is not None
    assert fan_speed.state == "2100.0"
    assert fan_speed.attributes["unit_of_measurement"] == "RPM"
    assert fan_speed.attributes["pwm_percent"] == 35.0

    for gone in ("fan_profile", "jetson_clocks", "nvpmodel"):
        assert _state(hass, entry, gone) is None, gone

    disk = _state(hass, entry, "disk_usage")
    assert disk is not None
    assert disk.state == "12.7"
    assert disk.attributes["unit_of_measurement"] == "GiB"
    assert disk.attributes["device_class"] == SensorDeviceClass.DATA_SIZE
    assert disk.attributes["total_gib"] == 59.31
    # HA-native display rounding (registry option; the frontend
    # rounds the state — the state machine keeps full precision)
    disk_reg = _registry_entries(hass, entry)[f"{DEVICE_ID}-disk_usage"]
    disk_precision = (
        (disk_reg.options or {}).get("sensor", {}).get("suggested_display_precision")
    )
    assert disk_precision == 1

    uptime = _state(hass, entry, "uptime")
    assert uptime is not None
    # Elapsed duration (seconds), not a boot timestamp
    assert uptime.attributes["device_class"] == SensorDeviceClass.DURATION
    assert uptime.attributes["unit_of_measurement"] == "s"
    assert uptime.state == "5100.0"  # board uptime rounded to the minute


async def test_uptime_unavailable_without_board_uptime(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """No stats-section board uptime ⇒ unavailable, never the process uptime
    (an agent restart must not reset 'boot time')."""
    payload = valid_status_payload()  # stats: None, meta.uptime: 3600.5
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)
    uptime = _state(hass, entry, "uptime")
    assert uptime is not None  # the entity exists...
    assert uptime.state == "unavailable"  # ...but reports no fabricated boot


async def test_entity_naming_matches_the_documented_suffixes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """entity_ids carry the metric suffixes of the entity table."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    device = _device(hass, entry)
    prefix = f"{_slug(device.name)}_"

    for suffix, domain in [
        ("cpu_utilization", "sensor"),
        ("gpu_utilization", "sensor"),
        ("gpu_frequency", "sensor"),
        ("memory_used", "sensor"),
        ("swap_used", "sensor"),
        ("temperature_cpu", "sensor"),
        ("power_vdd_in", "sensor"),
        ("power_total", "sensor"),
        ("fan_speed", "sensor"),
        ("disk_usage", "sensor"),
        ("uptime", "sensor"),
        ("agent_connected", "binary_sensor"),
    ]:
        entity_id = _entity_id(hass, entry, suffix)
        assert entity_id is not None, f"missing {suffix}"
        assert entity_id.startswith(f"{domain}.{prefix}"), entity_id


def _slug(name: str) -> str:
    return slugify(name)


# ------------------------------------------------------------------- Ⓓ rows --


async def test_disabled_by_default_entities_are_registered_disabled(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """High-cardinality detail rows are opt-in (registry-disabled).

    EMC, per-core CPU, individual power rails, codec blocks and engine
    loads start disabled-by-integration; aggregates (CPU/GPU/memory,
    ``power_total``, temperatures, fan, governor) stay default-enabled.
    """
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    entries = _registry_entries(hass, entry)

    disabled_suffixes = [
        "emc_utilization",
        "cpu_core_0_utilization",
        "cpu_core_1_utilization",
        "power_vdd_in",
        "power_vdd_cpu_gpu_cv",
        "engine_ape_load",
        "engine_vic_load",
        "engine_nvdec_load",
    ]
    for suffix in disabled_suffixes:
        reg = entries.get(f"{DEVICE_ID}-{suffix}")
        assert reg is not None, f"missing {suffix}"
        assert reg.disabled_by is er.RegistryEntryDisabler.INTEGRATION, suffix
        # Disabled entities carry no state.
        assert _state(hass, entry, suffix) is None

    # Aggregates stay visible, including the total power the card needs.
    governor = _state(hass, entry, "cpu_governor")
    assert governor is not None and governor.state == "orie"
    total = _state(hass, entry, "power_total")
    assert total is not None and total.state == "6.58"
    assert entries[f"{DEVICE_ID}-power_total"].disabled_by is None

    # Opting a detail row in surfaces its value (and survives a reload).
    await _enable_detail_sensors(hass, entry, "cpu_core_0_utilization")
    assert _state(hass, entry, "cpu_core_0_utilization").state == "5.0"

    # The offline core (index 5) was dropped agent-side — never registered.
    assert f"{DEVICE_ID}-cpu_core_5_utilization" not in entries


def test_history_ring_uses_the_single_write_path() -> None:
    """The ring records inside ``_handle_coordinator_update``
    — exactly ONE state write per tick, no second coordinator listener."""

    class _FakeCoordinator:
        """Minimal coordinator surface (data + availability) for the unit."""

        def __init__(self, snapshot: Any) -> None:
            self.data = snapshot
            self.available = True

    snapshot = parse_status_payload(valid_status_payload())  # cpu user 12.5
    sensor = CpuUtilizationSensor(
        _FakeCoordinator(snapshot),  # type: ignore[arg-type]
        device_id=DEVICE_ID,
        identity={},
        suffix="cpu_utilization",
    )
    writes: list[int] = []
    sensor.async_write_ha_state = lambda: writes.append(1)  # type: ignore[method-assign]

    sensor._handle_coordinator_update()

    assert writes == [1]  # one write: super()'s, after the ring record
    assert sensor.extra_state_attributes == {"history": [12.5]}


def test_history_ring_dedupes_unchanged_values_and_is_unrecorded() -> None:
    """Unchanged readings must not mutate the ``history`` attribute list (the
    recorder resolves every changed attr dict to a new state row); a changed
    reading appends one point. The ring is also excluded from the recorder's
    stored attribute blob."""

    class _FakeCoordinator:
        def __init__(self, snapshot: Any) -> None:
            self.data = snapshot
            self.available = True

    snapshot = parse_status_payload(valid_status_payload())  # cpu user 12.5
    coordinator = _FakeCoordinator(snapshot)
    sensor = CpuUtilizationSensor(
        coordinator,  # type: ignore[arg-type]
        device_id=DEVICE_ID,
        identity={},
        suffix="cpu_utilization",
    )
    sensor.async_write_ha_state = lambda: None  # type: ignore[method-assign]
    assert CpuUtilizationSensor._unrecorded_attributes == frozenset({"history"})

    sensor._handle_coordinator_update()
    first_attrs = dict(sensor.extra_state_attributes or {})
    assert first_attrs == {"history": [12.5]}

    # Identical snapshot/value: ring and attribute dict stay byte-identical.
    sensor._handle_coordinator_update()
    assert dict(sensor.extra_state_attributes or {}) == first_attrs
    assert dict(sensor.extra_state_attributes or {})["history"] == [12.5]

    sections = dict(snapshot.sections)
    sections["cpu"] = {"total": {"user": 37.5}}
    coordinator.data = replace(snapshot, sections=sections)
    sensor._handle_coordinator_update()
    assert dict(sensor.extra_state_attributes or {})["history"] == [12.5, 37.5]


async def test_entity_count_guard_default_enabled_budget(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Fully-loaded Orin: default-enabled entities stay within the budget.

    the telemetry layer budgets 25; the control layer adds the
    control entities (cpu core + governor rows default-enabled, plus
    the board diagnostics sensors); the seven device-scoped
    token-economics sensors complete the set — the fully-loaded Orin
    fixture lands at 62 enabled (25 + cores/control + economics + the
    three engine rows the fixture serves), budget 62 (exact: any drift
    trips the guard).
    """
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    entries = _registry_entries(hass, entry)

    enabled = [reg for reg in entries.values() if reg.disabled_by is None]
    assert 0 < len(enabled) <= 62


# ------------------------------------------------- None ⇒ unavailable rules --


async def test_none_value_renders_unavailable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A missing reading is unavailable, never a frozen zero."""
    payload = full_jtop_status_payload()
    payload["sections"]["cpu"]["total"] = {}  # no user/governor this cycle
    # A zone served without a numeric temp_c is unavailable, never frozen
    payload["sections"]["temperature"] = {"zones": [{"name": "cpu"}]}
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)

    cpu = _state(hass, entry, "cpu_utilization")
    assert cpu is not None and cpu.state == "unavailable"

    temp = _state(hass, entry, "temperature_cpu")
    assert temp is not None and temp.state == "unavailable"


async def test_null_section_creates_no_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Sections the agent could not fill produce no entities (capability gate)."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=valid_status_payload()
    )
    entries = _registry_entries(hass, entry)
    suffixes = {key.removeprefix(f"{DEVICE_ID}-") for key in entries}

    # gpu/temperature/power/fan/engines/disk/stats are null in the fixture.
    for absent in (
        "gpu_utilization",
        "gpu_frequency",
        "power_total",
        "fan_speed",
        "fan_profile",
        "jetson_clocks",
        "nvpmodel",
        "disk_usage",
        "emc_utilization",
    ):
        assert absent not in suffixes, absent
    assert not any(suffix.startswith("temperature_") for suffix in suffixes)
    assert not any(suffix.startswith("cpu_core_") for suffix in suffixes)

    # Sections that ARE served still produce entities (memory has no RAM
    # record here → the entity exists but reports unavailable).
    cpu = _state(hass, entry, "cpu_utilization")
    assert cpu is not None and cpu.state == "12.5"
    memory = _state(hass, entry, "memory_used")
    assert memory is not None and memory.state == "unavailable"


# ------------------------------------------- dynamic keys on data change --


async def test_stale_zone_disappears_on_data_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A zone the agent stops serving loses its entity — it never freezes."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    stale_entity_id = _entity_id(hass, entry, "temperature_ao")
    assert stale_entity_id is not None
    assert hass.states.get(stale_entity_id) is not None

    snapshot = parse_status_payload(full_jtop_status_payload())
    sections = dict(snapshot.sections)
    temperature = dict(sections["temperature"] or {})
    temperature["zones"] = [
        zone for zone in temperature["zones"] if zone["name"] != "ao"
    ]
    sections["temperature"] = temperature
    coordinator = entry.runtime_data.coordinator
    coordinator.async_set_updated_data(replace(snapshot, sections=sections))
    await hass.async_block_till_done()

    assert f"{DEVICE_ID}-temperature_ao" not in _registry_entries(hass, entry)
    assert hass.states.get(stale_entity_id) is None
    # The surviving zones are untouched.
    assert _state(hass, entry, "temperature_cpu") is not None


async def test_dynamic_core_appears_on_data_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A newly-served core registers its (Ⓓ) entity without a reload."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    assert f"{DEVICE_ID}-cpu_core_5_utilization" not in _registry_entries(hass, entry)

    snapshot = parse_status_payload(full_jtop_status_payload())
    sections = dict(snapshot.sections)
    cpu = dict(sections["cpu"] or {})
    cpu["cores"] = {**cpu["cores"], "5": {"user": 7.5}}
    sections["cpu"] = cpu
    coordinator = entry.runtime_data.coordinator
    coordinator.async_set_updated_data(replace(snapshot, sections=sections))
    await hass.async_block_till_done()

    reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-cpu_core_5_utilization")
    assert reg is not None
    assert reg.disabled_by is er.RegistryEntryDisabler.INTEGRATION  # detail opt-in


# ------------------------------------------------- DGX Spark flat shapes --


async def test_spark_provider_shapes_are_understood(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The flat DGX Spark section shapes drive the same entities."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=spark_status_payload()
    )
    entries = _registry_entries(hass, entry)
    suffixes = {key.removeprefix(f"{DEVICE_ID}-") for key in entries}

    # cpu: flat cpu_N keys become core entities; total drives utilization.
    assert "cpu_core_0_utilization" in suffixes
    assert "cpu_core_1_utilization" in suffixes
    cpu = _state(hass, entry, "cpu_utilization")
    assert cpu is not None and cpu.state == "12.0"

    # gpu: flat nvidia-smi record; clocks already MHz.
    gpu = _state(hass, entry, "gpu_utilization")
    assert gpu is not None and gpu.state == "33.0"
    freq = _state(hass, entry, "gpu_frequency")
    assert freq is not None and freq.state == "1500.0"
    assert freq.attributes["max_mhz"] == 2400.0

    # memory: flat MiB record; the entity renders GiB, quantized to 0.01.
    memory = _state(hass, entry, "memory_used")
    assert memory is not None and memory.state == "48.83"
    assert memory.attributes["percent"] == 43.9

    # temperature: zones list; names lowercased into unique ids.
    assert "temperature_cpu" in suffixes
    zone = _state(hass, entry, "temperature_cpu")
    assert zone is not None and zone.state == "55.0"

    # power: canonical total_w + empty rails — no rail entities on GB10.
    total = _state(hass, entry, "power_total")
    assert total is not None and total.state == "45.2"
    assert not any(suffix.startswith("power_vdd") for suffix in suffixes)

    # fan: flat rpm + pwm lists feed the native read-only fan entities;
    # the retired fan_speed[_N] sensors and the profile mirror are GONE.
    assert not any(suffix.startswith("fan_speed") for suffix in suffixes)
    assert "fan_profile" not in suffixes

    # disk: bind mounts of the same device collapse — ONE entity
    # per device, the real root mount kept, no ``_N`` duplicate scheme.
    assert "disk_usage_0" in suffixes and "disk_usage_1" in suffixes
    assert f"{DEVICE_ID}-disk_usage_2" not in suffixes
    root = _state(hass, entry, "disk_usage_0")
    assert root is not None
    assert float(root.state) == round(1.9e12 / 1024**3, 1)
    assert root.attributes["mount"] == "/"
    assert root.attributes["percent"] == 50.0
    second = _state(hass, entry, "disk_usage_1")
    assert second is not None and second.attributes["mount"] == "/home"

    # jtop-only signals absent: no engines, no jetson_clocks/nvpmodel/EMC.
    assert not any(suffix.startswith("engine_") for suffix in suffixes)
    assert "jetson_clocks" not in suffixes
    assert "nvpmodel" not in suffixes
    assert "emc_utilization" not in suffixes

    # The binary sensor still mirrors availability.
    connected = _state(hass, entry, "agent_connected")
    assert connected is not None and connected.state == "on"
    assert connected.attributes["device_class"] == BinarySensorDeviceClass.CONNECTIVITY


def test_spark_fan_records_keep_aligned_hwmon_channels() -> None:
    """Flat Spark fan lists are channel-aligned: None holes stay paired."""
    from custom_components.jolt.sensors_extract import _fan_records

    records = _fan_records({"rpm": [1000, None, 2000], "pwm": [None, 80.0, 20.0]})
    assert [(record.rpm, record.pwm_percent) for record in records] == [
        (1000.0, None),
        (None, 80.0),
        (2000.0, 20.0),
    ]


async def test_spark_fan_speed_sensors_removed_and_old_rows_purged(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """DGX Spark has native read-only fan entities — no fan_speed[_N] sensors.

    Stale registry entries from before the removal are purged on the first
    sync after reload; multi-channel Spark fan payloads produce no sensor
    rows either.
    """
    payload = spark_status_payload()
    payload["sections"]["fan"] = {"rpm": [2700, 2800], "pwm": [51.1, 54.1]}
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)
    suffixes = {
        key.removeprefix(f"{DEVICE_ID}-") for key in _registry_entries(hass, entry)
    }
    assert not any(suffix.startswith("fan_speed") for suffix in suffixes)
    assert not any(suffix.startswith("fan_profile") for suffix in suffixes)

    registry = er.async_get(hass)
    for index in (0, 1):
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{DEVICE_ID}-fan_speed_{index}",
            config_entry=entry,
            suggested_object_id=f"legacy_fan_speed_{index}",
        )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    entries = _registry_entries(hass, entry)
    for index in (0, 1):
        assert f"{DEVICE_ID}-fan_speed_{index}" not in entries


# ------------------------------------------------------------- regressions --


async def test_old_per_mount_payload_collapses_to_one_disk_entity(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Regression: an OLD agent payload whose mounts list repeats
    the SAME device (the Thor bind-mount shape) degrades gracefully —
    exactly ONE ``disk_usage`` entity on the device's real root mount."""
    payload = spark_status_payload()
    payload["sections"]["disk"] = {
        "mounts": [
            {
                "device": "/dev/nvme0n1p1",
                "mount": mount,
                "total_bytes": 1.0e12,
                "used_bytes": 5.0e11,
                "used_percent": 50.0,
            }
            for mount in ("/etc/hostname", "/", "/etc/hosts", "/repo/client")
        ]
    }
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)
    suffixes = {
        key.removeprefix(f"{DEVICE_ID}-") for key in _registry_entries(hass, entry)
    }

    assert "disk_usage" in suffixes
    assert not any(suffix.startswith("disk_usage_") for suffix in suffixes)
    disk = _state(hass, entry, "disk_usage")
    assert disk is not None
    assert disk.attributes["mount"] == "/"  # the real root mount won


async def test_legacy_power_shape_still_feeds_rails_and_total(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A not-yet-upgraded agent serving the legacy ``rail``/``tot`` power
    shape keeps feeding the rail + total entities (graceful rollout). The
    old agent already dropped offline rails agent-side, so the served
    legacy payload only carries the online ones."""
    payload = full_jtop_status_payload()
    payload["sections"]["power"] = {
        "rail": {
            "VDD_IN": {"online": True, "volt": 15100, "curr": 280, "power": 4.228}
        },
        "tot": {"power": 6.584},
    }
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)
    await _enable_detail_sensors(hass, entry, "power_vdd_in")
    rail = _state(hass, entry, "power_vdd_in")
    assert rail is not None and rail.state == "4.23"
    total = _state(hass, entry, "power_total")
    assert total is not None and total.state == "6.58"


async def test_power_total_unavailable_when_agent_has_no_reading(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """``total_w: None`` stays unavailable — the row exists, the
    value is never fabricated."""
    payload = full_jtop_status_payload()
    payload["sections"]["power"] = {"total_w": None, "rails": {}}
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)
    total = _state(hass, entry, "power_total")
    assert total is not None  # entity exists...
    assert total.state == "unavailable"  # ...with no fabricated wattage


async def test_power_total_max_power_w_is_the_mode_budget(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """the served mode's budget rides as ``max_power_w`` — and the
    mode name beats the board TDP (15 W mode on a 25 W-TDP NX 16 GB)."""
    payload = full_jtop_status_payload()
    payload["sections"]["stats"]["nvp model"] = "15W"
    identity = dict(IDENTITY_PAYLOAD, module="Orin NX 16GB")
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=payload, identity_payload=identity
    )
    total = _state(hass, entry, "power_total")
    assert total is not None
    assert total.attributes["max_power_w"] == 15.0


async def test_power_total_max_power_w_falls_back_to_module_tdp(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Unbudgeted MAXN on a resolvable board → the module TDP ceiling."""
    payload = full_jtop_status_payload()
    payload["sections"]["stats"]["nvp model"] = "MAXN"
    identity = dict(IDENTITY_PAYLOAD, module="Orin NX 16GB")
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=payload, identity_payload=identity
    )
    total = _state(hass, entry, "power_total")
    assert total is not None
    assert total.attributes["max_power_w"] == 25.0


async def test_power_total_max_power_w_omitted_for_ambiguous_board(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The default fixture's bare devkit string ("NVIDIA Jetson Orin Nano
    (Developer kit)" — no variant size) with an unbudgeted mode: the
    attribute is OMITTED, never guessed; the history ring stays."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    total = _state(hass, entry, "power_total")
    assert total is not None
    assert "max_power_w" not in total.attributes
    assert "history" in total.attributes


async def test_power_total_max_power_w_spark_has_no_mode(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """DGX Spark serves no nvpmodel (no ``nvp model`` in stats) and an empty
    identity ``Module`` — the model fallback ("DGX Spark") resolves the GB10
    module TDP of 140 W (the 240 W PSU rating is never the envelope)."""
    identity = dict(IDENTITY_PAYLOAD, module=None, model="DGX Spark")
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=spark_status_payload(),
        identity_payload=identity,
    )
    total = _state(hass, entry, "power_total")
    assert total is not None
    assert total.attributes["max_power_w"] == 140.0


async def test_board_diagnostics_sensors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """One diagnostic string sensor per served board field; fields
    the agent does not serve have NO entity (availability-gated)."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )

    hostname = _state(hass, entry, "board_hostname")
    assert hostname is not None
    assert hostname.state == "orin-dev"
    entries = _registry_entries(hass, entry)
    hostname_reg = entries[f"{DEVICE_ID}-board_hostname"]
    assert hostname_reg.entity_category is er.EntityCategory.DIAGNOSTIC
    assert not (hostname_reg.options or {}).get("sensor")  # static: no precision hint

    # memory/swap totals render as GiB strings (user's naming list)
    memory_size = _state(hass, entry, "board_memory_total_mib")
    assert memory_size is not None
    assert memory_size.state == "7.4"  # 7564 MiB / 1024
    assert memory_size.attributes["unit_of_measurement"] == "GiB"
    swap_size = _state(hass, entry, "board_swap_total_mib")
    assert swap_size is not None and swap_size.state == "0.0"

    # a sampled selection of the user's list keeps verbatim naming
    expected_names = {
        "board_hostname": "hostname",
        "board_ip": "ip",
        "board_system": "system",
        "board_machine": "machine architecture",
        "board_release": "release",
        "board_distribution": "device os distribution",
        "board_module": "hardware name",
        "board_part_number": "699-level part number",
        "board_p_number": "p-number",
        "board_soc": "soc",
        "board_cuda_arch_bin": "cuda arch bin",
        "board_l4t": "l4t",
        "board_jetpack": "jetpack",
        "board_cuda": "cuda",
        "board_cudnn": "cudnn",
        "board_tensorrt": "tensorrt",
        "board_vpi": "vpi",
        "board_opencv": "opencv",
    }
    entries = _registry_entries(hass, entry)
    for suffix, name in expected_names.items():
        reg = entries.get(f"{DEVICE_ID}-{suffix}")
        assert reg is not None, f"missing {suffix}"
        assert reg.entity_category is er.EntityCategory.DIAGNOSTIC, suffix
        state = hass.states.get(reg.entity_id)
        assert state is not None
        assert state.attributes["friendly_name"].endswith(name), suffix

    # a board field that is not a diagnostics field never spawns an entity
    assert f"{DEVICE_ID}-board_serial_number" not in entries
    assert f"{DEVICE_ID}-board_model" not in entries


async def test_board_diagnostics_availability_gate(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A board section without the diagnostics fields yields no entities."""
    payload = full_jtop_status_payload()
    payload["sections"]["board"] = {"model": "legacy-orin"}
    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=IDENTITY_PAYLOAD)
    aioclient_mock.get(STATUS_URL, json=payload)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=dict(ENTRY_DATA),
        unique_id=DEVICE_ID + "-sparse",
        title="Jetson sparse",
        options=dict(OPTIONS),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # entity unique ids key off the ENTRY_DATA device id, not the entry's
    suffixes = {
        key.removeprefix(f"{DEVICE_ID}-") for key in _registry_entries(hass, entry)
    }
    assert not any(suffix.startswith("board_") for suffix in suffixes)


async def test_legacy_nested_board_still_feeds_hw_version(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An OLD agent's nested ``hardware.BoardIDs`` board section keeps
    feeding the device hw_version (graceful rollout)."""
    payload = full_jtop_status_payload()
    payload["sections"]["board"] = {
        "hardware": {"BoardIDs": ["350-LEGACY-0001 A00"], "P-Number": "p3767-0005"}
    }
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)
    assert entry.state is ConfigEntryState.LOADED
    assert _device(hass, entry).hw_version == "350-LEGACY-0001 A00"


async def test_memory_and_swap_display_precision(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Disk/memory/swap carry suggested_display_precision = 1
    (stored as the registry sensor option the frontend rounds with)."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    entries = _registry_entries(hass, entry)
    for suffix in ("memory_used", "swap_used", "disk_usage"):
        reg = entries[f"{DEVICE_ID}-{suffix}"]
        precision = (
            (reg.options or {}).get("sensor", {}).get("suggested_display_precision")
        )
        # memory/swap render GiB (2 dp); disk keeps 1
        expected = 2 if suffix != "disk_usage" else 1
        assert precision == expected, suffix


async def test_cpu_governor_unavailable_when_agent_serves_none(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The governor sensor is fed from agent data only — an agent
    without a governor source reports unavailable, never fabricated."""
    payload = full_jtop_status_payload()
    payload["sections"]["cpu"]["total"].pop("governor")
    entry = await _setup_entry(hass, aioclient_mock, status_payload=payload)
    governor = _state(hass, entry, "cpu_governor")
    assert governor is not None  # entity exists...
    assert governor.state == "unavailable"  # ...no fabricated governor


async def test_legacy_registry_entries_migrated_on_setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Entry v2 migration: old default-enabled detail rows become opt-in.

    - old per-mountpoint ``disk_usage_N`` entries are removed;
    - enabled per-core CPU, power-rail, codec and engine rows are disabled
      by integration (their values/payload stay registry-disabled);
    - ``power_total`` and the governor stay enabled;
    - a USER-disabled detail row is never touched;
    - once migrated, a user's later opt-in survives reloads.
    """
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    registry = er.async_get(hass)

    # Simulate a pre-v2 registry: detail rows were default-enabled (or
    # user-disabled), plus an old per-mountpoint disk ghost.
    registry.async_get_or_create(
        "sensor",
        "jolt",
        f"{DEVICE_ID}-disk_usage_9",
        config_entry=entry,
        suggested_object_id="legacy_disk_ghost",
    )
    entries = _registry_entries(hass, entry)
    for suffix in (
        "cpu_core_1_utilization",
        "engine_vic_load",
        "power_vdd_in",
    ):
        registry.async_update_entity(
            entries[f"{DEVICE_ID}-{suffix}"].entity_id or "",
            disabled_by=None,
        )
    core_2 = entries[f"{DEVICE_ID}-cpu_core_2_utilization"]
    registry.async_update_entity(
        core_2.entity_id or "", disabled_by=er.RegistryEntryDisabler.USER
    )
    hass.config_entries.async_update_entry(entry, version=1)

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    entries = _registry_entries(hass, entry)
    # the legacy per-mount disk entry is gone (dedupe → single disk_usage)
    assert f"{DEVICE_ID}-disk_usage_9" not in entries
    # old default-enabled detail rows are now registry-disabled
    for suffix in (
        "cpu_core_1_utilization",
        "engine_vic_load",
        "power_vdd_in",
    ):
        assert (
            entries[f"{DEVICE_ID}-{suffix}"].disabled_by
            is er.RegistryEntryDisabler.INTEGRATION
        ), suffix
    # user-disabled row keeps its user disable reason
    assert (
        entries[f"{DEVICE_ID}-cpu_core_2_utilization"].disabled_by
        is er.RegistryEntryDisabler.USER
    )
    # aggregates stay visible
    assert entries[f"{DEVICE_ID}-power_total"].disabled_by is None
    assert entries[f"{DEVICE_ID}-cpu_governor"].disabled_by is None

    # A user opt-in after the one-time migration persists across reloads.
    registry.async_update_entity(
        entries[f"{DEVICE_ID}-cpu_core_1_utilization"].entity_id or "",
        disabled_by=None,
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    entries = _registry_entries(hass, entry)
    assert entries[f"{DEVICE_ID}-cpu_core_1_utilization"].disabled_by is None

    # The enabled-by-default flip for the jetson_clocks boot switch must
    # also heal registries created while it was default-disabled — HA
    # never re-evaluates ``enabled_default`` on an existing entry.
    # Fresh row: the pass above no-op'd the enabled switch on this reload.
    assert entries[f"{DEVICE_ID}-jetson_clocks_on_boot"].disabled_by is None

    # Pre-flip registry: the switch registered disabled-by-integration…
    on_boot = entries[f"{DEVICE_ID}-jetson_clocks_on_boot"]
    registry.async_update_entity(
        on_boot.entity_id or "", disabled_by=er.RegistryEntryDisabler.INTEGRATION
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    entries = _registry_entries(hass, entry)
    # …is healed by the same pass; enabled rows are never touched.
    assert entries[f"{DEVICE_ID}-jetson_clocks_on_boot"].disabled_by is None
    assert entries[f"{DEVICE_ID}-jetson_clocks_switch"].disabled_by is None
    # Materialized in the same load, not one reload later — this pins the
    # setup-order claim against a future PLATFORMS reorder.
    on_boot_reg = entries[f"{DEVICE_ID}-jetson_clocks_on_boot"]
    assert hass.states.get(on_boot_reg.entity_id or "") is not None

    # A USER-disabled switch survives every pass (preference, not legacy).
    on_boot = entries[f"{DEVICE_ID}-jetson_clocks_on_boot"]
    registry.async_update_entity(
        on_boot.entity_id or "", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    entries = _registry_entries(hass, entry)
    assert (
        entries[f"{DEVICE_ID}-jetson_clocks_on_boot"].disabled_by
        is er.RegistryEntryDisabler.USER
    )


async def test_removed_mirror_sensors_are_registry_purged(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Consolidation round item 1: the pre-removal registry ghosts are deleted.

    Registries from before the fan_profile / jetson_clocks / nvpmodel sensor
    removal keep their (now orphaned) entries until the setup-time
    migration deletes them — the classes never produce entities again, so
    these rows are always ghosts (no disabled-by guard applies).
    """
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    registry = er.async_get(hass)
    for suffix in ("fan_profile", "jetson_clocks", "nvpmodel"):
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{DEVICE_ID}-{suffix}",
            config_entry=entry,
        )
    # The pre-gate gpu_scaling_3d row is a ghost too (item 3): the fixture
    # stats serve no 3d_scaling, so the number platform never adds it.
    registry.async_get_or_create(
        "number",
        DOMAIN,
        f"{DEVICE_ID}-gpu_scaling_3d",
        config_entry=entry,
    )

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    entries = _registry_entries(hass, entry)
    for suffix in ("fan_profile", "jetson_clocks", "nvpmodel", "gpu_scaling_3d"):
        assert f"{DEVICE_ID}-{suffix}" not in entries, suffix


async def test_gpu_ghost_purge_skipped_without_a_snapshot(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A None snapshot never purges the gpu row.

    Degraded start (agent unreachable at reload ⇒ coordinator.data None):
    the migration must keep a customized ``-gpu_scaling_3d`` row — a missing
    snapshot proves nothing about the gate. The trio rules are unconditional
    (those classes are gone regardless of data).
    """
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "number",
        DOMAIN,
        f"{DEVICE_ID}-gpu_scaling_3d",
        config_entry=entry,
    )
    registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-nvpmodel",
        config_entry=entry,
    )

    # Degraded reload: the status fetch fails ⇒ no snapshot at sync time.
    aioclient_mock.clear_requests()
    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=IDENTITY_PAYLOAD)
    aioclient_mock.get(STATUS_URL, status=500)
    aioclient_mock.get(
        agent_url(f"{API_V1_PREFIX}/control/jetson_clocks"), json={"boot": False}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    entries = _registry_entries(hass, entry)
    # The customized gpu row SURVIVES the data-less sync …
    assert entries.get(f"{DEVICE_ID}-gpu_scaling_3d") is not None
    # … while the removed-class ghosts still go (data-independent rule).
    assert entries.get(f"{DEVICE_ID}-nvpmodel") is None


async def test_telemetry_icons_match_the_consolidation_table(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Consolidation round item 5: the exact mdi icons on the sensor set."""
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    await _enable_detail_sensors(hass, entry, "cpu_core_0_utilization")
    expected = {
        "fan_speed": "mdi:fan",
        "cpu_utilization": "mdi:cpu-64-bit",
        "cpu_governor": "mdi:cpu-64-bit",
        "cpu_core_0_utilization": "mdi:cpu-64-bit",
        "gpu_utilization": "mdi:expansion-card",
        "gpu_frequency": "mdi:sine-wave",
        "memory_used": "mdi:memory",
        "swap_used": "mdi:file-swap",
        "board_hostname": "mdi:server-network",
        "board_ip": "mdi:ip-network",
        "board_system": "mdi:linux",
        "board_distribution": "mdi:linux",
        "board_module": "mdi:rename",
        "board_soc": "mdi:chip",
        "board_jetpack": "mdi:rocket-launch",
        "board_memory_total_mib": "mdi:memory",
        "board_swap_total_mib": "mdi:file-swap",
    }
    for suffix, icon in expected.items():
        state = _state(hass, entry, suffix)
        assert state is not None, suffix
        assert state.attributes["icon"] == icon, suffix


async def test_engine_migration_gates_on_section_being_served(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The engine heal skips rows whose section the entry does NOT serve.

    A pre-flip integration-disabled engine row on a device without the
    ``engines`` section stays hidden — re-enabling it would create a
    permanently-unavailable ghost.
    """
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=valid_status_payload()
    )
    registry = er.async_get(hass)
    ghost = registry.async_get_or_create(
        "sensor",
        "jolt",
        f"{DEVICE_ID}-engine_ape_load",
        config_entry=entry,
    )
    registry.async_update_entity(
        ghost.entity_id or "", disabled_by=er.RegistryEntryDisabler.INTEGRATION
    )

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    entries = _registry_entries(hass, entry)
    # no engines in this fixture ⇒ the row survives, still integration-hidden
    reg = entries.get(f"{DEVICE_ID}-engine_ape_load")
    assert reg is not None
    assert reg.disabled_by is er.RegistryEntryDisabler.INTEGRATION


def test_sensors_extract_number_guards_overflow_and_nonfinite() -> None:
    """Huge ints/non-finite payload scalars become None (never inf/nan)."""
    from custom_components.jolt.sensors_extract import _number

    huge = 10**400
    assert _number(huge) is None
    assert _number(-huge) is None
    assert _number(float("inf")) is None
    assert _number(float("nan")) is None
    assert _number(True) is None
    assert _number(2.5) == 2.5


def test_temperature_zone_limits_require_finite_positive() -> None:
    """Zone limit attrs accept only finite strictly-positive numbers; zero,
    negative and oversized values are omitted while the reading survives."""
    from custom_components.jolt.sensors_extract import _temperature_zone_records

    huge = 10**400
    zones = _temperature_zone_records(
        {
            "zones": [
                {
                    "name": "cpu",
                    "temp_c": 48.5,
                    "max_temp_c": 95.0,
                    "crit_temp_c": 97.0,
                },
                {"name": "zero", "temp_c": 47.0, "max_temp_c": 0, "crit_temp_c": -5},
                {
                    "name": "huge",
                    "temp_c": 46.0,
                    "max_temp_c": huge,
                    "crit_temp_c": huge,
                },
            ]
        }
    )
    assert (zones["cpu"].temp_c, zones["cpu"].max_temp_c, zones["cpu"].crit_temp_c) == (
        48.5,
        95.0,
        97.0,
    )
    assert (
        zones["zero"].temp_c,
        zones["zero"].max_temp_c,
        zones["zero"].crit_temp_c,
    ) == (
        47.0,
        None,
        None,
    )
    assert (
        zones["huge"].temp_c,
        zones["huge"].max_temp_c,
        zones["huge"].crit_temp_c,
    ) == (
        46.0,
        None,
        None,
    )

    legacy = _temperature_zone_records(
        {
            "cpu": {"temp": 48.5, "max": 95.0, "crit": 97.0},
            "zero": {"temp": 47.0, "max": 0, "crit": -5},
            "huge": {"temp": 46.0, "max": huge, "crit": huge},
        }
    )
    assert legacy["cpu"].max_temp_c == 95.0
    assert legacy["zero"].temp_c == 47.0
    assert legacy["zero"].max_temp_c is None and legacy["zero"].crit_temp_c is None
    assert legacy["huge"].temp_c == 46.0
    assert legacy["huge"].max_temp_c is None and legacy["huge"].crit_temp_c is None
