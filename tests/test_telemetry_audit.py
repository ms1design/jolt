"""Regression tests for the telemetry-cut audit tickets (T49-T58)."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from typing import Any

import pytest

from custom_components.jolt import (
    _feed_snapshot,
    _fetch_services,
    _is_detail_sensor_unique_id,
    get_runtime_data,
)
from custom_components.jolt.binary_sensor import LLMServerBinarySensor
from custom_components.jolt.economics import TokenEconomics
from custom_components.jolt.sensor import (
    CpuUtilizationSensor,
    DiskUsageSensor,
    FanSpeedSensor,
    MemoryUsedSensor,
    TokenSavingsTotalSensor,
    TokenSpendTotalSensor,
)
from custom_components.jolt.sensors_economy import (
    TokenCostCloudSensor,
    TokenCostLocalSensor,
)
from custom_components.jolt.sensors_extract import FanRecord
from custom_components.jolt.sensors_services import (
    LLMServerModelsSensor,
    LLMServerTokensPerSecondSensor,
)
from custom_components.jolt.services_coordinator import parse_services_payload
from custom_components.jolt.transport import parse_status_payload
from tests.helpers import DEVICE_ID, valid_status_payload
from tests.test_economics_entities import _stamp_at, vllm_record
from tests.test_entities import _setup_entry, _state, full_jtop_status_payload
from tests.test_services_ha import (
    _setup_services_entry,
    ollama_record,
    services_payload,
)


class _FakeCoordinator:
    def __init__(self, snapshot: Any = None, available: bool = True) -> None:
        self.data = snapshot
        self.available = available


def _cpu_sensor(payload: dict[str, Any]) -> CpuUtilizationSensor:
    snapshot = parse_status_payload(payload)
    sensor = CpuUtilizationSensor(
        _FakeCoordinator(snapshot),  # type: ignore[arg-type]
        device_id=DEVICE_ID,
        identity={},
        suffix="cpu_utilization",
    )
    sensor.async_write_ha_state = lambda: None  # type: ignore[method-assign]
    return sensor


def test_state_stabilization_quantizes_holds_and_releases() -> None:
    payload = valid_status_payload()  # cpu user 12.5
    sensor = _cpu_sensor(payload)
    assert sensor.native_value == 12.5

    base = sensor.coordinator.data
    sections = dict(base.sections)
    sections["cpu"] = {"total": {"user": 12.9}}  # 0.4 < 0.5 deadband
    sensor.coordinator.data = replace(base, sections=sections)
    assert sensor.native_value == 12.5  # held

    sections["cpu"] = {"total": {"user": 13.1}}  # 0.6 >= 0.5 -> release
    sensor.coordinator.data = replace(base, sections=sections)
    assert sensor.native_value == 13.1

    # Unavailable cycle resets the anchor: next reading is not deadbanded.
    sections["cpu"] = {"total": {}}
    sensor.coordinator.data = replace(base, sections=sections)
    assert sensor.native_value is None
    sections["cpu"] = {"total": {"user": 12.6}}
    sensor.coordinator.data = replace(base, sections=sections)
    assert sensor.native_value == 12.6


def test_history_ring_records_stabilized_values() -> None:
    sensor = _cpu_sensor(valid_status_payload())
    sensor._handle_coordinator_update()
    assert dict(sensor.extra_state_attributes or {})["history"] == [12.5]

    base = sensor.coordinator.data
    sections = dict(base.sections)
    sections["cpu"] = {"total": {"user": 12.9}}  # held -> no new ring point
    sensor.coordinator.data = replace(base, sections=sections)
    sensor._handle_coordinator_update()
    assert dict(sensor.extra_state_attributes or {})["history"] == [12.5]

    sections["cpu"] = {"total": {"user": 13.1}}
    sensor.coordinator.data = replace(base, sections=sections)
    sensor._handle_coordinator_update()
    assert dict(sensor.extra_state_attributes or {})["history"] == [12.5, 13.1]


def test_token_cost_local_attrs_drop_volatile_w_and_tok_s_and_hold_idle() -> None:
    economics = TokenEconomics()
    sensor = TokenCostLocalSensor(
        _FakeCoordinator(),  # type: ignore[arg-type]
        device_id=DEVICE_ID,
        identity={},
        suffix="token_cost_local",
        economics=economics,
    )
    first = dict(sensor.extra_state_attributes)
    assert "w" not in first
    assert "tok_s" not in first
    # Idle ticks change power/tok rate but not the published audit attrs.
    economics.note_telemetry({"power": {"total_w": 10.0}}, 100.0)
    economics.note_telemetry({"power": {"total_w": 12.0}}, 102.0)
    assert dict(sensor.extra_state_attributes) == first
    assert sensor.native_value is None  # still unknown until a pairing closes


def test_cumulative_money_states_are_quantized_raw_kept() -> None:
    economics = TokenEconomics()
    spend = TokenSpendTotalSensor(
        _FakeCoordinator(),  # type: ignore[arg-type]
        device_id=DEVICE_ID,
        identity={},
        suffix="token_spend_total",
        economics=economics,
    )
    savings = TokenSavingsTotalSensor(
        _FakeCoordinator(),  # type: ignore[arg-type]
        device_id=DEVICE_ID,
        identity={},
        suffix="token_savings_total",
        economics=economics,
    )
    economics.configure(
        price_per_kwh=0.2,
        price_source="static",
        cost_tracking=True,
        currency="USD",
    )
    economics.restore(
        energy_kwh=None,
        spend_total=0.00014,
        savings_total=0.12346,
        model_saved=None,
        model_local=None,
        model_cloud=None,
    )
    assert spend.native_value == 0.0001
    assert savings.native_value == 0.1235
    assert economics.persisted_state()["spend_total"] == 0.00014
    assert economics.persisted_state()["savings_total"] == 0.12346

    # Sub-quantum accrual: raw changes, published state holds.
    economics.restore(
        energy_kwh=None,
        spend_total=0.00012,
        savings_total=0.12346,
        model_saved=None,
        model_local=None,
        model_cloud=None,
    )
    assert economics.persisted_state()["spend_total"] == 0.00012
    assert spend.native_value == 0.0001


def test_recorded_attributes_hold_with_deadbanded_state() -> None:
    """Percent/PWM attrs no longer tick while their deadbanded state is held."""
    payload = full_jtop_status_payload()
    base = parse_status_payload(payload)

    def _sensor(snapshot: Any) -> Any:
        coord = _FakeCoordinator(snapshot)
        memory = MemoryUsedSensor(
            coord, device_id=DEVICE_ID, identity={}, suffix="memory_used"
        )
        return coord, memory

    coord, memory = _sensor(base)
    used = memory.native_value
    attrs = dict(memory.extra_state_attributes)
    assert attrs["percent"] is not None
    nudged = deepcopy(base)
    nudged.sections["memory"]["RAM"]["used"] += 10000  # ~0.01 GiB < 0.05
    coord.data = nudged
    assert memory.native_value == used  # held
    assert dict(memory.extra_state_attributes) == attrs  # attr held too

    coord = _FakeCoordinator(base)
    disk = DiskUsageSensor(
        coord, device_id=DEVICE_ID, identity={}, suffix="disk_usage", label=None
    )
    disk_used = disk.native_value
    disk_attrs = dict(disk.extra_state_attributes)
    nudged_disk = deepcopy(base)
    nudged_disk.sections["disk"]["used"] += 0.2  # < 0.5 GiB deadband
    coord.data = nudged_disk
    assert disk.native_value == disk_used
    assert dict(disk.extra_state_attributes) == disk_attrs

    record = FanRecord("fan_speed", "fan speed", 2100.0, 35.0)
    coord = _FakeCoordinator(base)
    fan = FanSpeedSensor(
        coord, device_id=DEVICE_ID, identity={}, suffix="fan_speed", record=record
    )
    assert fan.native_value == 2100.0
    assert dict(fan.extra_state_attributes) == {"pwm_percent": 35.0}
    jitter = FanRecord("fan_speed", "fan speed", 2110.0, 35.5)
    updated = deepcopy(base)
    updated.sections["fan"]["pwmfan"]["speed"] = [jitter.pwm_percent]
    updated.sections["fan"]["pwmfan"]["rpm"] = [jitter.rpm]
    coord.data = updated
    assert fan.native_value == 2100.0  # RPM held within 20
    assert dict(fan.extra_state_attributes) == {"pwm_percent": 35.0}
    switched = FanRecord("fan_speed", "fan speed", 2150.0, 45.2)
    updated = deepcopy(base)
    updated.sections["fan"]["pwmfan"]["speed"] = [switched.pwm_percent]
    updated.sections["fan"]["pwmfan"]["rpm"] = [switched.rpm]
    coord.data = updated
    assert fan.native_value == 2150.0
    assert dict(fan.extra_state_attributes) == {"pwm_percent": 45.2}


async def test_cpu_frequency_is_single_entity_and_governor_has_no_blob(
    hass: Any, aioclient_mock: Any
) -> None:
    entry = await _setup_entry(
        hass, aioclient_mock, status_payload=full_jtop_status_payload()
    )
    freq = _state(hass, entry, "cpu_frequency")
    assert freq is not None and freq.state == "1200.0"
    assert freq.attributes["unit_of_measurement"] == "MHz"
    assert freq.attributes["device_class"] == "frequency"
    governor = _state(hass, entry, "cpu_governor")
    assert governor is not None
    assert "frequencies" not in governor.attributes


async def test_services_snapshot_equality_and_metrics_listener_split(
    hass: Any, aioclient_mock: Any
) -> None:
    same_a = parse_services_payload(services_payload(ollama_record()))
    payload = services_payload(ollama_record())
    payload["meta"]["last_scan"] = "2026-12-29T00:00:00+00:00"
    same_b = parse_services_payload(payload)
    assert same_a == same_b
    placeholder = parse_services_payload({"servers": [], "meta": {"last_scan": None}})
    completed = parse_services_payload(
        {"servers": [], "meta": {"last_scan": "2026-12-29T00:00:00+00:00"}}
    )
    assert placeholder != completed
    assert same_a != parse_services_payload(services_payload(ollama_record(port=11435)))

    holder = {"payload": services_payload(ollama_record())}
    entry = await _setup_services_entry(hass, aioclient_mock, holder)
    services = get_runtime_data(entry).services
    assert services is not None
    normal: list[bool] = []
    metrics: list[bool] = []
    services.async_add_listener(lambda: normal.append(True))
    services.async_add_metrics_listener(lambda: metrics.append(True))
    normal_n = len(normal)

    # Equal snapshot (only last_scan changes) -> no normal listener fan-out.
    changed_meta = services_payload(ollama_record())
    changed_meta["meta"]["last_scan"] = "2026-12-29T01:00:00+00:00"
    holder["payload"] = changed_meta
    await services.async_refresh()
    await hass.async_block_till_done()
    assert len(normal) == normal_n

    services.async_notify_metrics_listeners()
    assert metrics  # metrics channel runs
    assert len(normal) == normal_n  # registry sync / slow listeners untouched

    # Real server change fans out the slow listener.
    holder["payload"] = services_payload(ollama_record(), vllm_record())
    await services.async_refresh()
    await hass.async_block_till_done()
    assert len(normal) == normal_n + 1


def test_unrecorded_dynamic_attrs_and_last_seen_removed() -> None:
    assert TokenCostCloudSensor._unrecorded_attributes == frozenset({"per_model"})
    assert TokenSavingsTotalSensor._unrecorded_attributes == frozenset({"per_model"})
    assert TokenCostLocalSensor._unrecorded_attributes == frozenset(
        {
            "local_window",
            "local_lifetime",
            "local_decode_window",
            "local_decode_lifetime",
            "window_tokens",
        }
    )
    assert LLMServerTokensPerSecondSensor._unrecorded_attributes == frozenset(
        {"models"}
    )
    assert LLMServerModelsSensor._unrecorded_attributes == frozenset({"models"})

    snapshot = parse_services_payload(services_payload(ollama_record()))
    record = snapshot.servers[0]
    binary = LLMServerBinarySensor(
        _FakeCoordinator(snapshot),  # type: ignore[arg-type]
        device_id=DEVICE_ID,
        identity={},
        record=record,
    )
    attrs = binary.extra_state_attributes
    assert attrs is not None and "last_seen" not in attrs


def test_detail_sensor_matcher_is_narrow_to_known_detail_rows() -> None:
    uid = f"{DEVICE_ID}-"
    for suffix in (
        "cpu_core_0_utilization",
        "power_vdd_in",
        "power_vin_sys_5v0",
        "codec_encoder_utilization",
        "engine_vic_load",
    ):
        assert _is_detail_sensor_unique_id(uid + suffix, DEVICE_ID), suffix
    assert not _is_detail_sensor_unique_id(f"{DEVICE_ID}-power_total", DEVICE_ID)
    assert not _is_detail_sensor_unique_id(f"{DEVICE_ID}-power_custom", DEVICE_ID)
    assert not _is_detail_sensor_unique_id("other-power_vdd_in", DEVICE_ID)


def test_gpu_throttle_counter_is_unrecorded_live_attr() -> None:
    from custom_components.jolt.sensor import GpuFrequencySensor

    assert GpuFrequencySensor._unrecorded_attributes == frozenset(
        {"throttle_counters_us"}
    )


def test_compact_metrics_payload_feeds_economics_through_feed_snapshot() -> None:
    """The agent's ?metrics=1 projection drives the engine end-to-end."""
    economics = TokenEconomics()
    first = vllm_record(1000.0, 400.0, sampled_at=_stamp_at(1000))
    second = vllm_record(1100.0, 450.0, sampled_at=_stamp_at(1010))
    compact = lambda record: {  # noqa: E731
        "servers": [{"kind": "vllm", "port": 6001, "metrics": record["metrics"]}]
    }
    notifies: list[bool] = []
    _feed_snapshot(compact(first), economics, lambda: notifies.append(True))
    _feed_snapshot(compact(second), economics, lambda: notifies.append(True))
    assert notifies == [True, True]
    rate = economics.server_rates[("vllm", 6001)]
    assert rate.prompt_tps == pytest.approx(10.0)
    assert rate.completion_tps == pytest.approx(5.0)
    assert rate.total_tps == pytest.approx(15.0)


