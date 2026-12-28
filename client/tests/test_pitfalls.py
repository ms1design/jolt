# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Pitfall suite — one named test bullet (normative).

Each test is a thin integration-level assertion over the real providers and
the provider registry, re-using the recorded-style fixtures embedded in
``test_provider_jtop.py`` / ``test_provider_spark.py`` (referenced, not
duplicated). Every docstring quotes the bullet under test. The HA-side
rendering of the same pitfalls (entity unavailable, hourly log throttle,
diagnostic entity) is HA-side acceptance — the agent side stops at payload +
capability contract.

Named-test ↔ bullet map ("every bullet has
a named test"):

- sections fail independently (null per section + errors map)
  → ``test_section_failure_isolated_null_payload_with_errors_map``
- all-zero CPU sample ≠ 100 % (a zero sample is plausible, not full load)
  → ``test_all_zero_cpu_sample_is_never_100_percent``
- ``engine cur = None`` → unavailable, not 0
  → ``test_engine_cur_none_is_null_never_zero``
- dynamic zone discovery; removed zones must not freeze
  → ``test_temperature_zones_discover_dynamically_not_frozen``
- Jetson Thor NVML latch (upstream bug: GPU available, NVML empty)
  → ``test_thor950_gpu_latched_empty_section_present``
- DGX Spark fallback; GPU-memory empty on UMA
  → ``test_dgx_spark_fallback_never_reads_nvml_gpu_memory``
- orchestrator additions: stale labelled series dropped, disk GiB, auth
  constant-time, capability availability → the remaining tests below.
"""

from __future__ import annotations

import inspect
import json
from typing import Any

import pytest
from test_provider_jtop import (
    RECORDED_CPU,
    RECORDED_DISK,
    RECORDED_ENGINES,
    RECORDED_GPU,
    RECORDED_MEMORY,
    RECORDED_POWER,
    RECORDED_TEMPERATURE,
    THOR_BOARD,
    THOR_LATCHED_GPU,
    FakeJtop,
    FakeJtopError,
)
from test_provider_jtop import make_provider as make_jtop_provider
from test_provider_spark import (
    PROC_STAT_SAMPLE_1,
    SPARK_COMMANDS,
    SPARK_DIRS,
    SPARK_DISK_USAGE,
    SPARK_FILES,
)
from test_provider_spark import make_provider as make_spark_provider

from jolt_agent.auth import tokens_match
from jolt_agent.providers import ProviderRegistry, StubProvider
from jolt_agent.providers.base import SECTIONS, ProviderError
from jolt_agent.providers.jtop_provider import JTopyProvider
from jolt_agent.providers.spark_provider import cpu_percent_from_deltas, parse_proc_stat

# --------------------------------------------------------------------------
# bullet 1
# --------------------------------------------------------------------------


async def test_section_failure_isolated_null_payload_with_errors_map() -> None:
    """Contract: "jtop sections fail independently — one bad section must not zero
    the payload; agent sends ``null`` per section + ``errors`` map".

    A raising power collector must leave every other section intact; the
    failed section is ``null`` plus a problem+json entry.
    """
    provider, _ = make_jtop_provider(
        cpu=RECORDED_CPU,
        gpu=RECORDED_GPU,
        power=RuntimeError("INA3221 read exploded"),
    )
    registry = ProviderRegistry([provider])
    data, errors = await registry.snapshot(list(SECTIONS))
    assert data["power"] is None
    assert set(errors) == {"power"}
    assert set(errors["power"]) == {"code", "message", "retryable"}
    assert errors["power"]["retryable"] is True
    # the payload is not zeroed: the good sections still serve
    assert data["cpu"] is not None and data["gpu"] is not None
    json.dumps({"sections": data, "errors": errors})  # wire-format safe


# --------------------------------------------------------------------------
# bullet 2
# --------------------------------------------------------------------------


def test_all_zero_cpu_sample_is_never_100_percent() -> None:
    """Contract: "All-zero CPU sample ≠ 100%" (a zero sample is plausible, not full load).

    An identical (zero-delta) ``/proc/stat`` pair must yield zeros — the
    classic divide-by-zero-jiffies guard that once reported 100 % busy.
    """
    total = parse_proc_stat(PROC_STAT_SAMPLE_1)["total"]
    assert cpu_percent_from_deltas(total, total) == {"user": 0.0, "system": 0.0, "idle": 0.0}
    # and a counter going backwards (counter wrap / reset) is zeros too
    backwards = [v + 10 for v in total]
    assert cpu_percent_from_deltas(backwards, total) == {"user": 0.0, "system": 0.0, "idle": 0.0}


# --------------------------------------------------------------------------
# bullet 3
# --------------------------------------------------------------------------


async def test_engine_cur_none_is_null_never_zero() -> None:
    """Contract: "``engine cur = None`` → entity ``unavailable`` for that cycle,
    not 0". The agent contract: jtop's missing rate stays JSON ``null``
    through provider AND registry — zeroing it is an integration bug.
    """
    provider, _ = make_jtop_provider(engine=RECORDED_ENGINES)
    engines = (await provider.snapshot(["engines"]))["engines"]
    assert engines["2D"]["cur"] is None
    assert '"cur": null' in json.dumps(engines)

    registry = ProviderRegistry([provider])
    data, errors = await registry.snapshot(["engines"])
    assert data["engines"]["2D"]["cur"] is None  # passthrough, never coerced
    assert errors == {}


# --------------------------------------------------------------------------
# bullet 4
# --------------------------------------------------------------------------


async def test_temperature_zones_discover_dynamically_not_frozen() -> None:
    """Contract: "Temperature/power zones appear/discover dynamically (JetPack
    differences)... removed zones become unavailable" — agent side: the
    served zone set always mirrors what is online *now*; a zone that goes
    offline disappears from the payload instead of freezing its last value.
    """
    zones: dict[str, Any] = {
        "cpu": {"online": True, "temp": 48.5},
        "tstat": {"online": True, "temp": 44.5},
    }
    provider = JTopyProvider(FakeJtop(temperature=zones))
    first = (await provider.snapshot(["temperature"]))["temperature"]
    assert {zone["name"] for zone in first["zones"]} == {"cpu", "tstat"}

    # JetPack difference: a new zone shows up, an old one goes offline
    zones["soctherm"] = {"online": True, "temp": 51.0}
    zones["tstat"] = {"online": False, "temp": -256.0}
    second = (await provider.snapshot(["temperature"]))["temperature"]
    names = {zone["name"] for zone in second["zones"]}
    assert names == {"cpu", "soctherm"}  # new zone appears, dead one dropped

    # DGX Spark side: an unreadable thermal zone is dropped, never frozen
    spark_provider, _ = make_spark_provider(files=dict(SPARK_FILES), dirs=dict(SPARK_DIRS))
    spark_zones = (await spark_provider.snapshot(["temperature"]))["temperature"]["zones"]
    assert all(zone["name"] != "thermal_zone1" for zone in spark_zones)


# --------------------------------------------------------------------------
# bullet 5
# --------------------------------------------------------------------------


async def test_thor950_gpu_latched_empty_section_present() -> None:
    """Agent contract for a GPU latched unavailable when the service
    started before NVML (the Thor NVML-latch scenario): the ``gpu``
    section stays present (empty) and the ``gpu_available`` capability
    goes false so downstream gates the GPU surface.
    """
    provider, _ = make_jtop_provider(board=THOR_BOARD, gpu=THOR_LATCHED_GPU)
    data = await provider.snapshot(["gpu"])
    assert data["gpu"] == {}  # present, never hidden
    caps = await provider.capabilities()
    assert caps["gpu_available"] is False


# --------------------------------------------------------------------------
# bullet 6
# --------------------------------------------------------------------------


async def test_dgx_spark_fallback_never_reads_nvml_gpu_memory() -> None:
    """Contract: "DGX Spark: jtop unverified — agent falls back to nvidia-smi/…
    providers; GPU-memory sensor may be empty on UMA — documented
    limitation." Agent contract: the gpu section carries no NVML memory key
    at all (unified memory), and the ``engines`` section degrades to null
    without an error entry (no DGX OS source). The import-based fallback
    order (jtop→spark→stubs) is pinned by the registry tests in
    test_provider_jtop.py; runtime takeover is the client suite's
    test_registry_fallback.py.
    """
    spark_provider, _ = make_spark_provider(commands=dict(SPARK_COMMANDS))
    gpu = (await spark_provider.snapshot(["gpu"]))["gpu"]
    assert gpu["name"] == "NVIDIA GB10"
    assert "memory" not in gpu  # UMA limitation — never read from NVML

    registry = ProviderRegistry([spark_provider])
    data, errors = await registry.snapshot(["gpu", "engines"])
    assert data["gpu"] is not None
    assert data["engines"] is None  # no source on DGX OS
    assert errors == {}  # null without an error entry (unknown-section rule)


# --------------------------------------------------------------------------
# orchestrator additions — stale series, disk units, auth, capabilities
# --------------------------------------------------------------------------


async def test_stale_labelled_series_dropped_not_frozen() -> None:
    """Stale labelled series are dropped, never frozen(carried
    into the same failure model): offline CPU cores, engines, temperature zones
    (the -256 sentinel), power rails and offline EMC all leave the payload —
    and a lost connection raises instead of serving frozen values as fresh.
    """
    provider, _ = make_jtop_provider(
        cpu=RECORDED_CPU,
        engine=RECORDED_ENGINES,
        temperature=RECORDED_TEMPERATURE,
        power=RECORDED_POWER,
        memory=RECORDED_MEMORY,
    )
    data = await provider.snapshot(list(SECTIONS))
    assert "5" not in data["cpu"]["cores"]  # offline core dropped
    assert "3D" not in data["engines"] and "NVENC" not in data["engines"]
    zone_names = {zone["name"] for zone in data["temperature"]["zones"]}
    assert "tboard" not in zone_names  # -256 offline sentinel dropped
    assert "VDD_SOC" not in data["power"]["rails"]  # offline rail dropped
    assert "EMC" in data["memory"]  # online EMC kept

    offline_emc: dict[str, Any] = {
        **RECORDED_MEMORY,
        "EMC": {**RECORDED_MEMORY["EMC"], "online": False},
    }
    killed, _ = make_jtop_provider(memory=offline_emc)
    assert "EMC" not in (await killed.snapshot(["memory"]))["memory"]

    # connection loss: the provider must refuse to serve the frozen cache
    client = FakeJtop(cpu=RECORDED_CPU)
    broken = JTopyProvider(client)
    assert "cpu" in await broken.snapshot(["cpu"])
    client.ok_error = FakeJtopError("Lost connection with jtop server")
    with pytest.raises(ProviderError) as excinfo:
        await broken.snapshot(["cpu"])
    assert excinfo.value.code == "provider_down"
    assert broken.ready is False


async def test_disk_units_kept_as_reported_gib_on_jtop_bytes_on_spark() -> None:
    """Disk pitfall (units): jtop's ``unit: "G"`` is 1024³ (GiB)
    and is kept as reported — never silently reinterpreted as SI GB. The
    DGX Spark provider reports raw bytes; neither side converts.
    """
    provider, _ = make_jtop_provider(disk=RECORDED_DISK)
    disk = (await provider.snapshot(["disk"]))["disk"]
    assert disk["unit"] == "G"
    assert disk["total"] == 59.31  # GiB as reported
    assert disk["used"] == 12.7

    spark_provider, _ = make_spark_provider(
        files=dict(SPARK_FILES), disk_usage=dict(SPARK_DISK_USAGE)
    )
    mounts = (await spark_provider.snapshot(["disk"]))["disk"]["mounts"]
    assert mounts[0]["total_bytes"] == 500_000_000_000  # raw bytes, no conversion


def test_auth_token_compare_is_constant_time() -> None:
    """Auth pitfall: the bearer-token comparison must be
    constant-time. Behavioural checks plus a source guard so a future
    refactor to ``==`` cannot slip through unnoticed.
    """
    assert tokens_match("tok", "tok")
    assert not tokens_match("tok", "tox")  # single char off
    assert not tokens_match("tok", "tokX")  # prefix-of-longer attack shape
    assert not tokens_match("", "tok")
    source = inspect.getsource(tokens_match)
    assert "compare_digest" in source  # hmac constant-time compare retained


async def test_capability_availability_gates_downstream() -> None:
    """Capability availability drives everything downstream:
    - a GPU with no numeric load (NVML latch) reports ``gpu_available``
      false while the section stays present;
    - an unready provider does not claim presence in ``providers``;
    - spark controls are gated on sensors that actually answer (fan/suspend).
    """
    no_load_gpu = {"GPU": {"type": "integrated", "status": {"load": None}, "freq": {}}}
    provider, _ = make_jtop_provider(gpu=no_load_gpu)
    caps = await provider.capabilities()
    assert caps["gpu_available"] is False

    dead_client = FakeJtop()
    dead_client.start_error = FakeJtopError("socket missing")
    registry = ProviderRegistry([JTopyProvider(dead_client)])
    assert (await registry.probe())["providers"] == []  # unready ≠ present

    bare, _ = make_spark_provider()
    full, _ = make_spark_provider(files=dict(SPARK_FILES), dirs=dict(SPARK_DIRS))
    assert "fan" not in (await bare.capabilities())["controls"]
    assert "fan" in (await full.capabilities())["controls"]
    assert "suspend" in (await full.capabilities())["controls"]
    # stub-only registries keep exactly the three aggregate keys (back-compat)
    stub_caps = await ProviderRegistry([StubProvider("stub-jtop")]).probe()
    assert set(stub_caps) == {"providers", "controls", "nvpmodel_models"}
