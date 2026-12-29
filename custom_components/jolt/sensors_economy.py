"""Token-economics sensors: energy, J/token and the money row family.

Money sensors gate on the cost-tracking toggle — ``None`` (never a fake
zero) while it is off or the price source is unset.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util.unit_conversion import EnergyConverter

from .coordinator import JetsonCoordinator
from .economics import TokenEconomics
from .sensor_base import JetsonSensor

# Token-economics units (the contract's own words); the money units are
# DYNAMIC — the currency is the Energy panel's display
# currency (engine.currency), so the rate/cumulative sensors build their
# units from it (the contract's entity names/suffixes stay frozen).
_UNIT_JPT = "J/token"  # joules per token
_UNIT_TOK_PS = "tok/s"  # per-server throughput


class _EconomicsRestoreData(ExtraStoredData):
    """Serializable extra restore payload for one cumulative sensor."""

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = dict(data)

    def as_dict(self) -> dict[str, Any]:
        return dict(self._data)


def _finite_float(value: Any) -> float | None:
    """Parse a state/restore value to a finite float, else ``None``."""
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            number = float(value)
        elif isinstance(value, str):
            stripped = value.strip()
            if not stripped or stripped in ("unknown", "unavailable"):
                return None
            number = float(stripped)
        else:
            return None
    except OverflowError, TypeError, ValueError:
        return None
    return number if math.isfinite(number) else None


class _EconomicsSensor(JetsonSensor):
    """Base of the device-scoped economics sensors: reads the entry's
    :class:`~.economics.TokenEconomics` engine (fed by both coordinators).

       Money sensors gate on the cost-tracking toggle — ``None`` (never a
       fake zero) while it is off or the price source is unset.
    """

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        economics: TokenEconomics,
    ) -> None:
        """Bind to the telemetry coordinator + the shared economics engine."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._economics = economics

    async def async_added_to_hass(self) -> None:
        """Also listen on the dedicated economics notification channel."""
        await super().async_added_to_hass()
        add_listener = getattr(self.coordinator, "async_add_economics_listener", None)
        if callable(add_listener):
            self.async_on_remove(add_listener(self._handle_coordinator_update))

    @property
    def _cost_enabled(self) -> bool:
        return self._economics.cost_tracking

    @property
    def available(self) -> bool:
        """Coordinator availability ONLY — a ``None`` value renders
        ``unknown``, never "unavailable" spam.

        The contract: no key / no metrics / tracking off are all
        "not yet known" states, not availability failures (the base
        ``JetsonSensor`` rule ties unavailable to a missing READING; here
        the reading itself is legitimately optional).
        """
        return self.coordinator.available


class _CumulativeSensor(_EconomicsSensor, RestoreEntity):
    """Cumulative economics sensor backed by HA restore storage.

    The displayed state gates on cost tracking / pricing resolution, so
    the raw accumulators (and the per-model ledger) ride
    ``extra_restore_state_data`` — HA persists them via ``RestoreEntity``
    even while the state is ``unknown``. On add, the entity-owned restore
    feeds the payload into :meth:`TokenEconomics.restore` unless setup-time
    restore already ran (baseline ordering ahead of the first tick).
    """

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._economics.restored_from_storage:
            return
        extra = await self.async_get_last_extra_data()
        data: dict[str, Any] = {}
        if extra is not None:
            raw = extra.as_dict()
            if isinstance(raw, Mapping):
                data = dict(raw)
        if not data:
            state = await self.async_get_last_state()
            if state is None:
                return
            data = self._restore_data_from_state(state)
        if not data:
            return
        savings = data.get("model_saved")
        local = data.get("model_local")
        cloud = data.get("model_cloud")
        self._economics.restore(
            energy_kwh=_finite_float(data.get("energy_kwh")),
            inference_kwh=_finite_float(data.get("inference_kwh")),
            idle_kwh=_finite_float(data.get("idle_kwh")),
            spend_total=_finite_float(data.get("spend_total")),
            savings_total=_finite_float(data.get("savings_total")),
            model_saved=savings if isinstance(savings, Mapping) else None,
            model_local=local if isinstance(local, Mapping) else None,
            model_cloud=cloud if isinstance(cloud, Mapping) else None,
        )

    def _restore_data_from_state(self, state: State) -> dict[str, Any]:
        """State-based fallback (pre-extra-data blobs)."""
        return {}


