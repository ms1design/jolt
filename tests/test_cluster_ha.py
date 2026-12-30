"""Cluster grouping tests.

Two config entries stand in for two DGX Sparks: mutual ``cluster.peers``
references produce the Ⓓ candidate, ``async_confirm_cluster`` forms the
group (device + via_device + aggregates from responsive members only),
member loss degrades and hides the aggregates below 2 live members, and
disband removes the whole device tree again. Pure aggregate math is
unit-tested without HA.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt import get_runtime_data
from custom_components.jolt.cluster import (
    ClusterSnapshot,
    MemberStat,
    async_confirm_cluster,
    async_disband_cluster,
    build_member_stat,
    parse_cluster_identity,
)
from custom_components.jolt.const import (
    API_V1_PREFIX,
    CONF_CLUSTER_GROUP,
    CONF_CONTROLS_DISABLED,
    CONF_CONTROLS_ENABLE,
    CONF_DEVICE_ID,
    DOMAIN,
    EVENTS_ENDPOINT,
    IDENTITY_ENDPOINT,
    PING_ENDPOINT,
    SERVICES_ENDPOINT,
    STATUS_ENDPOINT,
)
from custom_components.jolt.transport import AgentSnapshot
from tests.helpers import PORT, TOKEN, device_by_identifier

HOST_A = "10.20.0.1"
HOST_B = "10.20.0.2"
HOST_C = "10.20.0.3"
HOST_OTHER = "10.20.0.99"  # a peer nobody configured — the solo-Spark gate
DEVICE_ID_A = "cafe00000000000a"
DEVICE_ID_B = "cafe00000000000b"
DEVICE_ID_C = "cafe00000000000c"

# Poll mode with a 60 s interval — the availability window is 3×60 = 180 s.
OPTIONS: dict[str, Any] = {"mode": "poll", "interval": 60}


def entry_data(host: str, device_id: str) -> dict[str, Any]:
    """One entry's data — the helpers.ENTRY_DATA shape, parametrised."""
    return {
        CONF_HOST: host,
        CONF_PORT: PORT,
        CONF_TOKEN: TOKEN,
        CONF_DEVICE_ID: device_id,
    }


def spark_identity(device_id: str, peers: list[str]) -> dict[str, Any]:
    """A dgx-spark identity carrying the ``cluster`` payload."""
    return {
        "agent": "0.1.0",
        "module": f"NVIDIA DGX Spark {device_id[-4:]}",
        "model": "DGX Spark",
        "cluster": {
            "score": 6,
            "signals": {"qsfp_200g_link": ["enp1s0"]},
            "peers": peers,
            "eligible": True,
        },
        "device_id": device_id,
    }


