"""Energy-panel price/currency adapter.

The Home Assistant **Energy panel is the single source of truth** for the
device's energy price and the display currency — the retired
``energy_price_kwh`` / ``token_price_entity`` options are gone and the money
math runs on what the panel itself is configured with:

1. an energy **source** whose ``stat_energy_from`` is this device's energy
   entity → that source's pricing mode;
2. the entity tracked as a **device consumption** (the Energy → device flow)
   → the grid source's price (a device consumes grid power; the panel's grid
   price IS its energy price);
3. nothing configured → ``(None, None)`` and the repair issue (the caller
   owns the issue registry dance).

Each pricing holder offers three modes, resolved in this order:

- ``number_energy_price`` — the panel's static price (home currency);
- ``entity_energy_price`` — a price entity whose state is the price per kWh
  (its unit carries the currency: ``PLN/kWh`` → ``PLN``);
- ``stat_cost`` — a cost entity: the price is DERIVED as Δcost/Δenergy from
  the entity states (two samples; resets/stale keep the previous derivation).

Currency: the pricing entity's unit when it carries one, else the panel's
home currency (``hass.config.currency``).

The prefs shape is parsed DEFENSIVELY (``Any`` + isinstance checks): the
manager loads from storage, and the energy component's own TypedDicts vary
across HA versions (HA 2026.12 stores grid pricing flat on the source;
legacy storage nests it under ``flow_from``; the manager is an async
singleton — ``await async_get_manager(hass)``).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.components.energy.data import async_get_manager
from homeassistant.core import HomeAssistant

if TYPE_CHECKING:  # pragma: no cover - typing only
    from homeassistant.components.energy.data import EnergyManager

_LOGGER = logging.getLogger(__name__)

# The three pricing-mode labels (``EnergyPrice.source``).
PRICE_SOURCE_STATIC = "static"
PRICE_SOURCE_ENTITY = "entity"
PRICE_SOURCE_COST = "cost"


@dataclass(frozen=True, slots=True)
class EnergyPrice:
    """One resolved price row: kWh price in the DISPLAY currency + provenance.

    ``currency`` is the panel's display currency for this pricing source
    (the price entity's unit when it carries one, else the home currency).
    """

    price_per_kwh: float
    currency: str
    source: str  # PRICE_SOURCE_* — provenance for the sensor attrs


def _positive_number(value: Any) -> float | None:
    """A finite positive float, else ``None`` (a 0 price is indistinguishable
    from unset in the money math — the panel's own 0 renders as free but our
    engine treats non-positive as unknown)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:
            return None
        if math.isfinite(number) and number > 0.0:
            return number
    return None


def _entity_currency(state_unit: str | None, fallback: str) -> str:
    """The currency carried by a state's unit (``PLN/kWh`` → ``PLN``).

    Price units come in ``CODE/…`` form (kWh, m³, whatever) — the code
    before the slash wins. A bare code (or symbol) up to 8 chars wins too;
    anything else (``kWh``, ``none``, missing) falls back to the home
    currency.
    """
    if not isinstance(state_unit, str):
        return fallback
    cleaned = state_unit.strip()
    if "/" in cleaned:
        cleaned = cleaned.split("/", 1)[0].strip()
    if cleaned and len(cleaned) <= 8 and cleaned.lower() != "kwh":
        return cleaned.upper()
    return fallback


def _state_unit(state: Any) -> str | None:
    """The state's unit of measurement (2025.1 keeps it in the attributes —
    ``State.unit_of_measurement`` only exists in newer cores)."""
    attributes = getattr(state, "attributes", None)
    if isinstance(attributes, dict):
        unit = attributes.get("unit_of_measurement")
        if isinstance(unit, str):
            return unit
    return None


def _state_number(
    hass: HomeAssistant, entity_id: str
) -> tuple[float, str | None] | None:
    """The state's numeric value + its unit, when the entity answers."""
    state = hass.states.get(entity_id)
    if state is None:
        return None
    try:
        value = float(state.state)
    except TypeError, ValueError:
        return None
    if not math.isfinite(value):
        return None
    return value, _state_unit(state)


class EnergyPriceResolver:
    """Per-entry resolver: energy prefs + live states → the price row.

    One instance per config entry (created at setup). The cost-derivation
    sampling state lives on the instance: each :meth:`resolve` samples the
    cost and energy entities and derives Δcost/Δenergy — the previous
    derivation is kept when a sample is missing, resets or goes stale
    (never a phantom price).
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Bind to the instance (states are read lazily at resolve time)."""
        self._hass = hass
        self._energy_entity_id: str | None = None
        self._cost_sample: tuple[float, float] | None = None  # (cost, energy)
        self._cost_price: float | None = None

    async def async_init_manager(self) -> EnergyManager | None:
        """Initialize the energy manager (async singleton; ``None`` on trouble).

        The manager lazy-loads the stored prefs and keeps ``data`` live —
        panel edits mutate it in place, so the per-tick reads below pick
        changes up without any wiring. A storage failure degrades to
        ``None`` (no price, repair issue) and never blocks entry setup.
        """
        try:
            manager: EnergyManager = await async_get_manager(self._hass)
            return manager
        except Exception as err:  # noqa: BLE001 — deliberate degrade, never block setup
            _LOGGER.warning("energy prefs unavailable: %s", err)
            return None

    def resolve(
        self, manager: EnergyManager | None, energy_entity_id: str | None
    ) -> EnergyPrice | None:
        """Resolve this device's price row from the panel prefs.

        ``energy_entity_id`` is the integration's energy sensor entity id
        (``None`` before the platform sync registers it). ``None`` means
        "not configured / not derivable yet" — the caller raises the repair
        issue then.
        """
        prefs: Any = manager.data if manager is not None else None
        if not isinstance(prefs, dict) or not energy_entity_id:
            return None
        self._energy_entity_id = energy_entity_id
        fallback = self._hass.config.currency
        sources = prefs.get("energy_sources")
        sources = sources if isinstance(sources, list) else []
        holder = self._find_pricing_holder(sources, energy_entity_id, prefs)
        if not isinstance(holder, dict):
            return None
        return self._price_from(holder, fallback)

    def _find_pricing_holder(
        self, sources: list[Any], energy_entity_id: str, prefs: dict[str, Any]
    ) -> dict[str, Any] | None:
        """The pricing holder for this device's energy entity.

        (1) a source whose ``stat_energy_from`` (grid: any ``flow_from`` leg)
        references the entity wins — priced legs immediately, unpriced ones
        only as last resort; (2) otherwise any PRICED grid leg: a device
        draws from the grid, so the panel's grid price is its price, whether
        the entity is tracked as device consumption or referenced directly
        (an unpriced direct leg must not shadow a priced sibling).
        """
        direct: dict[str, Any] | None = None
        for source in sources:
            if not isinstance(source, dict):
                continue
            for leg in self._legs(source):
                if (
                    isinstance(leg, dict)
                    and leg.get("stat_energy_from") == energy_entity_id
                ):
                    if self._priced(leg):
                        return leg
                    direct = direct or leg
        consumption = prefs.get("device_consumption")
        tracked = (
            any(
                isinstance(entry, dict)
                and entry.get("stat_consumption") == energy_entity_id
                for entry in consumption
            )
            if isinstance(consumption, list)
            else False
        )
        if tracked or direct is not None:
            for source in sources:
                if not isinstance(source, dict) or source.get("type") != "grid":
                    continue
                for leg in self._legs(source):
                    if isinstance(leg, dict) and self._priced(leg):
                        return leg
        return direct

    @staticmethod
    def _legs(source: dict[str, Any]) -> list[Any]:
        """The pricing holders of one source.

        HA 2026.12 stores grid pricing flat on the source itself
        (``stat_energy_from`` / price keys, no ``flow_from``); legacy
        storage nests the legs under ``flow_from``. Flat keys on a grid
        source are inspected as a legacy-compatible fallback too.
        """
        if source.get("type") != "grid":
            return [source]
        flow = source.get("flow_from")
        legs: list[Any] = list(flow) if isinstance(flow, list) else []
        if not legs or any(
            key in source
            for key in (
                "stat_energy_from",
                "stat_cost",
                "entity_energy_price",
                "number_energy_price",
            )
        ):
            legs.append(source)
        return legs

    @staticmethod
    def _priced(holder: dict[str, Any]) -> bool:
        """True when the holder declares ANY price (number, entity or cost)."""
        number = holder.get("number_energy_price")
        if isinstance(number, (int, float)) and not isinstance(number, bool):
            return True
        if isinstance(holder.get("entity_energy_price"), str):
            return True
        return isinstance(holder.get("stat_cost"), str)

    def _price_from(self, holder: dict[str, Any], fallback: str) -> EnergyPrice | None:
        """The price row from one pricing holder (mode order: static, entity,
        derived cost)."""
        number = _positive_number(holder.get("number_energy_price"))
        if number is not None:
            return EnergyPrice(number, fallback, PRICE_SOURCE_STATIC)
        entity_id = holder.get("entity_energy_price")
        if isinstance(entity_id, str) and entity_id.strip():
            sampled = _state_number(self._hass, entity_id.strip())
            if sampled is not None:
                value, unit = sampled
                price = _positive_number(value)
                if price is not None:
                    return EnergyPrice(
                        price, _entity_currency(unit, fallback), PRICE_SOURCE_ENTITY
                    )
        cost_id = holder.get("stat_cost")
        if isinstance(cost_id, str) and cost_id.strip():
            return self._derived_cost(cost_id.strip(), fallback)
        return None

    def _derived_cost(self, cost_entity_id: str, fallback: str) -> EnergyPrice | None:
        """Δcost/Δenergy from the two entities' states (self-sampled — no
        recorder statistics queries).

        The derivation needs two consecutive samples; a reset (either value
        falling) or a missing sample keeps the PREVIOUS derivation (stale
        keep — a price never vanishes because one state blinked). The cost
        entity's unit carries the currency when it is a bare code.
        """
        cost_state = self._hass.states.get(cost_entity_id)
        energy_entity = self._energy_entity_id
        energy_state = (
            self._hass.states.get(energy_entity) if energy_entity is not None else None
        )
        if cost_state is None or energy_state is None:
            return self._cost_row(cost_state, fallback)
        try:
            cost = float(cost_state.state)
            energy = float(energy_state.state)
        except TypeError, ValueError:
            return self._cost_row(cost_state, fallback)
        if not (math.isfinite(cost) and math.isfinite(energy)):
            return self._cost_row(cost_state, fallback)
        previous = self._cost_sample
        self._cost_sample = (cost, energy)
        if previous is not None:
            d_cost = cost - previous[0]
            d_energy = energy - previous[1]
            if d_energy > 0.0 and d_cost >= 0.0:
                self._cost_price = d_cost / d_energy
            # negative deltas (reset/flap): keep the previous derivation
        return self._cost_row(cost_state, fallback)

    def _cost_row(self, cost_state: Any, fallback: str) -> EnergyPrice | None:
        """The cached cost derivation as a price row (``None`` until derivable)."""
        if self._cost_price is None:
            return None
        return EnergyPrice(
            self._cost_price,
            _entity_currency(_state_unit(cost_state), fallback),
            PRICE_SOURCE_COST,
        )


__all__ = [
    "PRICE_SOURCE_COST",
    "PRICE_SOURCE_ENTITY",
    "PRICE_SOURCE_STATIC",
    "EnergyPrice",
    "EnergyPriceResolver",
]