class EnergySensor(_CumulativeSensor):
    """Cumulative energy in kWh, right-endpoint integrated from the power total
    (latest W sample × elapsed interval).

    ``total_increasing`` + ``RestoreEntity`` extra-data persistence —
    statistics/utility_meter friendly by construction: the value only ever
    grows within a run.
    """

    _attr_translation_key = "energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _state_quantum = 0.0001
    _attr_icon = "mdi:lightning-bolt"
    _attr_suggested_display_precision = 4
    # Live split attributes for the card — kept out of the stored recorder
    # attribute blob (the raw accumulators persist via extra restore data).
    _unrecorded_attributes = frozenset({"inference_kwh", "idle_kwh"})

    @property
    def native_value(self) -> float:
        return self._economics.energy_kwh

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        economics = self._economics
        return {
            "inference_kwh": self._stabilize_attribute(
                "inference_kwh",
                economics.inference_kwh,
                quantum=self._state_quantum,
            ),
            "idle_kwh": self._stabilize_attribute(
                "idle_kwh",
                economics.idle_kwh,
                quantum=self._state_quantum,
            ),
        }

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        state = self._economics.persisted_state()
        return _EconomicsRestoreData(
            {
                "energy_kwh": state["energy_kwh"],
                "inference_kwh": state["inference_kwh"],
                "idle_kwh": state["idle_kwh"],
            }
        )

    def _restore_data_from_state(self, state: State) -> dict[str, Any]:
        data: dict[str, Any] = {}
        value = _finite_float(state.state)
        if value is not None:
            data["energy_kwh"] = value
        for key in ("inference_kwh", "idle_kwh"):
            attr = _finite_float(state.attributes.get(key))
            if attr is not None:
                data[key] = attr
        return data


class JoulesPerTokenSensor(_EconomicsSensor):
    """J/token = W / local tok/s; ``None`` while no tokens flow.

    Idle semantics: the ``unknown`` rendering STAYS — a 0 would lie in
    statistics (an idle device did not serve tokens at zero cost; the
    watts riding are idle watts, not inference).

    This is a raw PHYSICS indicator only — an instant rail snapshot over
    a windowed rate. It is NOT the cost basis (mixing an instant W
    snapshot with a rate window swings the derived price by orders of
    magnitude); the local price lives on ``token_cost_local`` as a
    windowed marginal.
    """

    _attr_translation_key = "joules_per_token"
    _attr_native_unit_of_measurement = _UNIT_JPT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:flash"
    _attr_suggested_display_precision = 3
    _state_quantum = 0.001

    @property
    def native_value(self) -> float | None:
        return self._economics.joules_per_token


class _MoneySensor(_EconomicsSensor):
    """Base of the money sensors: DYNAMIC display-currency units.

    The unit is built from the engine's currency (the Energy panel's
    display currency, contract-default USD): rate sensors render
    ``{CURRENCY}/1M tokens``, cumulative sensors override
    ``_money_unit_suffix`` to the bare code. Entity names/suffixes stay
    frozen — only the unit follows the panel.
    """

    _money_unit_suffix = "/1M tokens"

    @property
    def native_unit_of_measurement(self) -> str | None:
        return f"{self._economics.currency}{self._money_unit_suffix}"