def spark_status(
    device_id: str,
    *,
    cpu: float = 10.0,
    gpu: float = 20.0,
    mem_used_mib: float = 1024.0,
    mem_total_mib: float = 8192.0,
    power_w: float = 50.0,
    temperature: dict[str, Any] | None = None,
    fan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A status payload in the DGX Spark flat shape (values as given)."""
    sections: dict[str, Any] = {
        "cpu": {"cpu_0": {"user": cpu}, "cpu_1": {"user": cpu}},
        "gpu": {"load": gpu, "clocks": {"sm": 1200.0, "sm_max": 2100.0}},
        "memory": {"used_mib": mem_used_mib, "total_mib": mem_total_mib},
        "power": {"total_w": power_w},
        "board": None,
    }
    if temperature is not None:
        sections["temperature"] = temperature
    if fan is not None:
        sections["fan"] = fan
    return {
        "meta": {
            "agent": "0.1.0",
            "device_id": device_id,
            "uptime": 3600.0,
            "interval": 1.0,
            "capabilities": {"providers": ["spark"], "controls": []},
        },
        "sections": sections,
        "errors": {},
    }


def mock_host(
    aioclient_mock: AiohttpClientMocker,
    host: str,
    device_id: str,
    identity: dict[str, Any],
    status: dict[str, Any] | None = None,
) -> None:
    """Ping + identity + status + stream mocks for one host."""
    base = f"http://{host}:{PORT}"
    aioclient_mock.get(
        f"{base}{PING_ENDPOINT}",
        json={"ok": True, "agent": "0.1.0", "device_id": device_id},
    )
    aioclient_mock.get(f"{base}{IDENTITY_ENDPOINT}", json=identity)
    aioclient_mock.get(
        f"{base}{STATUS_ENDPOINT}",
        json=status if status is not None else spark_status(device_id),
    )
    aioclient_mock.get(f"{base}{EVENTS_ENDPOINT}", params={"interval": "2.0"}, data=b"")
    # The services coordinator polls its own endpoint at setup — a valid
    # empty payload keeps the shared setup path quiet.
    aioclient_mock.get(f"{base}{SERVICES_ENDPOINT}", json={"servers": [], "meta": {}})


async def setup_host(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    *,
    host: str,
    device_id: str,
    peers: list[str],
    title: str,
    status: dict[str, Any] | None = None,
    entry_id: str | None = None,
    entry_options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """One loaded Spark entry for the given host/peers."""
    mock_host(aioclient_mock, host, device_id, spark_identity(device_id, peers), status)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data(host, device_id),
        unique_id=device_id,
        title=title,
        options=dict(entry_options if entry_options is not None else OPTIONS),
        entry_id=entry_id,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def all_registry(hass: HomeAssistant) -> dict[str, er.RegistryEntry]:
    """Every registry entry of the integration, keyed by unique_id."""
    ent_reg = er.async_get(hass)
    entries: dict[str, er.RegistryEntry] = {}
    for entry in hass.config_entries.async_entries(DOMAIN):
        for reg in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
            if reg.unique_id is not None:
                entries[reg.unique_id] = reg
    return entries


def state_of(hass: HomeAssistant, unique_id: str):
    """The live state of the entity carrying ``unique_id`` (or None)."""
    reg = all_registry(hass).get(unique_id)
    assert reg is not None and reg.entity_id is not None
    return hass.states.get(reg.entity_id)


async def enable_entity(hass: HomeAssistant, unique_id: str) -> None:
    """Registry-enable a Ⓓ entity and reload its entry (house pattern).

    Disabled-at-add entities are skipped by the platform; flipping the flag
    alone never materialises them (tests/test_control_entities.py).
    """
    registry = er.async_get(hass)
    reg = next(
        (r for r in er.async_get(hass).entities.values() if r.unique_id == unique_id),
        None,
    )
    assert reg is not None and reg.entity_id is not None
    assert reg.config_entry_id is not None
    registry.async_update_entity(reg.entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(reg.config_entry_id)
    await hass.async_block_till_done()


async def confirmed_pair(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> tuple[MockConfigEntry, MockConfigEntry, str]:
    """Two mutual entries + a confirmed group; returns (a, b, uuid)."""
    entry_a = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B],
        title="Spark A",
        status=spark_status(
            DEVICE_ID_A, cpu=10.0, gpu=20.0, mem_used_mib=1024.0, power_w=50.0
        ),
    )
    entry_b = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_B,
        device_id=DEVICE_ID_B,
        peers=[HOST_A],
        title="Spark B",
        status=spark_status(
            DEVICE_ID_B, cpu=30.0, gpu=40.0, mem_used_mib=2048.0, power_w=70.0
        ),
    )
    group_uuid = async_confirm_cluster(hass, entry_a, entry_b)
    await hass.async_block_till_done()
    return entry_a, entry_b, group_uuid


# --------------------------------------------------------------- pure units --


@pytest.mark.parametrize(
    ("identity", "expected"),
    [
        ({}, None),
        ({"cluster": "garbage"}, None),
        (
            {"cluster": {"score": 6, "peers": ["10.0.0.2"], "eligible": True}},
            (6, ("10.0.0.2",), True),
        ),
        # Garbage fields degrade to empty, never raise.
        ({"cluster": {"score": "6", "peers": "nope"}}, (0, (), False)),
        ({"cluster": {"peers": [1, "10.0.0.3", None]}}, (0, ("10.0.0.3",), False)),
    ],
)
def test_parse_cluster_identity(identity: dict[str, Any], expected: Any) -> None:
    """The identity.cluster parse degrades to empty on garbage."""
    parsed = parse_cluster_identity(identity)
    if expected is None:
        assert parsed is None
    else:
        assert parsed is not None
        assert (parsed.score, parsed.peers, parsed.eligible) == expected


def _stat(title: str, **overrides: Any) -> MemberStat:
    values: dict[str, Any] = {
        "entry_id": title,
        "title": title,
        "host": f"10.0.0.{title}",
        "online": True,
        "cpu_percent": None,
        "gpu_percent": None,
        "mem_used_mib": None,
        "mem_total_mib": None,
        "gpu_power_w": None,
        "qsfp_interfaces": (),
    }
    values.update(overrides)
    return MemberStat(**values)  # type: ignore[arg-type]


def _member_from_sections(
    title: str,
    sections: dict[str, Any],
    *,
    online: bool = True,
    hostname: str | None = None,
) -> MemberStat:
    """Build one MemberStat from raw sections (offline when requested)."""
    from types import SimpleNamespace

    snapshot = (
        AgentSnapshot(
            agent="0.1.0",
            device_id=f"dev-{title}",
            uptime=1.0,
            interval=1.0,
            capabilities={},
            sections=sections,
            errors={},
        )
        if online
        else None
    )
    coordinator = SimpleNamespace(available=online, data=snapshot)
    identity = {"hostname": hostname} if hostname is not None else {}
    return build_member_stat(title, title, f"10.0.0.{title}", coordinator, identity)


def test_median_helper() -> None:
    """Median: odd middle, even average, 1-decimal round; None on empty."""
    from custom_components.jolt.cluster import _median

    assert _median([]) is None
    assert _median([1.0]) == 1.0
    assert _median([3.0, 1.0, 2.0]) == 2.0
    assert _median([1.0, 2.0]) == 1.5
    assert _median([1.0, 1.2]) == 1.1


def test_member_temperature_and_fan_extraction() -> None:
    """Flat Spark, legacy jtop and fallback zone/fan shapes map purely."""
    spark = _member_from_sections(
        "a",
        {
            "temperature": {
                "zones": [
                    {
                        "name": "CPU",
                        "temp_c": 55.0,
                        "max_temp_c": 90.0,
                        "crit_temp_c": 105.0,
                    },
                    {
                        "name": "GPU",
                        "temp_c": 52.0,
                        "max_temp_c": 85.0,
                        "crit_temp_c": 100.0,
                    },
                    {"name": "TGPU", "temp_c": 40.0},
                ]
            },
            "fan": {"rpm": [1800], "pwm": [62.7]},
        },
    )
    assert spark.gpu_temperature_c == 52.0  # GPU preferred over TGPU
    assert spark.cpu_temperature_c == 55.0
    assert spark.cpu_temperature_source == "cpu"
    assert spark.max_temperature_c == 55.0
    assert spark.max_temp_c == 90.0
    assert spark.crit_temp_c == 105.0
    assert spark.fan_rpm == 1800.0
    assert spark.fan_percent == 62.7

    fallback = _member_from_sections(
        "b",
        {
            "temperature": {
                "zones": [
                    {"name": "TGPU", "temp_c": 61.5},
                    {"name": "TSOC", "temp_c": 47.2, "max_temp_c": 95.0},
                ]
            }
        },
    )
    assert fallback.gpu_temperature_c == 61.5
    assert fallback.cpu_temperature_c == 47.2
    assert fallback.cpu_temperature_source == "soc"
    assert fallback.max_temperature_c == 61.5
    assert fallback.max_temp_c == 95.0
    assert fallback.crit_temp_c is None
    assert fallback.fan_rpm is None
    assert fallback.fan_percent is None

    jtop = _member_from_sections(
        "c",
        {
            "temperature": {
                "gpu": {"temp": 44.0, "max": 80.0, "crit": 95.0},
                "cpu": {"temp": 58.0, "max": 92.0},
            },
            "fan": {"pwmfan": {"speed": [35.0, 50.0], "rpm": [2100.0, 2500.0]}},
        },
    )
    assert jtop.gpu_temperature_c == 44.0
    assert jtop.cpu_temperature_c == 58.0
    assert jtop.cpu_temperature_source == "cpu"
    assert jtop.max_temperature_c == 58.0
    assert jtop.max_temp_c == 92.0
    assert jtop.crit_temp_c == 95.0
    assert jtop.fan_rpm == 2300.0
    assert jtop.fan_percent == 42.5


def test_member_extraction_malformed_and_offline() -> None:
    """Malformed/negative/oversized values degrade to None; offline all None."""
    malformed = _member_from_sections(
        "d",
        {
            "temperature": {
                "zones": [
                    {"name": 5, "temp_c": 30.0},
                    {
                        "name": "GPU",
                        "temp_c": float("inf"),
                        "max_temp_c": -5.0,
                        "crit_temp_c": 10**400,
                    },
                    {"name": "CPU", "temp_c": True, "max_temp_c": None},
                    "garbage",
                ]
            },
            "fan": {
                "rpm": [10**400, "bad", True, float("nan"), 1200.0],
                "pwm": [None, -1.0],
            },
        },
    )
    assert malformed.gpu_temperature_c is None
    assert malformed.cpu_temperature_c is None
    assert malformed.cpu_temperature_source is None
    assert malformed.max_temperature_c is None
    assert malformed.max_temp_c is None
    assert malformed.crit_temp_c is None
    assert malformed.fan_rpm == 1200.0
    assert malformed.fan_percent == -1.0

    offline = _member_from_sections(
        "e",
        {
            "temperature": {"zones": [{"name": "GPU", "temp_c": 50.0}]},
            "fan": {"rpm": [1800], "pwm": [40.0]},
        },
        online=False,
    )
    assert not offline.online
    assert offline.gpu_temperature_c is None
    assert offline.cpu_temperature_c is None
    assert offline.cpu_temperature_source is None
    assert offline.max_temperature_c is None
    assert offline.max_temp_c is None
    assert offline.crit_temp_c is None
    assert offline.fan_rpm is None
    assert offline.fan_percent is None


def test_cluster_temperature_fan_aggregates() -> None:
    """Medians/min/max over live members; offline skipped; limits max positive."""
    snapshot = ClusterSnapshot(
        members=(
            _stat(
                "a",
                hostname="spark-a",
                gpu_temperature_c=50.0,
                cpu_temperature_c=40.0,
                cpu_temperature_source="cpu",
                max_temperature_c=55.0,
                max_temp_c=85.0,
                crit_temp_c=100.0,
                fan_rpm=1000.0,
                fan_percent=30.0,
            ),
            _stat(
                "b",
                hostname="spark-b",
                gpu_temperature_c=60.0,
                cpu_temperature_c=50.0,
                cpu_temperature_source="soc",
                max_temperature_c=65.0,
                max_temp_c=90.0,
                crit_temp_c=105.0,
                fan_rpm=2000.0,
                fan_percent=50.0,
            ),
            _stat(
                "c",
                online=False,
                hostname="spark-c",
                gpu_temperature_c=99.0,
                cpu_temperature_c=99.0,
                cpu_temperature_source="cpu",
                max_temperature_c=99.0,
                max_temp_c=999.0,
                crit_temp_c=999.0,
                fan_rpm=9999.0,
                fan_percent=99.0,
            ),
        )
    )
    assert snapshot.gpu_temperature_median == 55.0
    assert snapshot.gpu_temperature_min == 50.0
    assert snapshot.gpu_temperature_max == 60.0
    assert snapshot.gpu_temperature_per_member == {
        "a": {"hostname": "spark-a", "value": 50.0},
        "b": {"hostname": "spark-b", "value": 60.0},
        "c": {"hostname": "spark-c", "value": None},
    }
    assert snapshot.cpu_temperature_median == 45.0
    assert snapshot.cpu_temperature_min == 40.0
    assert snapshot.cpu_temperature_max == 50.0
    assert snapshot.cpu_temperature_per_member == {
        "a": {"hostname": "spark-a", "value": 40.0, "source": "cpu"},
        "b": {"hostname": "spark-b", "value": 50.0, "source": "soc"},
        "c": {"hostname": "spark-c", "value": None, "source": None},
    }
    assert snapshot.max_temperature_median == 60.0
    assert snapshot.max_temperature_min == 55.0
    assert snapshot.max_temperature_max == 65.0
    assert snapshot.max_temperature_per_member["a"]["value"] == 55.0
    assert snapshot.max_temperature_per_member["c"]["value"] is None
    assert snapshot.fan_rpm_median == 1500.0
    assert snapshot.fan_rpm_min == 1000.0
    assert snapshot.fan_rpm_max == 2000.0
    assert snapshot.fan_rpm_per_member["c"]["value"] is None
    assert snapshot.fan_percent_median == 40.0
    assert snapshot.fan_percent_min == 30.0
    assert snapshot.fan_percent_max == 50.0
    assert snapshot.temperature_limit_c == 90.0
    assert snapshot.crit_limit_c == 105.0

    empty = ClusterSnapshot(
        members=(
            _stat("x", hostname="hx"),
            _stat("y", hostname="hy"),
        )
    )
    assert empty.gpu_temperature_median is None
    assert empty.cpu_temperature_median is None
    assert empty.max_temperature_max is None
    assert empty.fan_rpm_median is None
    assert empty.fan_percent_median is None
    assert empty.temperature_limit_c is None
    assert empty.crit_limit_c is None
    assert empty.cpu_temperature_per_member == {
        "x": {"hostname": "hx", "value": None, "source": None},
        "y": {"hostname": "hy", "value": None, "source": None},
    }


def test_cluster_temperature_fan_entities_render() -> None:
    """Entity render: medians, per-member contract, limits, units/precision."""
    from types import SimpleNamespace

    from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

    from custom_components.jolt.cluster import (
        ClusterCpuTemperatureSensor,
        ClusterFanPercentSensor,
        ClusterFanRpmSensor,
        ClusterGpuTemperatureSensor,
        ClusterMaxTemperatureSensor,
    )

    snapshot = ClusterSnapshot(
        members=(
            _stat(
                "a",
                hostname="spark-a",
                gpu_temperature_c=50.0,
                cpu_temperature_c=40.0,
                cpu_temperature_source="cpu",
                max_temperature_c=55.0,
                max_temp_c=85.0,
                crit_temp_c=100.0,
                fan_rpm=1000.0,
                fan_percent=30.0,
            ),
            _stat(
                "b",
                hostname="spark-b",
                gpu_temperature_c=60.0,
                cpu_temperature_c=50.0,
                cpu_temperature_source="soc",
                max_temperature_c=65.0,
                max_temp_c=90.0,
                crit_temp_c=105.0,
                fan_rpm=2000.0,
                fan_percent=50.0,
            ),
        )
    )
    group = SimpleNamespace(uuid="u1", coordinator=SimpleNamespace(data=snapshot))
    gpu = ClusterGpuTemperatureSensor(group)  # type: ignore[arg-type]
    assert gpu.unique_id == "cluster-u1-gpu_temperature"
    assert gpu.device_class == SensorDeviceClass.TEMPERATURE
    assert gpu.native_unit_of_measurement == "°C"
    assert gpu.state_class == SensorStateClass.MEASUREMENT
    assert gpu.suggested_display_precision == 1
    assert gpu.translation_key == "gpu_temperature"
    assert gpu.native_value == 55.0
    assert gpu.extra_state_attributes == {
        "min": 50.0,
        "max": 60.0,
        "per_member": {
            "a": {"hostname": "spark-a", "value": 50.0},
            "b": {"hostname": "spark-b", "value": 60.0},
        },
        "max_temp_c": 90.0,
        "crit_temp_c": 105.0,
    }

    cpu = ClusterCpuTemperatureSensor(group)  # type: ignore[arg-type]
    assert cpu.unique_id == "cluster-u1-cpu_temperature"
    assert cpu.native_value == 45.0
    assert cpu.extra_state_attributes["per_member"] == {
        "a": {"hostname": "spark-a", "value": 40.0, "source": "cpu"},
        "b": {"hostname": "spark-b", "value": 50.0, "source": "soc"},
    }

    hottest = ClusterMaxTemperatureSensor(group)  # type: ignore[arg-type]
    assert hottest.unique_id == "cluster-u1-max_temperature"
    assert hottest.native_value == 65.0
    assert hottest.extra_state_attributes["min"] == 55.0
    assert hottest.extra_state_attributes["max"] == 65.0
    assert hottest.extra_state_attributes["per_member"]["a"]["value"] == 55.0

    fan_rpm = ClusterFanRpmSensor(group)  # type: ignore[arg-type]
    assert fan_rpm.unique_id == "cluster-u1-fan_rpm"
    assert fan_rpm.native_unit_of_measurement == "RPM"
    assert fan_rpm.suggested_display_precision == 0
    assert fan_rpm.native_value == 1500.0
    assert fan_rpm.extra_state_attributes == {
        "min": 1000.0,
        "max": 2000.0,
        "per_member": {
            "a": {"hostname": "spark-a", "value": 1000.0},
            "b": {"hostname": "spark-b", "value": 2000.0},
        },
    }

    fan_percent = ClusterFanPercentSensor(group)  # type: ignore[arg-type]
    assert fan_percent.unique_id == "cluster-u1-fan_percent"
    assert fan_percent.native_unit_of_measurement == "%"
    assert fan_percent.suggested_display_precision == 1
    assert fan_percent.native_value == 40.0
    assert fan_percent.extra_state_attributes == {
        "min": 30.0,
        "max": 50.0,
        "per_member": {
            "a": {"hostname": "spark-a", "value": 30.0},
            "b": {"hostname": "spark-b", "value": 50.0},
        },
    }


def test_cluster_temperature_fan_entity_gating() -> None:
    """Gated on live >= 2 and any live value; datasets lacking fans hide them."""
    from types import SimpleNamespace

    from custom_components.jolt.cluster import _cluster_sensor_entities

    def keys(snapshot: ClusterSnapshot) -> set[str]:
        group = SimpleNamespace(uuid="u1", coordinator=SimpleNamespace(data=snapshot))
        return set(_cluster_sensor_entities(group, snapshot))  # type: ignore[arg-type]

    gated = {
        "cluster-u1-gpu_temperature",
        "cluster-u1-cpu_temperature",
        "cluster-u1-max_temperature",
        "cluster-u1-fan_rpm",
        "cluster-u1-fan_percent",
    }
    full = ClusterSnapshot(
        members=(
            _stat(
                "a",
                gpu_temperature_c=50.0,
                cpu_temperature_c=40.0,
                max_temperature_c=55.0,
                fan_rpm=1000.0,
                fan_percent=30.0,
            ),
            _stat(
                "b",
                gpu_temperature_c=60.0,
                cpu_temperature_c=50.0,
                max_temperature_c=65.0,
                fan_rpm=2000.0,
                fan_percent=50.0,
            ),
        )
    )
    assert gated <= keys(full)

    no_data = ClusterSnapshot(members=(_stat("a"), _stat("b")))
    assert not keys(no_data) & gated

    single_live = ClusterSnapshot(
        members=(
            _stat(
                "a",
                gpu_temperature_c=50.0,
                cpu_temperature_c=40.0,
                max_temperature_c=55.0,
                fan_rpm=1000.0,
                fan_percent=30.0,
            ),
            _stat("b", online=False, gpu_temperature_c=60.0),
        )
    )
    assert not keys(single_live) & gated

    temp_only = ClusterSnapshot(
        members=(
            _stat("a", max_temperature_c=55.0),
            _stat("b", max_temperature_c=65.0),
        )
    )
    temp_keys = keys(temp_only)
    assert "cluster-u1-max_temperature" in temp_keys
    assert "cluster-u1-fan_rpm" not in temp_keys
    assert "cluster-u1-fan_percent" not in temp_keys

    percent_only = ClusterSnapshot(
        members=(
            _stat("a", fan_percent=30.0),
            _stat("b", fan_percent=50.0),
        )
    )
    percent_keys = keys(percent_only)
    assert "cluster-u1-fan_percent" in percent_keys
    assert "cluster-u1-fan_rpm" not in percent_keys

    one_reporting = ClusterSnapshot(
        members=(
            _stat("a", gpu_temperature_c=50.0),
            _stat("b"),
        )
    )
    assert "cluster-u1-gpu_temperature" in keys(one_reporting)


def test_cluster_aggregate_translations_present() -> None:
    """The five new sensor translation keys exist in strings.json."""
    import json
    from pathlib import Path

    path = (
        Path(__file__).resolve().parent.parent
        / "custom_components"
        / "jolt"
        / "strings.json"
    )
    sensors = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]
    expected = {
        "gpu_temperature": "GPU temperature",
        "cpu_temperature": "CPU temperature",
        "max_temperature": "max temperature",
        "fan_rpm": "fan RPM",
        "fan_percent": "fan percent",
    }
    for key, name in expected.items():
        assert sensors[key]["name"] == name


def test_aggregate_math_partial_members() -> None:
    """Aggregates run over responsive members only (availability)."""
    snapshot = ClusterSnapshot(
        members=(
            _stat(
                "a",
                cpu_percent=10.0,
                gpu_percent=20.0,
                mem_used_mib=1024.0,
                mem_total_mib=8192.0,
                gpu_power_w=50.0,
            ),
            _stat(
                "b",
                cpu_percent=30.0,
                gpu_percent=40.0,
                mem_used_mib=2048.0,
                mem_total_mib=8192.0,
                gpu_power_w=70.0,
            ),
            _stat("c", online=False, cpu_percent=99.0, gpu_power_w=999.0),
        )
    )
    assert snapshot.degraded
    assert [m.title for m in snapshot.live] == ["a", "b"]
    assert snapshot.cpu_avg == 20.0
    assert snapshot.cpu_max == 30.0
    assert snapshot.gpu_avg == 30.0
    assert snapshot.mem_used_sum_mib == 3072.0
    assert snapshot.mem_total_sum_mib == 16384.0
    assert snapshot.mem_percent == 18.8
    assert snapshot.gpu_power_sum_w == 120.0
    assert snapshot.online_count == 2
    assert snapshot.offline_titles == ["c"]
    assert set(snapshot.cpu_per_member) == {"a", "b"}


def test_combined_rail_counted_once() -> None:
    """VDD_CPU_GPU_CV is allocated once (GPU), never in both totals."""
    from custom_components.jolt.cluster import _power_parts
    from custom_components.jolt.transport import AgentSnapshot

    snapshot = AgentSnapshot(
        agent="0.1.0",
        device_id="dev",
        uptime=1.0,
        interval=1.0,
        capabilities={},
        sections={
            "power": {
                "total_w": 100.0,
                "rails": {
                    "VDD_GPU": 10.0,
                    "VDD_CPU_SOC_MSS": 5.0,
                    "VDD_CPU_GPU_CV": 7.0,
                    "VDD_IN": 100.0,
                },
            }
        },
        errors={},
    )
    total, gpu, cpu = _power_parts(snapshot)
    assert total == 100.0
    assert gpu == 17.0  # VDD_GPU + combined rail once
    assert cpu == 5.0  # CPU-only rail; combined not double-counted
    assert gpu + cpu == 22.0

    legacy = AgentSnapshot(
        agent="0.1.0",
        device_id="dev",
        uptime=1.0,
        interval=1.0,
        capabilities={},
        sections={
            "power": {
                "rail": {
                    "VDD_GPU": {"power": 10.0},
                    "VDD_CPU_SOC_MSS": {"power": 5.0},
                    "VDD_CPU_GPU_CV": {"power": 7.0},
                },
                "tot": {"power": 22.0},
            }
        },
        errors={},
    )
    total, gpu, cpu = _power_parts(legacy)
    assert total == 22.0
    assert gpu == 17.0
    assert cpu == 5.0


def test_aggregate_math_skips_missing_values() -> None:
    """``None`` readings never block or pollute the aggregate."""
    snapshot = ClusterSnapshot(
        members=(
            _stat("a", cpu_percent=10.0, gpu_percent=None, mem_used_mib=None),
            _stat("b", cpu_percent=None, gpu_percent=50.0, mem_used_mib=512.0),
        )
    )
    assert not snapshot.degraded
    assert snapshot.cpu_avg == 10.0  # only "a" reports cpu
    assert snapshot.gpu_avg == 50.0
    assert snapshot.mem_used_sum_mib == 512.0
    assert snapshot.mem_percent is None  # no total reported
    empty = ClusterSnapshot(members=())
    assert empty.cpu_avg is None and empty.degraded is False


def test_build_member_stat_offline_and_online() -> None:
    """Offline/unavailable members stat as offline; online ones carry values."""
    from types import SimpleNamespace

    identity = {"cluster": {"signals": {"qsfp_200g_link": ["enp1s0"]}}}
    offline = build_member_stat(
        "e1",
        "Spark 1",
        "10.0.0.1",
        SimpleNamespace(available=False, data=None),
        identity,
    )
    assert not offline.online and offline.cpu_percent is None
    assert offline.qsfp_interfaces == ("enp1s0",)  # identity survives outage

    class _Coordinator:
        available = True
        data = None

    from custom_components.jolt.transport import parse_status_payload

    _Coordinator.data = parse_status_payload(  # type: ignore[attr-defined]
        spark_status("e2", cpu=7.0, gpu=8.0, mem_used_mib=256.0, power_w=12.0)
    )
    online = build_member_stat("e2", "Spark 2", "10.0.0.2", _Coordinator(), identity)
    assert online.online
    assert online.cpu_percent == 7.0
    assert online.gpu_percent == 8.0
    assert online.mem_used_mib == 256.0
    assert online.total_power_w == 12.0
    assert online.gpu_power_w is None  # spark: no rails


# ------------------------------------------------------------- candidate Ⓓ --


async def test_mutual_peers_one_candidate_each(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A↔B mutual reference: exactly ONE candidate sensor per entry, ``on``."""
    await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B],
        title="Spark A",
    )
    await setup_host(
        hass,
        aioclient_mock,
        host=HOST_B,
        device_id=DEVICE_ID_B,
        peers=[HOST_A],
        title="Spark B",
    )
    registry = all_registry(hass)
    candidates = {
        uid: reg for uid, reg in registry.items() if uid.endswith("-cluster_candidate")
    }
    # Dedupe: each side probes the other — one candidate entity per entry.
    assert set(candidates) == {
        f"{DEVICE_ID_A}-cluster_candidate",
        f"{DEVICE_ID_B}-cluster_candidate",
    }
    await enable_entity(hass, f"{DEVICE_ID_A}-cluster_candidate")
    await enable_entity(hass, f"{DEVICE_ID_B}-cluster_candidate")
    state_a = state_of(hass, f"{DEVICE_ID_A}-cluster_candidate")
    state_b = state_of(hass, f"{DEVICE_ID_B}-cluster_candidate")
    assert state_a is not None and state_a.state == "on"
    assert state_b is not None and state_b.state == "on"
    assert state_a.attributes["peers"] == [
        {
            "entry_id": candidates[f"{DEVICE_ID_B}-cluster_candidate"].config_entry_id,
            "title": "Spark B",
            "host": HOST_B,
        }
    ]


