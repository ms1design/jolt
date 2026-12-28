"""Energy-panel price/currency adapter tests.

The Energy panel is the single source of truth: the resolver maps the
stored prefs (an async-singleton manager whose ``data`` the tests set
directly) + live states onto ``(price, currency, source)`` rows — all three
pricing modes, both resolution paths (direct source match, device-consumption
grid fallback), the absent case and the defensive garbage handling.

HA 2026.12 stores grid sources flat (``stat_energy_from`` / price keys on the
source, no ``flow_from``); every behaviour is tested against that shape and
the legacy ``flow_from`` shape is covered separately for parity.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.components.energy.data import async_get_manager
from homeassistant.core import HomeAssistant

from custom_components.jolt.energy_prefs import (
    PRICE_SOURCE_COST,
    PRICE_SOURCE_ENTITY,
    PRICE_SOURCE_STATIC,
    EnergyPrice,
    EnergyPriceResolver,
    _entity_currency,
)

ENTITY = "sensor.jetson_spark_energy"


# ---------------------------------------------------------------- helpers --


async def _prefs_manager(hass: HomeAssistant, prefs: Any) -> Any:
    """The real lazy manager with ``data`` set directly (no storage round)."""
    manager = await async_get_manager(hass)
    manager.data = prefs
    return manager


def _grid(
    number: float | None = None,
    entity: str | None = None,
    cost: str | None = None,
    stat_energy_from: str = "sensor.grid_in",
) -> dict[str, Any]:
    """HA 2026.12 unified flat grid source (no ``flow_from``)."""
    return {
        "type": "grid",
        "stat_energy_from": stat_energy_from,
        "stat_cost": cost,
        "entity_energy_price": entity,
        "number_energy_price": number,
    }


def _legacy_grid(
    number: float | None = None,
    entity: str | None = None,
    cost: str | None = None,
    stat_energy_from: str = "sensor.grid_in",
) -> dict[str, Any]:
    """Legacy pre-2026.12 grid source with ``flow_from`` legs."""
    return {
        "type": "grid",
        "flow_from": [
            {
                "stat_energy_from": stat_energy_from,
                "stat_cost": cost,
                "entity_energy_price": entity,
                "number_energy_price": number,
            }
        ],
        "flow_to": [],
        "cost_adjustment_day": 0.0,
    }


def _prefs(*sources: dict[str, Any], tracked: bool = True) -> dict[str, Any]:
    return {
        "energy_sources": list(sources),
        "device_consumption": (
            [{"stat_consumption": ENTITY, "name": None}] if tracked else []
        ),
    }


# ------------------------------------------------------------- resolution --


async def test_static_grid_price_via_device_tracking(
    hass: HomeAssistant,
) -> None:
    """The Energy → device flow: the entity is tracked as device consumption
    and the HA 2026.12 flat grid source carries the static price (home currency)."""
    manager = await _prefs_manager(hass, _prefs(_grid(number=0.35)))
    resolver = EnergyPriceResolver(hass)
    price = resolver.resolve(manager, ENTITY)
    assert price == EnergyPrice(0.35, hass.config.currency, PRICE_SOURCE_STATIC)


@pytest.mark.parametrize("make_grid", [_legacy_grid, _grid], ids=["legacy", "unified"])
async def test_grid_direct_match_both_shapes(
    hass: HomeAssistant, make_grid: Any
) -> None:
    """A grid source whose ``stat_energy_from`` is the entity matches
    directly even without device-consumption tracking (both storage shapes)."""
    manager = await _prefs_manager(
        hass,
        _prefs(
            make_grid(number=0.35, stat_energy_from=ENTITY),
            tracked=False,
        ),
    )
    resolver = EnergyPriceResolver(hass)
    assert resolver.resolve(manager, ENTITY) == EnergyPrice(
        0.35, hass.config.currency, PRICE_SOURCE_STATIC
    )


@pytest.mark.parametrize("make_grid", [_legacy_grid, _grid], ids=["legacy", "unified"])
async def test_legacy_and_unified_grid_shapes_agree(
    hass: HomeAssistant, make_grid: Any
) -> None:
    """Legacy ``flow_from`` and unified flat sources resolve identically in
    all three pricing modes (static, entity, derived cost)."""
    hass.states.async_set("sensor.tariff", "0.72", {"unit_of_measurement": "PLN/kWh"})
    manager = await _prefs_manager(hass, _prefs(make_grid(entity="sensor.tariff")))
    resolver = EnergyPriceResolver(hass)
    assert resolver.resolve(manager, ENTITY) == EnergyPrice(
        0.72, "PLN", PRICE_SOURCE_ENTITY
    )

    manager = await _prefs_manager(hass, _prefs(make_grid(number=0.35)))
    resolver = EnergyPriceResolver(hass)
    assert resolver.resolve(manager, ENTITY) == EnergyPrice(
        0.35, hass.config.currency, PRICE_SOURCE_STATIC
    )

    hass.states.async_set(ENTITY, "100.0")
    hass.states.async_set("sensor.cost", "10.0", {"unit_of_measurement": "PLN"})
    manager = await _prefs_manager(hass, _prefs(make_grid(cost="sensor.cost")))
    resolver = EnergyPriceResolver(hass)
    assert resolver.resolve(manager, ENTITY) is None
    hass.states.async_set(ENTITY, "110.0")
    hass.states.async_set("sensor.cost", "13.0", {"unit_of_measurement": "PLN"})
    assert resolver.resolve(manager, ENTITY) == EnergyPrice(
        0.3, "PLN", PRICE_SOURCE_COST
    )


async def test_entity_price_carries_its_unit_currency(
    hass: HomeAssistant,
) -> None:
    """A price entity's unit carries the currency (PLN/kWh → PLN)."""
    hass.states.async_set("sensor.tariff", "0.72", {"unit_of_measurement": "PLN/kWh"})
    manager = await _prefs_manager(hass, _prefs(_grid(entity="sensor.tariff")))
    resolver = EnergyPriceResolver(hass)
    price = resolver.resolve(manager, ENTITY)
    assert price == EnergyPrice(0.72, "PLN", PRICE_SOURCE_ENTITY)