class TokenCostLocalSensor(_MoneySensor):
    """Energy-derived cloud-equivalent price, in the display currency.

    "Local" is what the card and the docs call the energy-derived leg
    everywhere — the cost the device OWNS to run.

    The state is the WINDOWED MARGINAL — Δspend/Δtokens paired over the
    same feed span (pairing an instant W snapshot with a rate window
    would mix timescales). Between pairings the state is honestly
    ``unknown`` (idle, or nothing accrued yet — 0 would claim free
    tokens). The attrs carry the audit trail: the pairing basis
    (``window_tokens``), the lifetime-converged marginal
    (``local_lifetime``) and the decode-only capacity lens
    (``local_decode_window``/``local_decode_lifetime`` — labeled, never
    summed into parity/savings).
    """

    _attr_translation_key = "token_cost_local"
    _attr_icon = "mdi:cash"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _state_quantum = 0.001
    # Pairing-window audit attrs move while accrual ticks; keep them live for
    # the card but out of the stored recorder attribute blob.
    _unrecorded_attributes = frozenset(
        {
            "local_window",
            "local_lifetime",
            "local_decode_window",
            "local_decode_lifetime",
            "window_tokens",
        }
    )

    @property
    def native_value(self) -> float | None:
        if not self._cost_enabled:
            return None
        return self._economics.local_per_mtok

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        economics = self._economics
        return {
            "price_per_kwh": economics.price_per_kwh,
            "price_source": economics.price_source,
            "currency": economics.currency,
            # The windowed-marginal audit trail (attrs only —
            # the card renders the state; these are inert there).
            # Live `w`/`tok_s` are intentionally absent: they change every
            # tick and would mint a recorder row while the state is idle.
            "local_window": economics.local_window,
            "local_lifetime": economics.local_lifetime,
            "local_decode_window": economics.local_decode_window,
            "local_decode_lifetime": economics.local_decode_lifetime,
            "window_tokens": economics.window_tokens,
        }


class TokenCostCloudSensor(_MoneySensor):
    """LiteLLM-price blend weighted by the ACTUAL prompt/completion ratio,
    converted into the display currency (``None`` without FX).

    ``None`` without an admin key / detected proxy / token counts / FX —
    while cost tracking is on, the per-deployment rows (RAW USD) ride as
    the ``per_model`` attribute either way, next to the FX row that
    converts them; with tracking off both state and attributes are gated
    (``{}``). Each row also carries the model's cached-token count and the
    effective CLOUD-leg prices the blend uses (``cloud_cache_usd_per_mtok``
    for cache reads, ``cloud_cache_creation_usd_per_mtok`` for cache
    creation — both fall back to the input price when undeclared; zero
    local-price ambiguity). ``usd_per_mtok_in`` / ``usd_per_mtok_out`` stay
    the RAW declared input / output prices (``None`` when absent), while
    ``usd_per_mtok`` is the per-model actual-ratio blend.
    Idle renders ``unknown``, never 0 (a 0 would lie in statistics).
    """

    _attr_translation_key = "token_cost_cloud"
    _attr_icon = "mdi:cash-multiple"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _state_quantum = 0.001
    _unrecorded_attributes = frozenset({"per_model"})

    @property
    def native_value(self) -> float | None:
        if not self._cost_enabled:
            return None
        return self._economics.cloud_per_mtok

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if not self._cost_enabled:
            return {}  # money surfaces gate on the toggle
        economics = self._economics
        return {
            "per_model": {
                name: {
                    "display_name": row.display_name or name,
                    "local": row.local,
                    "usd_per_mtok_in": row.usd_per_mtok_in,
                    "usd_per_mtok_out": row.usd_per_mtok_out,
                    "usd_per_mtok": row.usd_per_mtok,
                    "cached": row.cached,
                    "cloud_cache_usd_per_mtok": row.cloud_cache_usd_per_mtok,
                    "cloud_cache_creation_usd_per_mtok": (
                        row.cloud_cache_creation_usd_per_mtok
                    ),
                }
                for name, row in economics.cloud_per_model.items()
            },
            "fx_rate": economics.fx_rate,
            "fx_source": economics.fx_source,
            "fx_updated": economics.fx_updated,
        }