async def test_solo_spark_no_prompt(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Eligible but no mutual peer match ⇒ no prompt (gate)."""
    await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_OTHER],
        title="Solo Spark",
    )
    await enable_entity(hass, f"{DEVICE_ID_A}-cluster_candidate")
    state = state_of(hass, f"{DEVICE_ID_A}-cluster_candidate")
    assert state is not None and state.state == "off"


async def test_one_way_reference_no_prompt(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A names B but B does not name A ⇒ provisional cluster needs MUTUAL refs."""
    await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B],
        title="Spark A",
    )
    await setup_host(
        hass,
        aioclient_mock,
        host=HOST_B,
        device_id=DEVICE_ID_B,
        peers=[],
        title="Spark B",
    )
    await enable_entity(hass, f"{DEVICE_ID_A}-cluster_candidate")
    state = state_of(hass, f"{DEVICE_ID_A}-cluster_candidate")
    assert state is not None and state.state == "off"


# ---------------------------------------------------- confirm ⇒ cluster tree --


async def test_confirm_forms_cluster(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Confirm ⇒ options uuid, cluster device, via_device, aggregate entities."""
    entry_a, entry_b, group_uuid = await confirmed_pair(hass, aioclient_mock)

    # Options persist the confirmation on both members.
    assert entry_a.options[CONF_CLUSTER_GROUP] == group_uuid
    assert entry_b.options[CONF_CLUSTER_GROUP] == group_uuid

    # The cluster device (naming + identity-derived model).
    cluster_device = device_by_identifier(hass, (DOMAIN, f"jolt_cluster_{group_uuid}"))
    assert cluster_device is not None
    assert cluster_device.name == "DGX Spark Cluster (2 members)"
    # <product name> Cluster — the primary member's identity model.
    assert cluster_device.model == "DGX Spark Cluster"

    # Members hang under the cluster device (registry via_device update).
    for device_id in (DEVICE_ID_A, DEVICE_ID_B):
        member = device_by_identifier(hass, (DOMAIN, device_id))
        assert member is not None
        assert member.via_device_id == cluster_device.id

    # The aggregate entities exist with stable cluster-<uuid> unique ids.
    cpu = state_of(hass, f"cluster-{group_uuid}-cpu_utilization")
    gpu = state_of(hass, f"cluster-{group_uuid}-gpu_utilization")
    memory = state_of(hass, f"cluster-{group_uuid}-memory_used")
    total_power = state_of(hass, f"cluster-{group_uuid}-total_power")
    online = state_of(hass, f"cluster-{group_uuid}-members_online")
    degraded = state_of(hass, f"cluster-{group_uuid}-degraded")
    assert cpu is not None and cpu.state == "20.0"  # avg of 10 and 30
    assert cpu.attributes["max"] == 30.0
    assert cpu.attributes["per_member"] == {"Spark A": 10.0, "Spark B": 30.0}
    assert gpu is not None and gpu.state == "30.0"
    assert memory is not None and memory.state == "3.0"
    assert memory.attributes["per_member"] == {"Spark A": 1.0, "Spark B": 2.0}
    assert memory.attributes["total_gib"] == 16.0
    assert memory.attributes["percent"] == 18.8
    assert total_power is not None and total_power.state == "120.0"
    # data-gated: the fixture members serve no GPU rails => no entity
    assert f"cluster-{group_uuid}-gpu_power" not in all_registry(hass)
    assert online is not None and online.state == "2/2"
    assert online.attributes["offline"] == []
    assert degraded is not None and degraded.state == "off"
    # Ⓓ interconnect: registry-gated (disabled by default), rendered as a
    # pure unit below — dynamic cluster entities are recreated disabled on
    # removal/re-add churn, so state assertions would fight the sync.
    interconnect_reg = all_registry(hass).get(f"cluster-{group_uuid}-interconnect")
    assert interconnect_reg is not None and interconnect_reg.disabled_by is not None

    # The candidate prompt is suppressed once confirmed.
    await enable_entity(hass, f"{DEVICE_ID_A}-cluster_candidate")
    candidate = state_of(hass, f"{DEVICE_ID_A}-cluster_candidate")
    assert candidate is not None and candidate.state == "off"


async def test_confirm_forms_cluster_temperature_fan_aggregates(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Temperature/fan entities render medians, ranges, limits and sources."""
    status_a = spark_status(
        DEVICE_ID_A,
        temperature={
            "zones": [
                {
                    "name": "CPU",
                    "temp_c": 55.0,
                    "max_temp_c": 90.0,
                    "crit_temp_c": 105.0,
                },
                {
                    "name": "GPU",
                    "temp_c": 52.0,
                    "max_temp_c": 85.0,
                    "crit_temp_c": 100.0,
                },
            ]
        },
        fan={"rpm": [1800], "pwm": [62.7]},
    )
    status_b = spark_status(
        DEVICE_ID_B,
        temperature={
            "zones": [
                {
                    "name": "CPU",
                    "temp_c": 65.0,
                    "max_temp_c": 92.0,
                    "crit_temp_c": 105.0,
                },
                {
                    "name": "GPU",
                    "temp_c": 62.0,
                    "max_temp_c": 85.0,
                    "crit_temp_c": 100.0,
                },
            ]
        },
        fan={"rpm": [2200], "pwm": [52.7]},
    )
    entry_a = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B],
        title="Spark A",
        status=status_a,
    )
    entry_b = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_B,
        device_id=DEVICE_ID_B,
        peers=[HOST_A],
        title="Spark B",
        status=status_b,
    )
    group_uuid = async_confirm_cluster(hass, entry_a, entry_b)
    await hass.async_block_till_done()

    prefix = f"cluster-{group_uuid}-"
    registry = all_registry(hass)
    for suffix in (
        "gpu_temperature",
        "cpu_temperature",
        "max_temperature",
        "fan_rpm",
        "fan_percent",
    ):
        assert f"{prefix}{suffix}" in registry

    gpu = state_of(hass, f"{prefix}gpu_temperature")
    assert gpu is not None and gpu.state == "57.0"
    assert gpu.attributes["min"] == 52.0
    assert gpu.attributes["max"] == 62.0
    assert gpu.attributes["max_temp_c"] == 92.0
    assert gpu.attributes["crit_temp_c"] == 105.0
    assert gpu.attributes["per_member"] == {
        "Spark A": {"hostname": None, "value": 52.0},
        "Spark B": {"hostname": None, "value": 62.0},
    }

    cpu = state_of(hass, f"{prefix}cpu_temperature")
    assert cpu is not None and cpu.state == "60.0"
    assert cpu.attributes["per_member"] == {
        "Spark A": {"hostname": None, "value": 55.0, "source": "cpu"},
        "Spark B": {"hostname": None, "value": 65.0, "source": "cpu"},
    }

    hottest = state_of(hass, f"{prefix}max_temperature")
    assert hottest is not None and hottest.state == "65.0"
    assert hottest.attributes["min"] == 55.0
    assert hottest.attributes["max"] == 65.0

    fan_rpm = state_of(hass, f"{prefix}fan_rpm")
    assert fan_rpm is not None and fan_rpm.state == "2000.0"
    assert fan_rpm.attributes["min"] == 1800.0
    assert fan_rpm.attributes["max"] == 2200.0

    fan_percent = state_of(hass, f"{prefix}fan_percent")
    assert fan_percent is not None and fan_percent.state == "57.7"
    assert fan_percent.attributes["min"] == 52.7
    assert fan_percent.attributes["max"] == 62.7