async def test_direct_source_match_wins(hass: HomeAssistant) -> None:
    """(1) A source whose ``stat_energy_from`` IS the entity wins over the
    device-tracking fallback (a gas-style source references it directly)."""
    hass.states.async_set("sensor.gas_price", "1.5", {"unit_of_measurement": "USD/m³"})
    source = {
        "type": "gas",
        "stat_energy_from": ENTITY,
        "stat_cost": None,
        "entity_energy_price": "sensor.gas_price",
        "number_energy_price": None,
    }
    manager = await _prefs_manager(hass, _prefs(source, _grid(number=9.9)))
    resolver = EnergyPriceResolver(hass)
    price = resolver.resolve(manager, ENTITY)
    # The gas source matched — NOT the grid's 9.9.
    assert price == EnergyPrice(1.5, "USD", PRICE_SOURCE_ENTITY)


async def test_unpriced_direct_leg_yields_priced_sibling(hass: HomeAssistant) -> None:
    """Device referenced as an UNPRICED grid flow leg (a common mis-setup:
    device meters added under Electricity grid): the priced sibling leg
    prices it — an unpriced direct match must not shadow it. With no priced
    leg anywhere the unpriced direct holder comes back (→ repair issue)."""
    device_leg = {
        "stat_energy_from": ENTITY,
        "stat_cost": None,
        "entity_energy_price": None,
        "number_energy_price": None,
    }
    mains = {
        "stat_energy_from": "sensor.mains",
        "stat_cost": None,
        "entity_energy_price": None,
        "number_energy_price": 0.5,
    }
    grid = {
        "type": "grid",
        "flow_from": [device_leg, mains],
        "flow_to": [],
        "cost_adjustment_day": 0.0,
    }
    manager = await _prefs_manager(hass, _prefs(grid))
    resolver = EnergyPriceResolver(hass)
    assert resolver.resolve(manager, ENTITY) == EnergyPrice(
        0.5, hass.config.currency, PRICE_SOURCE_STATIC
    )

    legacy_no_price = dict(grid, flow_from=[device_leg])
    manager = await _prefs_manager(hass, _prefs(legacy_no_price))
    assert resolver.resolve(manager, ENTITY) is None
    holder = EnergyPriceResolver(hass)._find_pricing_holder(
        _prefs(legacy_no_price)["energy_sources"], ENTITY, _prefs(legacy_no_price)
    )
    assert holder is device_leg

    unified_no_price = _grid(stat_energy_from=ENTITY)
    manager = await _prefs_manager(hass, _prefs(unified_no_price))
    assert resolver.resolve(manager, ENTITY) is None
    holder = EnergyPriceResolver(hass)._find_pricing_holder(
        _prefs(unified_no_price)["energy_sources"], ENTITY, _prefs(unified_no_price)
    )
    assert holder is unified_no_price