class TokenSavingsRateSensor(_MoneySensor):
    """Display currency per 1M tokens saved (cloud − local); ``None`` until
    both sides resolve."""

    _attr_translation_key = "token_savings_rate"
    _attr_icon = "mdi:trending-up"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _state_quantum = 0.001

    @property
    def native_value(self) -> float | None:
        if not self._cost_enabled:
            return None
        return self._economics.savings_rate


class TokenSavingsTotalSensor(_CumulativeSensor, _MoneySensor):
    """Display-currency cumulative saved (completion-accounted accrual);
    ``RestoreEntity`` extra-data persistent.

    The ``per_model`` attribute rows carry each model's completion-accounted
    totals — ``tokens`` (lifetime completed tokens), ``saved_total``,
    ``local_total`` and ``cloud_total`` — accrued on paired completion windows
    and persisted via ``extra_restore_state_data`` (old restore blobs lacking
    the new maps forward-degrade with empty maps). ``saved_total`` is
    ``None`` (honest unknown) while either side cannot resolve. Idle renders
    ``unknown``, never 0 (a 0 would lie in statistics).
    """

    _attr_translation_key = "token_savings_total"
    _attr_icon = "mdi:piggy-bank"
    _money_unit_suffix = ""
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 4
    _state_quantum = 0.0001
    _unrecorded_attributes = frozenset({"per_model"})

    @property
    def native_value(self) -> float | None:
        if not self._cost_enabled:
            return None  # never a fake zero — unknown while tracking is off
        return self._economics.savings_total

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        economics = self._economics
        return {
            "per_model": {
                name: {
                    **row,
                    "display_name": economics.display_name(name),
                }
                for name, row in economics.per_model_savings().items()
            },
            "local_total": economics.local_total,
            "cloud_total": economics.cloud_total,
        }

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        state = self._economics.persisted_state()
        return _EconomicsRestoreData(
            {
                "savings_total": state["savings_total"],
                "model_saved": state["model_saved"],
                "model_local": state["model_local"],
                "model_cloud": state["model_cloud"],
            }
        )

    def _restore_data_from_state(self, state: State) -> dict[str, Any]:
        data: dict[str, Any] = {}
        value = _finite_float(state.state)
        if value is not None:
            data["savings_total"] = value
        per_model = state.attributes.get("per_model")
        if isinstance(per_model, Mapping):
            model_saved: dict[str, float] = {}
            model_local: dict[str, float] = {}
            model_cloud: dict[str, float] = {}
            for name, row in per_model.items():
                if not isinstance(name, str) or not isinstance(row, Mapping):
                    continue
                saved = _finite_float(row.get("saved_total"))
                if saved is not None:
                    model_saved[name] = saved
                local = _finite_float(row.get("local_total"))
                if local is not None:
                    model_local[name] = local
                cloud = _finite_float(row.get("cloud_total"))
                if cloud is not None:
                    model_cloud[name] = cloud
            if model_saved:
                data["model_saved"] = model_saved
            if model_local:
                data["model_local"] = model_local
            if model_cloud:
                data["model_cloud"] = model_cloud
        return data


class TokenSpendTotalSensor(_CumulativeSensor, _MoneySensor):
    """Display-currency cumulative energy spend attributed to inference;
    ``RestoreEntity`` extra-data persistent.

    Token-marginal default: the device's onboard energy only counts while
    token flow is attributed to the current services window — steady-state
    idle energy is excluded (raw split on ``energy``'s ``inference_kwh`` /
    ``idle_kwh`` attributes; full-cost-including-idle lives on
    ``total_energy_cost``).
    """

    _attr_translation_key = "token_spend_total"
    _attr_icon = "mdi:wallet"
    _money_unit_suffix = ""
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 4
    _state_quantum = 0.0001

    @property
    def native_value(self) -> float | None:
        if not self._cost_enabled:
            return None  # never a fake zero — unknown while tracking is off
        return self._economics.spend_total

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        state = self._economics.persisted_state()
        return _EconomicsRestoreData({"spend_total": state["spend_total"]})

    def _restore_data_from_state(self, state: State) -> dict[str, Any]:
        value = _finite_float(state.state)
        if value is None:
            return {}
        return {"spend_total": value}