async def test_services_equal_push_is_gated_and_hook_fires_once(
    hass: Any, aioclient_mock: Any
) -> None:
    holder = {"payload": services_payload(ollama_record())}
    entry = await _setup_services_entry(hass, aioclient_mock, holder)
    services = get_runtime_data(entry).services
    assert services is not None
    normal: list[bool] = []
    hooks: list[bool] = []
    services.async_add_listener(lambda: normal.append(True))
    services.set_snapshot_callback(lambda: hooks.append(True))
    normal_n = len(normal)

    changed_meta = services_payload(ollama_record())
    changed_meta["meta"]["last_scan"] = "2026-12-29T02:00:00+00:00"
    equal = parse_services_payload(changed_meta)
    assert equal == services.data
    services.async_set_updated_data(equal)
    await hass.async_block_till_done()
    assert len(normal) == normal_n  # equal push suppressed fan-out
    assert len(hooks) == 1  # hook fired exactly once (no duplicate call)

    changed = parse_services_payload(services_payload(ollama_record(), vllm_record()))
    services.async_set_updated_data(changed)
    await hass.async_block_till_done()
    assert len(normal) == normal_n + 1  # changed push fans out once
    assert len(hooks) == 2


def test_services_snapshot_equality_ignores_volatile_sampled_at() -> None:
    stamp = _stamp_at(1000)
    first = vllm_record(1000.0, 400.0, sampled_at=stamp)
    second = vllm_record(1000.0, 400.0, sampled_at=_stamp_at(1010))
    second["metrics"]["live"] = {
        "decode_tps": 4.0,
        "prefill_tps": 1.0,
        "sampled_at": _stamp_at(1010),
    }
    first["metrics"]["live"] = {
        "decode_tps": 4.0,
        "prefill_tps": 1.0,
        "sampled_at": _stamp_at(1000),
    }
    a = parse_services_payload(services_payload(first))
    b = parse_services_payload(services_payload(second))
    assert a == b  # counters identical; only scrape stamps differ
    third = vllm_record(1100.0, 400.0, sampled_at=_stamp_at(1010))
    third["metrics"]["live"] = first["metrics"]["live"]
    assert a != parse_services_payload(services_payload(third))


async def test_fetch_services_uses_metrics_projection_query() -> None:
    seen: dict[str, Any] = {}

    class _Api:
        async def get_json(self, path: str, *, params: Any = None) -> Any:
            seen["path"] = path
            seen["params"] = params
            return {"servers": []}

    await _fetch_services(_Api())  # type: ignore[arg-type]
    assert seen == {"path": "/api/v1/services", "params": {"metrics": "1"}}


def test_parse_status_payload_tolerates_missing_sse_uptime() -> None:
    payload = valid_status_payload()
    payload["meta"].pop("uptime")
    snapshot = parse_status_payload(payload)
    assert snapshot.uptime == 0.0