async def test_cost_mode_derives_and_keeps_stale(
    hass: HomeAssistant,
) -> None:
    """stat_cost: Δcost/Δenergy from the entity states; first sample derives
    nothing yet; a reset keeps the previous derivation."""
    hass.states.async_set(ENTITY, "100.0")
    hass.states.async_set("sensor.cost", "10.0", {"unit_of_measurement": "PLN"})
    manager = await _prefs_manager(hass, _prefs(_grid(cost="sensor.cost")))
    resolver = EnergyPriceResolver(hass)

    # First sample: no previous pair — nothing derivable yet.
    assert resolver.resolve(manager, ENTITY) is None

    # Second sample: 3.0 PLN over 10 kWh -> 0.3 PLN/kWh.
    hass.states.async_set(ENTITY, "110.0")
    hass.states.async_set("sensor.cost", "13.0", {"unit_of_measurement": "PLN"})
    price = resolver.resolve(manager, ENTITY)
    assert price == EnergyPrice(0.3, "PLN", PRICE_SOURCE_COST)

    # Engine/meter reset (cost falls): the previous derivation survives.
    hass.states.async_set(ENTITY, "5.0")
    hass.states.async_set("sensor.cost", "1.0", {"unit_of_measurement": "PLN"})
    assert resolver.resolve(manager, ENTITY) == price

    # Clean pair again: the derivation follows the new slope.
    hass.states.async_set(ENTITY, "15.0")
    hass.states.async_set("sensor.cost", "4.0", {"unit_of_measurement": "PLN"})
    price = resolver.resolve(manager, ENTITY)
    assert price is not None
    assert price.price_per_kwh == pytest.approx(0.3)


async def test_legacy_multi_leg_grid_fallback_picks_first_PRICED_leg(
    hass: HomeAssistant,
) -> None:
    """Legacy multi-leg grid source (multi-tariff): the device-tracked
    fallback selects the first leg that actually carries a price — an
    unpriced leg must not shadow a priced sibling."""
    unpriced = {
        "stat_energy_from": "sensor.grid_in",
        "stat_cost": None,
        "entity_energy_price": None,
        "number_energy_price": None,
    }
    priced = {
        "stat_energy_from": "sensor.grid_in",
        "stat_cost": None,
        "entity_energy_price": None,
        "number_energy_price": 0.5,
    }
    grid = {
        "type": "grid",
        "flow_from": [unpriced, priced],
        "flow_to": [],
        "cost_adjustment_day": 0.0,
    }
    manager = await _prefs_manager(hass, _prefs(grid))
    resolver = EnergyPriceResolver(hass)
    price = resolver.resolve(manager, ENTITY)
    assert price == EnergyPrice(0.5, hass.config.currency, PRICE_SOURCE_STATIC)


async def test_absent_prefs_is_none(hass: HomeAssistant) -> None:
    """No manager / no prefs / untracked entity / garbage — all ``None``
    (the caller owns the repair issue)."""
    resolver = EnergyPriceResolver(hass)
    assert resolver.resolve(None, ENTITY) is None

    unconfigured = await async_get_manager(hass)
    assert unconfigured.data is None
    assert resolver.resolve(unconfigured, ENTITY) is None

    manager = await _prefs_manager(hass, _prefs(_grid(number=0.35), tracked=False))
    assert resolver.resolve(manager, ENTITY) is None
    assert resolver.resolve(manager, None) is None

    garbage = await _prefs_manager(hass, "not-a-dict")  # type: ignore[arg-type]
    assert resolver.resolve(garbage, ENTITY) is None
    broken = await _prefs_manager(
        hass, {"energy_sources": "junk", "device_consumption": 3}
    )
    assert resolver.resolve(broken, ENTITY) is None