async def test_gpu_clock_select_is_per_member_not_cluster(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A cluster of ceiling-capable Sparks: one select per member device.

    The control platforms carry no cluster wiring — every member entry sets
    up its own control set on its own device (via_device only re-parents the
    UI), and the cluster device only ever hosts aggregates. The per-entry
    capability gate therefore covers clusters with zero cluster-specific
    code: no duplicate, no entity on the cluster device.
    """
    caps: dict[str, Any] = {
        "providers": ["spark"],
        "family": "dgx-spark",
        "controls": ["gpu_clock"],
        "gpu_clock": {
            "presets_mhz": [1400, 1800, 2100, 2200],
            "default_mhz": 2200,
            "mechanism": "smi",
        },
    }

    def ceiling_status(device_id: str) -> dict[str, Any]:
        payload = spark_status(device_id)
        payload["meta"]["capabilities"] = caps
        return payload

    entry_a = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B],
        title="Spark A",
        status=ceiling_status(DEVICE_ID_A),
    )
    entry_b = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_B,
        device_id=DEVICE_ID_B,
        peers=[HOST_A],
        title="Spark B",
        status=ceiling_status(DEVICE_ID_B),
    )
    async_confirm_cluster(hass, entry_a, entry_b)
    await hass.async_block_till_done()

    registry = all_registry(hass)
    # Exactly the two member selects — a cluster-device entity would carry
    # a ``cluster-<uuid>-`` prefix and show up here as a third id.
    assert sorted(uid for uid in registry if uid.endswith("-gpu_clock")) == [
        f"{DEVICE_ID_A}-gpu_clock",
        f"{DEVICE_ID_B}-gpu_clock",
    ]

    for device_id in (DEVICE_ID_A, DEVICE_ID_B):
        reg = registry[f"{device_id}-gpu_clock"]
        assert reg.domain == "select"
        member = device_by_identifier(hass, (DOMAIN, device_id))
        assert member is not None and reg.device_id == member.id
        state = state_of(hass, f"{device_id}-gpu_clock")
        assert state is not None
        assert state.attributes["options"] == [
            "1400 MHz",
            "1800 MHz",
            "2100 MHz",
            "2200 MHz",
            "default",
        ]


def test_members_data_rate_render() -> None:
    """Per-member GiB/s: min over LIVE members, attrs for ALL; conversion
    Mbit/s -> x1e6/8 -> /2**30 (400 Gb/s => 46.57 GiB/s)."""
    from types import SimpleNamespace

    from custom_components.jolt.cluster import (
        ClusterMembersDataRateSensor,
        QsfpLink,
    )

    def _links(speed: int) -> tuple[QsfpLink, ...]:
        return (
            QsfpLink(
                interface="enp1s0f0np0",
                operstate="up",
                speed_mbps=speed,
                ib_device="rocep1s0f0",
                board_id=None,
                fw_ver="28.45",
            ),
        )

    snapshot = ClusterSnapshot(
        members=(
            _stat("a", qsfp_links=_links(400000)),
            _stat("b", qsfp_links=_links(200000)),
            _stat("c", online=False, qsfp_links=()),
        )
    )
    group = SimpleNamespace(uuid="u1", coordinator=SimpleNamespace(data=snapshot))
    entity = ClusterMembersDataRateSensor(group)  # type: ignore[arg-type]
    # the slowest LIVE link rates the fabric; offline never masks it
    assert entity.native_value == round(200000 * 1e6 / 8 / 2**30, 2)
    attrs = entity.extra_state_attributes
    assert attrs is not None
    assert attrs["a"]["gib_s"] == round(400000 * 1e6 / 8 / 2**30, 2)
    assert attrs["b"]["gib_s"] == round(200000 * 1e6 / 8 / 2**30, 2)
    assert attrs["c"]["gib_s"] is None  # offline: honest None, never fabricated
    assert attrs["a"]["hostname"] is None  # pre-0.1.2 agent shape


def test_interconnect_entity_render() -> None:
    """The Ⓓ interconnect summarizes QSFP evidence per member (pure render)."""
    from types import SimpleNamespace

    from custom_components.jolt.cluster import ClusterInterconnectSensor

    snapshot = ClusterSnapshot(
        members=(
            _stat("a", qsfp_interfaces=("enp1s0",)),
            _stat("b", qsfp_interfaces=()),
        )
    )
    group = SimpleNamespace(uuid="u1", coordinator=SimpleNamespace(data=snapshot))
    entity = ClusterInterconnectSensor(group)  # type: ignore[arg-type]
    assert entity.native_value == "0/2 links up"  # fixture carries names, not links
    attributes = entity.extra_state_attributes
    assert attributes is not None
    assert attributes["a"] == {
        "hostname": None,
        "state": "unknown",  # fixture carries interface names, not links
        "speed_mbps": None,
        "interfaces": ["enp1s0"],
        "links": [],
    }
    assert attributes["b"]["state"] == "unknown"


def test_interconnect_only_counts_live_up_links() -> None:
    """Only operstate == up links on live members count; offline cache rejected."""
    from types import SimpleNamespace

    from custom_components.jolt.cluster import ClusterInterconnectSensor, QsfpLink

    def link(interface: str, operstate: str, speed_mbps: int) -> QsfpLink:
        return QsfpLink(
            interface=interface,
            operstate=operstate,
            speed_mbps=speed_mbps,
            ib_device=None,
            board_id=None,
            fw_ver=None,
        )

    snapshot = ClusterSnapshot(
        members=(
            _stat(
                "a",
                qsfp_interfaces=("enp1s0f0", "enp1s0f1"),
                qsfp_links=(
                    link("enp1s0f0", "up", 200000),
                    link("enp1s0f1", "down", 100000),
                ),
            ),
            _stat("b", qsfp_links=(link("enp1s1", "down", 200000),)),
            _stat(
                "c",
                online=False,
                qsfp_interfaces=("enp1s2",),
                qsfp_links=(link("enp1s2", "up", 400000),),
            ),
        )
    )
    group = SimpleNamespace(uuid="u1", coordinator=SimpleNamespace(data=snapshot))
    entity = ClusterInterconnectSensor(group)  # type: ignore[arg-type]
    assert entity.native_value == "1/2 links up"

    attributes = entity.extra_state_attributes
    assert attributes is not None
    assert attributes["a"]["state"] == "up"
    assert attributes["a"]["speed_mbps"] == 200000
    assert [item["operstate"] for item in attributes["a"]["links"]] == ["up", "down"]
    assert attributes["b"]["state"] == "down"
    assert attributes["b"]["speed_mbps"] is None
    # Offline member's cached identity lists are rejected.
    assert attributes["c"]["state"] == "unknown"
    assert attributes["c"]["links"] == []
    assert attributes["c"]["interfaces"] == []
    assert attributes["c"]["speed_mbps"] is None


def test_cluster_entities_are_coordinator_driven() -> None:
    """Cluster entities never perform HA's redundant 30 s polling."""
    from types import SimpleNamespace

    from custom_components.jolt.cluster import (
        ClusterButton,
        ClusterCpuUtilizationSensor,
        ClusterDegradedBinarySensor,
        ClusterInterconnectSensor,
    )

    snapshot = ClusterSnapshot(
        members=(
            _stat("a", cpu_percent=10.0),
            _stat("b", cpu_percent=30.0),
        )
    )
    group = SimpleNamespace(uuid="u1", coordinator=SimpleNamespace(data=snapshot))
    entities = (
        ClusterCpuUtilizationSensor(group),  # type: ignore[arg-type]
        ClusterInterconnectSensor(group),  # type: ignore[arg-type]
        ClusterDegradedBinarySensor(group),  # type: ignore[arg-type]
        ClusterButton(group, "restart", "restart", name="restart"),  # type: ignore[arg-type]
    )
    assert all(entity.should_poll is False for entity in entities)


async def test_registry_prune_removes_orphans_keeps_desired(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The restored-orphan prune: registry rows of this group's prefix that
    the sync no longer desires die on the next tick; other groups' rows,
    desired surfaces and buttons survive (CR4 IMPROVEMENT 1).

    Restored rows never materialize as entities, so seeding is via the
    registry directly; the trigger is a member reload (re-register fires
    every sync with live snapshot data).
    """
    entry_a, entry_b, group_uuid = await confirmed_pair(hass, aioclient_mock)
    ent_reg = er.async_get(hass)
    prefix = f"cluster-{group_uuid}-"

    def seed(unique_id: str, **kwargs: Any) -> None:
        ent_reg.async_get_or_create(
            domain="sensor",
            platform=DOMAIN,
            unique_id=unique_id,
            config_entry=entry_a,
            **kwargs,
        )

    seed(f"{prefix}ghost_stale")  # prune hit
    seed(
        f"{prefix}ghost_disabled",
        disabled_by=er.RegistryEntryDisabler.USER,
    )  # pruned too; a re-add restores the flag from deleted-registry
    seed("cluster-deadbeef-ghost")  # other group's uuid: untouched

    await hass.config_entries.async_reload(entry_a.entry_id)
    await hass.config_entries.async_reload(entry_b.entry_id)
    await hass.async_block_till_done()

    regs = all_registry(hass)
    assert f"{prefix}ghost_stale" not in regs
    assert f"{prefix}ghost_disabled" not in regs
    assert "cluster-deadbeef-ghost" in regs  # uuid-scoped
    # desired surfaces + the button domain untouched by the sensor prune
    assert f"{prefix}cpu_utilization" in regs
    assert f"{prefix}members_online" in regs
    button = next(
        (r for r in ent_reg.entities.values() if r.unique_id == f"{prefix}restart"),
        None,
    )
    assert button is not None and button.entity_id is not None


async def test_unique_ids_stable_across_renames(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Renaming devices never moves a unique id (acceptance: stable ids)."""
    _, _, group_uuid = await confirmed_pair(hass, aioclient_mock)
    dev_reg = dr.async_get(hass)
    cluster_device = device_by_identifier(hass, (DOMAIN, f"jolt_cluster_{group_uuid}"))
    assert cluster_device is not None
    dev_reg.async_update_device(cluster_device.id, name="Renamed Cluster")
    member = device_by_identifier(hass, (DOMAIN, DEVICE_ID_A))
    assert member is not None
    dev_reg.async_update_device(member.id, name="Renamed Spark")
    await hass.async_block_till_done()

    registry = all_registry(hass)
    assert f"cluster-{group_uuid}-cpu_utilization" in registry
    assert f"{DEVICE_ID_A}-agent_connected" in registry
    cpu = state_of(hass, f"cluster-{group_uuid}-cpu_utilization")
    assert cpu is not None and cpu.state == "20.0"


# ------------------------------------- member-loss ⇒ degraded ⇒ recover ⇒ … --


async def test_member_loss_degrades_hides_and_recovers(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Full state machine: member loss ⇒ degraded on + aggregates hidden,
    recovery ⇒ aggregates back, degraded off (auto).

    Member B goes dark by ageing its last success past the 3×interval
    window (a global freezer tick would age out member A too) and failing
    its next refresh; the availability flip drives the group recompute.
    """
    entry_a, entry_b, group_uuid = await confirmed_pair(hass, aioclient_mock)
    degraded_id = f"cluster-{group_uuid}-degraded"
    cpu_id = f"cluster-{group_uuid}-cpu_utilization"

    # Member B goes dark: stale beyond the window, then the refresh fails.
    aioclient_mock.clear_requests()
    base_b = f"http://{HOST_B}:{PORT}"
    mock_host(
        aioclient_mock,
        HOST_A,
        DEVICE_ID_A,
        spark_identity(DEVICE_ID_A, [HOST_B]),
        spark_status(DEVICE_ID_A),
    )
    aioclient_mock.get(f"{base_b}{STATUS_ENDPOINT}", status=503)
    aioclient_mock.get(
        f"{base_b}{IDENTITY_ENDPOINT}", json=spark_identity(DEVICE_ID_B, [HOST_A])
    )
    aioclient_mock.get(
        f"{base_b}{EVENTS_ENDPOINT}", params={"interval": "2.0"}, data=b""
    )
    aioclient_mock.get(f"{base_b}{SERVICES_ENDPOINT}", json={"servers": [], "meta": {}})

    coordinator_b = get_runtime_data(entry_b).coordinator
    coordinator_b.last_update_success_time = utcnow() - timedelta(seconds=181)
    await coordinator_b.async_refresh()  # 503 — no success lands
    await hass.async_block_till_done()

    degraded = state_of(hass, degraded_id)
    assert degraded is not None and degraded.state == "on"
    online = state_of(hass, f"cluster-{group_uuid}-members_online")
    assert online is not None and online.state == "1/2"
    assert online.attributes["offline"] == ["Spark B"]
    # <2 live ⇒ the numeric aggregates hide (registry removal, house pattern).
    assert cpu_id not in all_registry(hass)

    # Recovery is automatic on the next good snapshot — the same payloads
    # the confirmed pair was set up with (aggregate math asserts below).
    aioclient_mock.clear_requests()
    mock_host(
        aioclient_mock,
        HOST_A,
        DEVICE_ID_A,
        spark_identity(DEVICE_ID_A, [HOST_B]),
        spark_status(
            DEVICE_ID_A, cpu=10.0, gpu=20.0, mem_used_mib=1024.0, power_w=50.0
        ),
    )
    mock_host(
        aioclient_mock,
        HOST_B,
        DEVICE_ID_B,
        spark_identity(DEVICE_ID_B, [HOST_A]),
        spark_status(
            DEVICE_ID_B, cpu=30.0, gpu=40.0, mem_used_mib=2048.0, power_w=70.0
        ),
    )
    await coordinator_b.async_refresh()
    await hass.async_block_till_done()

    degraded = state_of(hass, degraded_id)
    assert degraded is not None and degraded.state == "off"
    online = state_of(hass, f"cluster-{group_uuid}-members_online")
    assert online is not None and online.state == "2/2"
    cpu = state_of(hass, cpu_id)
    assert cpu is not None and cpu.state == "20.0"  # recomputed from both


# ------------------------------------------------------------- disband path --


async def test_disband_removes_cluster(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Disband = options removed; device tree goes, entries stay."""
    entry_a, entry_b, group_uuid = await confirmed_pair(hass, aioclient_mock)
    assert entry_a.state is ConfigEntryState.LOADED
    assert entry_b.state is ConfigEntryState.LOADED

    async_disband_cluster(hass, entry_a)
    await hass.async_block_till_done()

    # The option is gone from every member; both entries stay loaded.
    assert CONF_CLUSTER_GROUP not in entry_a.options
    assert CONF_CLUSTER_GROUP not in entry_b.options
    assert entry_a.state is ConfigEntryState.LOADED
    assert entry_b.state is ConfigEntryState.LOADED

    # The cluster device is removed and members stand alone again.
    assert device_by_identifier(hass, (DOMAIN, f"jolt_cluster_{group_uuid}")) is None
    for device_id in (DEVICE_ID_A, DEVICE_ID_B):
        member = device_by_identifier(hass, (DOMAIN, device_id))
        assert member is not None
        assert member.via_device_id is None

    # The aggregate entities are gone (registry cleaned).
    registry = all_registry(hass)
    assert not any(uid.startswith(f"cluster-{group_uuid}-") for uid in registry)


async def test_disband_without_group_is_noop(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Disbanding an ungrouped entry changes nothing."""
    entry = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B],
        title="Spark A",
    )
    async_disband_cluster(hass, entry)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert CONF_CLUSTER_GROUP not in entry.options


async def test_disband_dissolves_when_one_member_unloads(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A member entry unloading below 2 members dissolves the group gracefully."""
    entry_a, entry_b, group_uuid = await confirmed_pair(hass, aioclient_mock)

    assert await hass.config_entries.async_unload(entry_b.entry_id)
    await hass.async_block_till_done()

    assert device_by_identifier(hass, (DOMAIN, f"jolt_cluster_{group_uuid}")) is None
    member_a = device_by_identifier(hass, (DOMAIN, DEVICE_ID_A))
    assert member_a is not None and member_a.via_device_id is None
    registry = all_registry(hass)
    assert not any(uid.startswith(f"cluster-{group_uuid}-") for uid in registry)
    # Entry A keeps its option and its own entities — disband is the option's job.
    assert entry_a.options[CONF_CLUSTER_GROUP] == group_uuid
    assert entry_a.state is ConfigEntryState.LOADED


async def test_same_uuid_membership_edit_preserves_device_and_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Adding/removing a member under the same UUID keeps device + entities."""
    entry_a = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B, HOST_C],
        title="Spark A",
        status=spark_status(DEVICE_ID_A, cpu=10.0, gpu=20.0, power_w=50.0),
        entry_id="aa-entry",
    )
    entry_b = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_B,
        device_id=DEVICE_ID_B,
        peers=[HOST_A, HOST_C],
        title="Spark B",
        status=spark_status(DEVICE_ID_B, cpu=30.0, gpu=40.0, power_w=70.0),
        entry_id="bb-entry",
    )
    entry_c = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_C,
        device_id=DEVICE_ID_C,
        peers=[HOST_A, HOST_B],
        title="Spark C",
        status=spark_status(DEVICE_ID_C, cpu=50.0, gpu=60.0, power_w=90.0),
        entry_id="cc-entry",
    )
    group_uuid = async_confirm_cluster(hass, entry_a, entry_b)
    await hass.async_block_till_done()

    cluster_device = device_by_identifier(hass, (DOMAIN, f"jolt_cluster_{group_uuid}"))
    assert cluster_device is not None
    cluster_device_id = cluster_device.id
    cpu_unique_id = f"cluster-{group_uuid}-cpu_utilization"
    cpu_state = state_of(hass, cpu_unique_id)
    assert cpu_state is not None and cpu_state.state == "20.0"
    ent_reg = er.async_get(hass)
    cpu_reg = all_registry(hass)[cpu_unique_id]
    assert cpu_reg.entity_id is not None
    ent_reg.async_update_entity(cpu_reg.entity_id, name="Custom Cluster CPU")
    entity_id = cpu_reg.entity_id

    # Join Spark C under the SAME uuid (membership edit, same-uuid reconcile).
    hass.config_entries.async_update_entry(
        entry_c,
        options={**entry_c.options, CONF_CLUSTER_GROUP: group_uuid},
    )
    await hass.async_block_till_done()

    cluster_device = device_by_identifier(hass, (DOMAIN, f"jolt_cluster_{group_uuid}"))
    assert cluster_device is not None
    assert cluster_device.id == cluster_device_id
    assert cluster_device.name == "DGX Spark Cluster (3 members)"
    for device_id in (DEVICE_ID_A, DEVICE_ID_B, DEVICE_ID_C):
        member = device_by_identifier(hass, (DOMAIN, device_id))
        assert member is not None
        assert member.via_device_id == cluster_device_id
    cpu_state = state_of(hass, cpu_unique_id)
    assert cpu_state is not None and cpu_state.state == "30.0"
    assert cpu_state.attributes["per_member"]["Spark C"] == 50.0
    assert ent_reg.async_get(entity_id).name == "Custom Cluster CPU"

    # Drop Spark C again under the same uuid.
    hass.config_entries.async_update_entry(
        entry_c,
        options={
            key: value
            for key, value in entry_c.options.items()
            if key != CONF_CLUSTER_GROUP
        },
    )
    await hass.async_block_till_done()

    cluster_device = device_by_identifier(hass, (DOMAIN, f"jolt_cluster_{group_uuid}"))
    assert cluster_device is not None
    assert cluster_device.id == cluster_device_id
    assert cluster_device.name == "DGX Spark Cluster (2 members)"
    for device_id in (DEVICE_ID_A, DEVICE_ID_B):
        member = device_by_identifier(hass, (DOMAIN, device_id))
        assert member is not None
        assert member.via_device_id == cluster_device_id
    member_c = device_by_identifier(hass, (DOMAIN, DEVICE_ID_C))
    assert member_c is not None
    assert member_c.via_device_id is None  # no dangling via_device_id
    cpu_state = state_of(hass, cpu_unique_id)
    assert cpu_state is not None and cpu_state.state == "20.0"
    assert "Spark C" not in cpu_state.attributes["per_member"]
    assert ent_reg.async_get(entity_id).name == "Custom Cluster CPU"


async def test_same_uuid_owner_removal_rehomes_cluster(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Removing the owner member keeps device alive and re-homes entities."""
    entry_a = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B, HOST_C],
        title="Spark A",
        status=spark_status(DEVICE_ID_A, cpu=10.0, gpu=20.0, power_w=50.0),
        entry_id="aa-entry",
    )
    entry_b = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_B,
        device_id=DEVICE_ID_B,
        peers=[HOST_A, HOST_C],
        title="Spark B",
        status=spark_status(DEVICE_ID_B, cpu=30.0, gpu=40.0, power_w=70.0),
        entry_id="bb-entry",
    )
    entry_c = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_C,
        device_id=DEVICE_ID_C,
        peers=[HOST_A, HOST_B],
        title="Spark C",
        status=spark_status(DEVICE_ID_C, cpu=50.0, gpu=60.0, power_w=90.0),
        entry_id="cc-entry",
    )
    group_uuid = async_confirm_cluster(hass, entry_a, entry_b)
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(
        entry_c,
        options={**entry_c.options, CONF_CLUSTER_GROUP: group_uuid},
    )
    await hass.async_block_till_done()
    cluster_device = device_by_identifier(hass, (DOMAIN, f"jolt_cluster_{group_uuid}"))
    assert cluster_device is not None
    cluster_device_id = cluster_device.id
    cpu_unique_id = f"cluster-{group_uuid}-cpu_utilization"
    ent_reg = er.async_get(hass)
    cpu_reg = all_registry(hass)[cpu_unique_id]
    assert cpu_reg.entity_id is not None
    ent_reg.async_update_entity(cpu_reg.entity_id, name="Custom Cluster CPU")
    entity_id = cpu_reg.entity_id

    hass.config_entries.async_update_entry(
        entry_a,
        options={
            key: value
            for key, value in entry_a.options.items()
            if key != CONF_CLUSTER_GROUP
        },
    )
    await hass.async_block_till_done()

    cluster_device = device_by_identifier(hass, (DOMAIN, f"jolt_cluster_{group_uuid}"))
    assert cluster_device is not None
    assert cluster_device.id == cluster_device_id
    assert cluster_device.name == "DGX Spark Cluster (2 members)"
    for device_id in (DEVICE_ID_B, DEVICE_ID_C):
        member = device_by_identifier(hass, (DOMAIN, device_id))
        assert member is not None
        assert member.via_device_id == cluster_device_id
    member_a = device_by_identifier(hass, (DOMAIN, DEVICE_ID_A))
    assert member_a is not None and member_a.via_device_id is None
    cpu_state = state_of(hass, cpu_unique_id)
    assert cpu_state is not None and cpu_state.state == "40.0"
    assert ent_reg.async_get(entity_id).name == "Custom Cluster CPU"


