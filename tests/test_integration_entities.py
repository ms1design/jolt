"""Golden entity matrix per board.

All seven recorded identity fixtures in ``client/tests/fixtures/identity/``
(read-only — the client suite owns the goldens) drive the entity
layer: device name/model/serial/sw_version derive per board, unit table holds,
and the entity counts stay inside the default-enabled ≤25 budget.

Each board's capabilities are wrapped into a status payload in its
provider's shape (jtop vs DGX Spark flat) — the schema round-trip guarantees
the fixtures parse.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt.const import (
    API_V1_PREFIX,
    CONF_DEVICE_ID,
    DOMAIN,
    IDENTITY_ENDPOINT,
)
from custom_components.jolt.entity import MANUFACTURER
from tests.helpers import HOST, PORT, STATUS_URL, TOKEN, agent_url, device_by_identifier
from tests.test_entities import (
    _registry_entries,
    full_jtop_status_payload,
    spark_status_payload,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
IDENTITY_DIR = REPO_ROOT / "client" / "tests" / "fixtures" / "identity"

# Poll mode with a long interval: quiet entry, no competing background refresh.
OPTIONS: dict[str, Any] = {"mode": "poll", "interval": 60}

# Golden entity counts per provider shape (Ⓓ rows registered but disabled;
# telemetry platforms only). Consolidation round item 1 (2026-12-15) removed
# the three mirror sensors (fan_profile / jetson_clocks / nvpmodel — the fan
# entity, the jc switch and the power-mode select own that data now):
# jtop: 49 registered; Spark: 18 registered (the DGX OS path never had the
# trio, and the separate fan_speed sensor retired in favour of the native
# read-only fan entities). The eight device-scoped token-economics sensors
# (energy, joules_per_token, token_cost_local/cloud, savings rate/total,
# spend_total, total_energy_cost) are default-enabled: jtop 49+8=57
# registered, Spark 18+8=26.
# Detail rows (per-core CPU, power rails, engine loads, codec blocks, EMC)
# are opt-in now, while the single CPU frequency entity joins the enabled
# set: jtop 46 enabled / 58 registered; Spark 24 enabled / 26 registered
# (two per-core CPU rows disabled).
ENABLED_COUNTS = {"jtop": 46, "spark": 24}
REGISTERED_COUNTS = {"jtop": 58, "spark": 26}

# The telemetry platforms of this F2 matrix — the control platforms
# (select/switch/fan/button/number) register alongside every entry, but
# their goldens belong to the control-platform suites, not here.
TELEMETRY_DOMAINS = ("sensor", "binary_sensor")


def _boards() -> list[str]:
    """The recorded board fixtures, read-only, sorted by stem."""
    return sorted(path.stem for path in IDENTITY_DIR.glob("*.json"))


def _status_payload(identity: dict[str, Any], spark: bool) -> dict[str, Any]:
    """A unit-table payload in the board's provider shape + fixture capabilities."""
    payload = spark_status_payload() if spark else full_jtop_status_payload()
    # Fresh meta per payload — never mutate the shared META of test_entities.
    payload["meta"] = {
        "agent": identity["agent"],
        "device_id": identity["device_id"],
        "uptime": 3600.5,
        "interval": 2.0,
        "capabilities": identity["capabilities"],
    }
    return payload


async def _setup_board(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    identity: dict[str, Any],
    status_payload: dict[str, Any],
) -> MockConfigEntry:
    """Set up one entry for a recorded board; identity served verbatim."""
    device_id = identity["device_id"]
    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=identity)
    aioclient_mock.get(STATUS_URL, json=status_payload)
    aioclient_mock.get(
        agent_url(f"{API_V1_PREFIX}/control/jetson_clocks"), json={"boot": False}
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_TOKEN: TOKEN,
            CONF_DEVICE_ID: device_id,
        },
        unique_id=device_id,
        title="Jetson matrix",
        options=dict(OPTIONS),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


@pytest.mark.parametrize("board", _boards())
async def test_golden_entity_matrix_per_board(
    board: str, hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Per recorded board: naming chain, serial/sw, unit table, entity counts."""
    identity = json.loads((IDENTITY_DIR / f"{board}.json").read_text())
    device_id = identity["device_id"]
    shape = "spark" if identity["capabilities"]["providers"] == ["spark"] else "jtop"
    entry = await _setup_board(
        hass, aioclient_mock, identity, _status_payload(identity, shape == "spark")
    )

    device = device_by_identifier(hass, (DOMAIN, device_id))
    assert device is not None
    # Naming chain Module → Model → title; model = <name sans vendor> [<p-number>].
    assert device.name == (identity["module"] or identity["model"])
    assert device.model == (
        identity["model"]
        if shape == "spark"
        else (
            f"{identity['module'].removeprefix(f'{MANUFACTURER} ')}"
            f" {identity['p_number']}"
        )
    )
    assert device.serial_number == identity["serial"]
    if shape == "spark":
        assert device.sw_version is None  # no Jetpack/L4T on DGX OS
    else:
        assert device.sw_version == (
            f"Jetpack {identity['jetpack']} / L4T {identity['l4t']}"
        )

    # Unit contract holds on every board (telemetry platforms only —
    # control entities register alongside but are not this matrix's goldens).
    entries = {
        unique_id: reg
        for unique_id, reg in _registry_entries(hass, entry).items()
        if reg.domain in TELEMETRY_DOMAINS
    }

    def _unit(suffix: str) -> str | None:
        reg = entries.get(f"{device_id}-{suffix}")
        assert reg is not None and reg.entity_id is not None
        state = hass.states.get(reg.entity_id)
        assert state is not None
        return state.attributes["unit_of_measurement"]

    assert _unit("cpu_utilization") == "%"
    assert _unit("memory_used") == "GiB"
    assert _unit("temperature_cpu") == "°C"

    # Golden counts: Ⓓ rows registered-but-disabled; ≤25 enabled budget.
    enabled = [reg for reg in entries.values() if reg.disabled_by is None]
    assert len(enabled) == ENABLED_COUNTS[shape]
    assert len(entries) == REGISTERED_COUNTS[shape]