def _external_energy_kwh(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Read an external energy meter entity as kWh (``None`` when unreadable)."""
    if not entity_id:
        return None
    state = hass.states.get(entity_id)
    if state is None:
        return None
    value = _finite_float(state.state)
    if value is None:
        return None
    unit = state.attributes.get("unit_of_measurement")
    if not isinstance(unit, str) or unit not in EnergyConverter.VALID_UNITS:
        return None
    try:
        converted = float(EnergyConverter.convert(value, unit, "kWh"))
    except HomeAssistantError, OverflowError, TypeError, ValueError:
        return None
    return converted if math.isfinite(converted) else None


class _ExternalMeterBase(_EconomicsSensor):
    """Economics sensor bound to an optional external meter entity."""

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        economics: TokenEconomics,
        external_entity: str | None,
    ) -> None:
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
            economics=economics,
        )
        self._external_entity = external_entity

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._external_entity:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    [self._external_entity],
                    self._handle_external_meter_update,
                )
            )

    @callback
    def _handle_external_meter_update(
        self, _event: Event[EventStateChangedData]
    ) -> None:
        self.async_write_ha_state()


class ExternalEnergySensor(_ExternalMeterBase):
    """External energy meter total usage in kWh (mirrored, unit-normalized).

    Exists only while the per-device ``external_energy_entity`` option names
    a sensor; the meter owns the total-usage reading (a socket with a power
    monitor typically reports cumulative energy). The source entity is named
    in the ``source_entity`` attribute.
    """

    _attr_translation_key = "external_energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _state_quantum = 0.0001
    _attr_icon = "mdi:meter-electric"
    _attr_suggested_display_precision = 4

    @property
    def native_value(self) -> float | None:
        return _external_energy_kwh(self.hass, self._external_entity)

    def _external_source_unit(self) -> str | None:
        if not self._external_entity:
            return None
        state = self.hass.states.get(self._external_entity)
        if state is None:
            return None
        unit = state.attributes.get("unit_of_measurement")
        return unit if isinstance(unit, str) and unit else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attributes: dict[str, Any] = {}
        if self._external_entity:
            attributes["source_entity"] = self._external_entity
        unit = self._external_source_unit()
        if unit is not None:
            attributes["source_unit"] = unit
        return attributes


class TotalEnergyCostSensor(_ExternalMeterBase):
    """Full energy cost at the current tariff, including idle energy.

    Optional "full cost including idle" view — NOT the token-marginal local
    cost (``token_cost_local`` / ``token_spend_total`` stay marginal). With
    an external meter configured the meter's total usage is the energy
    basis (``cost_basis: external_meter``); otherwise the onboard module/GPU
    energy integral is used (``cost_basis: onboard_power``). Unknown while
    cost tracking is off, no tariff resolves, or a configured meter is
    unreadable.
    """

    _attr_translation_key = "total_energy_cost"
    _attr_icon = "mdi:receipt-text"
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 4
    _state_quantum = 0.0001
    _unrecorded_attributes = frozenset({"energy_kwh"})

    @property
    def native_unit_of_measurement(self) -> str | None:
        return self._economics.currency

    def _energy_basis_kwh(self) -> float | None:
        if self._external_entity:
            return _external_energy_kwh(self.hass, self._external_entity)
        return self._economics.energy_kwh

    @property
    def native_value(self) -> float | None:
        return self._economics.energy_cost(self._energy_basis_kwh())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attributes: dict[str, Any] = {
            "cost_basis": (
                "external_meter" if self._external_entity else "onboard_power"
            )
        }
        if self._external_entity:
            attributes["source_entity"] = self._external_entity
        kwh = self._energy_basis_kwh()
        if kwh is not None:
            attributes["energy_kwh"] = self._stabilize_attribute(
                "energy_kwh", kwh, quantum=self._state_quantum
            )
        return attributes