def test_cluster_number_guards_overflow_and_nonfinite() -> None:
    """Huge ints/non-finite snapshot values become None (never inf/nan)."""
    from custom_components.jolt.cluster import _number

    huge = 10**400
    assert _number(huge) is None
    assert _number(-huge) is None
    assert _number(float("inf")) is None
    assert _number(float("nan")) is None
    assert _number(True) is None
    assert _number(2.5) == 2.5


def test_cluster_snapshot_equality_and_unrecorded_attrs() -> None:
    """Identical member ticks do not fan out; dynamic attrs are unrecorded."""
    from custom_components.jolt.cluster import (
        ClusterCpuUtilizationSensor,
        ClusterGroupCoordinator,
    )

    coordinator = ClusterGroupCoordinator()
    calls: list[bool] = []
    coordinator.async_add_listener(lambda: calls.append(True))
    first = ClusterSnapshot(members=(_stat("a", cpu_percent=10.0),))
    coordinator.set_snapshot(first)
    assert calls == [True]
    coordinator.set_snapshot(ClusterSnapshot(members=(_stat("a", cpu_percent=10.0),)))
    assert calls == [True]  # equal snapshot -> no fan-out
    coordinator.set_snapshot(ClusterSnapshot(members=(_stat("a", cpu_percent=30.0),)))
    assert calls == [True, True]
    assert ClusterCpuUtilizationSensor._unrecorded_attributes == frozenset(
        {"per_member", "min", "max"}
    )