async def test_unpriced_holder_is_none(hass: HomeAssistant) -> None:
    """A tracked entity with NO price anywhere is unresolved (the panel
    simply has no price configured)."""
    manager = await _prefs_manager(hass, _prefs(_grid(), tracked=True))
    resolver = EnergyPriceResolver(hass)
    assert resolver.resolve(manager, ENTITY) is None


async def test_zero_or_negative_price_is_unknown(hass: HomeAssistant) -> None:
    """A 0/negative panel price is indistinguishable from unset in the
    money math — ``None``."""
    hass.states.async_set("sensor.tariff", "0", {"unit_of_measurement": "EUR/kWh"})
    manager = await _prefs_manager(hass, _prefs(_grid(entity="sensor.tariff")))
    resolver = EnergyPriceResolver(hass)
    assert resolver.resolve(manager, ENTITY) is None


def test_entity_currency_rules() -> None:
    """The unit→currency rule: strip /kWh, accept short codes, else fallback."""
    assert _entity_currency("PLN/kWh", "EUR") == "PLN"
    assert _entity_currency("usd/kwh", "EUR") == "USD"
    assert _entity_currency("$", "EUR") == "$"
    assert _entity_currency("kWh", "EUR") == "EUR"  # a bare energy unit
    assert _entity_currency(None, "EUR") == "EUR"
    assert _entity_currency("some very long unit name", "EUR") == "EUR"


async def test_state_number_and_unit_edge_paths(hass: HomeAssistant) -> None:
    """The state reader refuses noise instead of guessing."""
    from custom_components.jolt.energy_prefs import _state_number, _state_unit

    # missing entity
    assert _state_number(hass, "sensor.absent") is None
    # non-numeric state
    hass.states.async_set("sensor.txt", "warm")
    assert _state_number(hass, "sensor.txt") is None
    # non-finite
    hass.states.async_set("sensor.inf", "inf")
    got = _state_number(hass, "sensor.inf")
    assert got is None or got[0] == float("inf")
    # the unit reader: attributes absent → None
    hass.states.async_set("sensor.bare", "1.5")
    assert _state_unit(hass.states.get("sensor.bare")) is None

    # a real float+unit round trip
    hass.states.async_set("sensor.p", "0.9", {"unit_of_measurement": "EUR/kWh"})
    value, unit = _state_number(hass, "sensor.p")
    assert value == 0.9 and unit == "EUR/kWh"


async def test_manager_failure_and_junk_sources(hass: HomeAssistant) -> None:
    """Storage failure degrades to None; junk source rows never raise."""
    from unittest.mock import AsyncMock, patch

    from custom_components.jolt import energy_prefs as energy_prefs_module

    resolver = EnergyPriceResolver(hass)
    with patch.object(
        energy_prefs_module,
        "async_get_manager",
        AsyncMock(side_effect=OSError("storage gone")),
    ):
        assert await resolver.async_init_manager() is None

    # junk rows among the sources: skipped by both scan passes
    manager = await _prefs_manager(
        hass,
        {
            "energy_sources": ["junk", _grid(number=0.42), {"type": "grid"}],
            "device_consumption": [{"stat_consumption": ENTITY, "name": None}],
        },
    )
    price = resolver.resolve(manager, ENTITY)
    assert price == EnergyPrice(0.42, hass.config.currency, PRICE_SOURCE_STATIC)


def test_positive_number_guards_overflow_and_nonfinite() -> None:
    """Huge ints and non-finite panel prices degrade to None."""
    from custom_components.jolt.energy_prefs import _positive_number

    huge = 10**400
    assert _positive_number(huge) is None
    assert _positive_number(-huge) is None
    assert _positive_number(float("inf")) is None
    assert _positive_number(float("nan")) is None
    assert _positive_number(True) is None
    assert _positive_number(0.35) == pytest.approx(0.35)


async def test_huge_panel_price_degrades_to_none(hass: HomeAssistant) -> None:
    """A huge stored static price resolves as unknown, never raises."""
    manager = await _prefs_manager(hass, _prefs(_grid(number=10**400)))
    resolver = EnergyPriceResolver(hass)
    assert resolver.resolve(manager, ENTITY) is None