# ------------------------------------------ cluster control option gating --


async def test_cluster_buttons_respect_controls_enable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Master controls switch off removes the cluster power buttons."""
    entry_a = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B],
        title="Spark A",
        entry_options={**OPTIONS, CONF_CONTROLS_ENABLE: False},
    )
    entry_b = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_B,
        device_id=DEVICE_ID_B,
        peers=[HOST_A],
        title="Spark B",
        entry_options={**OPTIONS, CONF_CONTROLS_ENABLE: False},
    )
    group_uuid = async_confirm_cluster(hass, entry_a, entry_b)
    await hass.async_block_till_done()

    regs = all_registry(hass)
    assert f"cluster-{group_uuid}-members_online" in regs
    for suffix in ("restart", "shutdown", "suspend"):
        assert f"cluster-{group_uuid}-{suffix}" not in regs


async def test_cluster_buttons_respect_controls_disabled_and_skip_members(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Disabled controls hide a button only when no member exposes it."""
    entry_a = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_A,
        device_id=DEVICE_ID_A,
        peers=[HOST_B],
        title="Spark A",
        entry_options={**OPTIONS, CONF_CONTROLS_DISABLED: ["power", "suspend"]},
    )
    entry_b = await setup_host(
        hass,
        aioclient_mock,
        host=HOST_B,
        device_id=DEVICE_ID_B,
        peers=[HOST_A],
        title="Spark B",
    )
    group_uuid = async_confirm_cluster(hass, entry_a, entry_b)
    await hass.async_block_till_done()
    regs = all_registry(hass)
    assert f"cluster-{group_uuid}-restart" in regs
    assert f"cluster-{group_uuid}-shutdown" in regs
    assert f"cluster-{group_uuid}-suspend" in regs

    # Pressing fans out to entry_b only; entry_a (power disabled) is skipped.
    aioclient_mock.post(
        f"http://{HOST_B}:{PORT}{API_V1_PREFIX}/control/power",
        status=202,
        json={"accepted": True, "control": "power", "request_id": None},
    )
    restart = regs[f"cluster-{group_uuid}-restart"]
    assert restart.entity_id is not None
    await hass.services.async_call(
        "button", "press", {"entity_id": restart.entity_id}, blocking=True
    )
    power_posts = [
        str(url)
        for method, url, _body, _headers in aioclient_mock.mock_calls
        if method.upper() == "POST" and str(url).endswith("/control/power")
    ]
    assert power_posts == [f"http://{HOST_B}:{PORT}{API_V1_PREFIX}/control/power"]
    state = hass.states.get(restart.entity_id)
    assert state is not None
    assert state.attributes["members"] == {
        "Spark A": {"status": "skipped"},
        "Spark B": {"status": "confirmed"},
    }
