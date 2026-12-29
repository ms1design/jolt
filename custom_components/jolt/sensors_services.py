"""Inference-service (llm) sensors and their registry sweeps.

The per-server rows ride the SECOND, slow services coordinator — model
counts, loaded models and engine throughput — plus the one-time purge
helpers for retired/renamed registry rows.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.entity_registry import (
    EntityRegistry,
    async_entries_for_config_entry,
)
from homeassistant.helpers.entity_registry import async_get as async_get_entity_registry

from . import get_runtime_data
from .const import DOMAIN
from .economics import PROXY_KIND, ServerRate, TokenEconomics
from .sensors_economy import _UNIT_TOK_PS
from .services_coordinator import ServerKey, ServerRecord, ServicesCoordinator
from .services_entities import (
    LOADED_CAPABLE_KINDS,
    JetsonServicesEntity,
    ServicesSync,
    loaded_model_id,
    sanitize_kind,
)


class LLMServerModelsSensor(JetsonServicesEntity, SensorEntity):
    """Model count of one detected server; the list rides as an attribute.

    State = count, attribute ``models`` = the served list (id +
    per-server details). An authed server without models serves "unknown"
    (``None``), never a frozen zero.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"models"})

    def __init__(
        self,
        coordinator: ServicesCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        record: ServerRecord,
    ) -> None:
        """Bind the per-server entity (unique id includes the port)."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=f"llm_{sanitize_kind(record.kind)}_{record.port}_models",
            kind=record.kind,
            port=record.port,
        )
        self._attr_name = f"llm {record.kind} {record.port} models"

    @property
    def native_value(self) -> int | None:
        """The served model count; ``None`` while authed-and-unknown."""
        record = self.record()
        if record is None or (record.auth_required and not record.models):
            return None
        return len(record.models)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The served model list (attribute row)."""
        record = self.record()
        if record is None:
            return None
        return {"models": [dict(model) for model in record.models]}


class LLMServerLoadedModelSensor(JetsonServicesEntity, SensorEntity):
    """Ⓓ The model currently loaded in one server (loaded row).

    this entity is created ONLY for kinds with real load/unload
    semantics — ollama (``/api/ps``) and triton (repository ``state``);
    see :data:`~.services_entities.LOADED_CAPABLE_KINDS`. vllm (the served
    list IS the loaded list, static) and litellm (proxy, always None) get
    no row — the factory gate keeps the card free of can't-express rows.
    """

    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: ServicesCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        record: ServerRecord,
    ) -> None:
        """Bind the per-server entity (unique id includes the port)."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=f"llm_{sanitize_kind(record.kind)}_{record.port}_loaded_model",
            kind=record.kind,
            port=record.port,
        )
        self._attr_name = f"llm {record.kind} {record.port} loaded model"

    @property
    def native_value(self) -> str | None:
        """The first loaded model id, or ``None`` when nothing is loaded."""
        return loaded_model_id(self.record())


# Per-server lifetime counter unit (the contract's own word).
_UNIT_TOKENS = "tokens"


class _LLMServerPhaseRateSensor(JetsonServicesEntity, SensorEntity):
    """Prefill/decode throughput of one detected ENGINE.

    ``_phase`` selects the ``ServerRate`` leg: ``prompt_tps`` for prefill,
    ``completion_tps`` for decode — ``None`` until a rate resolves (two
    samples, live first sample, reset guard), matching the combined sensor.
    Engine-only: litellm never gets one.
    """

    _attr_icon = "mdi:counter"
    _attr_native_unit_of_measurement = _UNIT_TOK_PS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _metrics_driven = True

    _phase: str = ""

    def __init__(
        self,
        coordinator: ServicesCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        record: ServerRecord,
        economics: TokenEconomics,
    ) -> None:
        """Bind the per-server phase sensor (kind sanitized for the id)."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=(
                f"llm_{sanitize_kind(record.kind)}_{record.port}_"
                f"{self._phase}_tokens_per_second"
            ),
            kind=record.kind,
            port=record.port,
        )
        self._attr_name = (
            f"llm {record.kind} {record.port} {self._phase} tokens per second"
        )
        self._economics = economics

    @property
    def native_value(self) -> float | None:
        rate = self._economics.server_rates.get(self.key)
        if rate is None:
            return None
        if self._phase == "prefill":
            return rate.prompt_tps
        return rate.completion_tps


class LLMServerPrefillTokensPerSecondSensor(_LLMServerPhaseRateSensor):
    """Prefill (prompt) tokens/s of one detected engine."""

    _phase = "prefill"


class LLMServerDecodeTokensPerSecondSensor(_LLMServerPhaseRateSensor):
    """Decode (completion) tokens/s of one detected engine."""

    _phase = "decode"


class _LLMServerTokensTotalSensor(JetsonServicesEntity, SensorEntity):
    """Agent-lifetime token total of one detected ENGINE.

    ``_phase`` selects the ``ServerTotals`` leg: ``prompt`` for prefill,
    ``completion`` for decode. Available from the first valid metrics sample
    (the agent counters are reset-safe lifetime totals), ``None`` when the
    metrics block is absent or a reset-guard sample is rejected. Engine-only:
    litellm never gets one.
    """

    _attr_icon = "mdi:counter"
    _attr_native_unit_of_measurement = _UNIT_TOKENS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 0
    _metrics_driven = True

    _phase: str = ""

    def __init__(
        self,
        coordinator: ServicesCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        record: ServerRecord,
        economics: TokenEconomics,
    ) -> None:
        """Bind the per-server lifetime total sensor (sanitized kind id)."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=(
                f"llm_{sanitize_kind(record.kind)}_{record.port}_{self._phase}_tokens_total"
            ),
            kind=record.kind,
            port=record.port,
        )
        self._attr_name = f"llm {record.kind} {record.port} {self._phase} tokens total"
        self._economics = economics

    @property
    def native_value(self) -> float | None:
        totals = self._economics.server_totals.get(self.key)
        if totals is None:
            return None
        if self._phase == "prefill":
            return totals.prompt
        return totals.completion


class LLMServerPrefillTokensTotalSensor(_LLMServerTokensTotalSensor):
    """Lifetime prompt (prefill) token total of one detected engine."""

    _phase = "prefill"


class LLMServerDecodeTokensTotalSensor(_LLMServerTokensTotalSensor):
    """Lifetime completion (decode) token total of one detected engine."""

    _phase = "decode"


class LLMServerTokensPerSecondSensor(JetsonServicesEntity, SensorEntity):
    """Throughput of one detected ENGINE (frozen contract).

    State = total tok/s from consecutive agent-counter deltas (``None``
    until two samples land, reset-guarded in the economics engine; idle
    renders ``unknown``, never 0). The per-model split rides as
    attributes, each model carrying the blended litellm price when it has
    a local deployment.

    The counters are ENGINE-AGGREGATE — the engine's counters sum every
    client's tokens (continuous batching serves many requests at once),
    so a single server row can legitimately show hundreds of tok/s. The
    ``engine_aggregate`` attribute says so explicitly.

    Each model row carries the lifetime counters (``prompt``/``completion``/
    ``cached`` — the agent's reset-safe lifetime, ``cached`` a subset of
    ``prompt``) in a ``lifetime`` block too, plus the effective CLOUD-leg
    prices the blend uses — ``cloud_cache_usd_per_mtok`` (cache read) and
    ``cloud_cache_creation_usd_per_mtok`` (cache creation), both falling
    back to the input price when undeclared; the name kills any
    local-price ambiguity. ``usd_per_mtok_in`` / ``usd_per_mtok_out`` on
    those rows are the raw declared input / output prices (``None`` when
    absent), while ``usd_per_mtok`` is the actual-ratio blend.
    This sensor is an ENGINE entity only — litellm records produce no
    tps sensor (the proxy stays out of the token accounting — see
    ``_setup_llm_services``).
    """

    _attr_icon = "mdi:counter"
    _attr_native_unit_of_measurement = _UNIT_TOK_PS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _metrics_driven = True
    # Dynamic model/lifetime/cache blob: live attrs feed the card, but it
    # must not be persisted per-tick in the recorder.
    _unrecorded_attributes = frozenset({"models"})

    def __init__(
        self,
        coordinator: ServicesCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        record: ServerRecord,
        economics: TokenEconomics,
    ) -> None:
        """Bind the per-server entity (kind sanitized for the entity id)."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=f"llm_{sanitize_kind(record.kind)}_{record.port}_tokens_per_second",
            kind=record.kind,
            port=record.port,
        )
        self._attr_name = f"llm {record.kind} {record.port} tokens per second"
        self._economics = economics

    def _rate(self) -> ServerRate | None:
        return self._economics.server_rates.get(self.key)

    @property
    def native_value(self) -> float | None:
        rate = self._rate()
        return None if rate is None else rate.total_tps

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        rate = self._rate()
        if rate is None:
            return None
        models: dict[str, Any] = {}
        for name, model in rate.models.items():
            total = model.prompt + model.completion
            if not math.isfinite(total):
                total = sys.float_info.max  # finite-pair overflow guard
            row: dict[str, Any] = {
                "display_name": self._economics.display_name(name),
                "tok_s": model.tok_s,
                "prompt": model.prompt,
                "completion": model.completion,
                # the lifetime counters (cached ⊆ prompt).
                "cached": model.cached,
                "lifetime": {
                    "prompt": model.prompt,
                    "completion": model.completion,
                    "cached": model.cached,
                    "total": total,
                },
            }
            usd = self._economics.model_usd_per_mtok(self.key, name)
            if usd is not None:
                row["usd_per_mtok"] = usd
                cache = self._economics.model_cloud_cache_usd_per_mtok(self.key, name)
                if cache is not None:
                    row["cloud_cache_usd_per_mtok"] = cache
                creation = self._economics.model_cloud_cache_creation_usd_per_mtok(
                    self.key, name
                )
                if creation is not None:
                    row["cloud_cache_creation_usd_per_mtok"] = creation
            models[name] = row
        return {
            "prompt_tps": rate.prompt_tps,
            "completion_tps": rate.completion_tps,
            "engine_aggregate": True,
            "models": models,
        }


#: Engine-only throughput/lifetime suffixes (litellm creates none of them).
#: More-specific tails precede ``tokens_per_second`` because the phase tails
#: end with ``_tokens_per_second``.
_ENGINE_ONLY_TAILS = (
    "prefill_tokens_per_second",
    "decode_tokens_per_second",
    "prefill_tokens_total",
    "decode_tokens_total",
    "tokens_per_second",
)

#: Row suffixes carried by the server-scoped llm unique ids, in match order.
_LLM_ROW_TAILS = (*_ENGINE_ONLY_TAILS, "loaded_model", "models")
_LLM_MARKER = "-llm_"


def _parse_llm_unique_id_parts(
    unique_id: str,
) -> tuple[str, str, int, str] | None:
    """Parse ``(raw kind, canonical kind, port, row)`` from an llm unique_id.

    Unique-id shape: ``<device_id>-llm_<kind>_<port>[_<row>]``. The canonical
    kind is the :func:`sanitize_kind` form used in the current ids; a raw
    kind differing from it is a legacy pre-sanitization row.
    """
    marker = unique_id.rfind(_LLM_MARKER)
    if marker < 0:
        return None
    rest = unique_id[marker + len(_LLM_MARKER) :]
    row = ""
    for candidate in _LLM_ROW_TAILS:
        tail = f"_{candidate}"
        if rest.endswith(tail):
            rest = rest[: -len(tail)]
            row = candidate
            break
    raw_kind, separator, port_raw = rest.rpartition("_")
    if not separator or not raw_kind or not port_raw.isdigit():
        return None
    return raw_kind, sanitize_kind(raw_kind), int(port_raw), row


def _parse_llm_unique_id(unique_id: str) -> tuple[str, int, str] | None:
    """Parse ``(sanitized kind, port, row)`` from an llm entity unique_id.

    The kind is normalized with :func:`sanitize_kind` so registry parsing
    and the runtime ``(kind, port)`` keys compare on the same form — kinds
    with uppercase or punctuation never churn. Legacy port-less ids return
    ``None`` (left untouched).
    """
    parts = _parse_llm_unique_id_parts(unique_id)
    if parts is None:
        return None
    _raw_kind, canonical_kind, port, row = parts
    return canonical_kind, port, row


def _purge_litellm_tps(registry: EntityRegistry, entry_id: str) -> None:
    """migration: remove the retired litellm engine-row registry entries.

    litellm left the token accounting AND the card — the platform stopped
    creating the engine-only throughput/lifetime rows (``tokens_per_second``
    plus the prefill/decode rate and total suffixes). The sweep makes the
    removal deterministic on the next setup (the platform's orphan-removal
    alone is not guaranteed here); the rest of the litellm metadata surface
    (connectivity binary, models sensor) stays.
    """
    proxy_kind = sanitize_kind(PROXY_KIND)
    for entry in async_entries_for_config_entry(registry, entry_id):
        if (
            entry.domain != "sensor"
            or entry.entity_id is None
            or not _is_litellm_tps_unique_id(entry.unique_id or "", proxy_kind)
        ):
            continue
        registry.async_remove(entry.entity_id)


def _is_litellm_tps_unique_id(unique_id: str, proxy_kind: str) -> bool:
    """True for ported and legacy port-less litellm engine-row ids."""
    parsed = _parse_llm_unique_id(unique_id)
    if parsed is not None:
        return parsed[0] == proxy_kind and parsed[2] in _ENGINE_ONLY_TAILS
    marker = unique_id.rfind(_LLM_MARKER)
    if marker < 0:
        return False
    rest = unique_id[marker + len(_LLM_MARKER) :]
    for candidate in _ENGINE_ONLY_TAILS:
        tail = f"_{candidate}"
        if rest.endswith(tail):
            return sanitize_kind(rest[: -len(tail)]) == proxy_kind
    return False


_LEGACY_OWNED_SUFFIX = "-token_cost_owned"


def _purge_retired_loaded_models(registry: EntityRegistry, entry_id: str) -> None:
    """migration: remove the retired non-capable loaded_model rows.

    The loaded-model entity now exists ONLY for kinds with real load/unload
    semantics (``LOADED_CAPABLE_KINDS``); existing stacks still carry
    ``…_loaded_model`` rows for vllm/litellm (and any earlier kind). The
    sweep removes exactly those — own-suffix-only (``_loaded_model``),
    sensor domain, idempotent. Capable kinds' rows are never touched.
    """
    for entry in async_entries_for_config_entry(registry, entry_id):
        if entry.domain != "sensor" or entry.entity_id is None:
            continue
        parsed = _parse_llm_unique_id(entry.unique_id or "")
        if parsed is None or parsed[2] != "loaded_model":
            continue
        kind, _port, _row = parsed
        if kind not in LOADED_CAPABLE_KINDS:
            registry.async_remove(entry.entity_id)


def _purge_owned_rename(
    hass: HomeAssistant, registry: EntityRegistry, entry_id: str
) -> None:
    """Migration: retire the renamed cost entities.

    ``token_cost_owned`` became ``token_cost_local`` — the platform creates
    the new entity now; this one-time sweep removes the legacy registry row
    so the card does not show a stale duplicate. Runs AFTER the new entity
    exists (the sync already added it this cycle).

    Carry-over (the reason this is more than a delete): the accumulator
    entities (``token_savings_total``/``token_spend_total``) keep their
    suffixes, so ``_restore_economics`` still finds them and the rename
    can never zero them — structurally, and proven by the reload test. The
    legacy state itself is a DERIVED price (display currency per 1M
    tokens), not an accumulated total: the new entity recomputes it from
    the restored engine, so the sweep READS the old state (best effort —
    garbage or absent ⇒ simply skipped) and drops it instead of copying it
    into the totals, where a rate-as-total would silently corrupt them.
    """
    for entry in async_entries_for_config_entry(registry, entry_id):
        unique_id = entry.unique_id or ""
        if (
            entry.domain != "sensor"
            or entry.entity_id is None
            or not unique_id.endswith(_LEGACY_OWNED_SUFFIX)
        ):
            continue
        previous = hass.states.get(entry.entity_id)
        if previous is not None:
            try:
                float(previous.state)  # numeric: recomputed by the new entity
            except TypeError, ValueError:
                pass  # garbage ⇒ skip (nothing honest to carry)
        registry.async_remove(entry.entity_id)


def _llm_key_from_unique_id(unique_id: str, device_id: str) -> ServerKey | None:
    """Parse the sanitized ``(kind, port)`` identity from an llm unique_id.

    Plex: ``<device_id>-llm_<sanitized_kind>_<port>[_<row>]`` — ported rows
    only. Legacy port-less ids return ``None`` (left untouched; the card's
    legacy fallback still reads them).
    """
    prefix = f"{device_id}-llm_"
    if not unique_id.startswith(prefix):
        return None
    parsed = _parse_llm_unique_id(unique_id)
    if parsed is None:
        return None
    kind, port, _row = parsed
    return kind, port


def _purge_stale_llm_entities(
    registry: EntityRegistry,
    entry_id: str,
    device_id: str,
    servers: Iterable[ServerRecord],
) -> None:
    """Drop the entry's llm registry rows for servers absent from the scan.

    A services-scan change (options change, engine kind re-classification)
    leaves the platform's previously created entities behind: the runtime
    grace tracker only removes keys it has seen. This sweep removes every
    ported llm row whose sanitized ``(kind, port)`` is not in the current
    snapshot. Callers skip it while the snapshot is unavailable.
    """
    current = {(sanitize_kind(server.kind), server.port) for server in servers}
    prefix = f"{device_id}-llm_"
    for entry in async_entries_for_config_entry(registry, entry_id):
        unique_id = entry.unique_id or ""
        if not unique_id.startswith(prefix):
            continue
        parts = _parse_llm_unique_id_parts(unique_id)
        if parts is None:
            continue
        raw_kind, canonical_kind, port, _row = parts
        # Remove rows absent from the snapshot AND non-canonical legacy
        # raw-kind rows: the platform now recreates entities under the
        # sanitized unique id, so keeping the old row leaves an orphan.
        if (canonical_kind, port) in current and raw_kind == canonical_kind:
            continue
        if entry.entity_id is not None:
            registry.async_remove(entry.entity_id)


_LLM_SWEEPS_KEY = "llm_registry_sweeps"


class LLMRegistrySweep:
    """Shared llm registry sweeps driven by the services coordinator.

    One instance per config entry, shared by every platform that sets up
    llm entities: the one-time migrations run at start and the stale-row
    sweep runs when the first real snapshot becomes available (a failed
    first scan still sweeps once the coordinator recovers).
    """

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: ServicesCoordinator,
        *,
        entry_id: str,
        device_id: str,
    ) -> None:
        self._hass = hass
        self._coordinator = coordinator
        self._entry_id = entry_id
        self._device_id = device_id
        self._unsub: Callable[[], None] | None = None
        self._swept = False

    def start(self) -> None:
        registry = async_get_entity_registry(self._hass)
        _purge_litellm_tps(registry, self._entry_id)
        _purge_retired_loaded_models(registry, self._entry_id)
        self._unsub = self._coordinator.async_add_listener(self._on_snapshot)
        self._on_snapshot()

    def stop(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    @callback
    def _on_snapshot(self) -> None:
        snapshot = self._coordinator.data
        if snapshot is None or not snapshot.scan_completed:
            self._swept = False
            return
        if self._swept:
            return
        self._swept = True
        registry = async_get_entity_registry(self._hass)
        _purge_stale_llm_entities(
            registry, self._entry_id, self._device_id, snapshot.servers
        )


def start_llm_registry_sweep(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    coordinator: ServicesCoordinator,
    device_id: str,
) -> None:
    """Start (once per entry) the shared llm registry sweep listener."""
    store: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    sweeps = store.get(_LLM_SWEEPS_KEY)
    if not isinstance(sweeps, dict):
        sweeps = {}
        store[_LLM_SWEEPS_KEY] = sweeps
    if entry.entry_id in sweeps:
        return
    sweep = LLMRegistrySweep(
        hass, coordinator, entry_id=entry.entry_id, device_id=device_id
    )
    sweeps[entry.entry_id] = sweep
    sweep.start()

    def _cleanup() -> None:
        sweep.stop()
        sweeps.pop(entry.entry_id, None)

    entry.async_on_unload(_cleanup)


def _setup_llm_services(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Wiring: keep the llm sensors in sync with the services scan.

    The throughput/phase-rate/lifetime-total sensors are ENGINE entities
    only — litellm records produce none of them (the proxy stays out of the
    token accounting; the connectivity binary + models sensor keep it pure
    metadata).
    """
    runtime = get_runtime_data(entry)
    coordinator = runtime.services
    if coordinator is None:
        return
    economics = runtime.economics
    start_llm_registry_sweep(
        hass, entry, coordinator=coordinator, device_id=runtime.device_id
    )

    def factory(record: ServerRecord) -> list[SensorEntity]:
        """Count + loaded-model sensor per server; throughput for engines.

        the loaded-model row exists ONLY for the kinds whose
        payload carries real load/unload state (``LOADED_CAPABLE_KINDS`` —
        ollama/triton); vllm/litellm records keep the models row only.
        """
        kind = sanitize_kind(record.kind)
        entities: list[SensorEntity] = [
            LLMServerModelsSensor(
                coordinator,
                device_id=runtime.device_id,
                identity=runtime.identity,
                record=record,
            ),
        ]
        if kind in LOADED_CAPABLE_KINDS:
            entities.append(
                LLMServerLoadedModelSensor(
                    coordinator,
                    device_id=runtime.device_id,
                    identity=runtime.identity,
                    record=record,
                )
            )
        if economics is not None and kind != sanitize_kind(PROXY_KIND):
            for sensor_cls in (
                LLMServerTokensPerSecondSensor,
                LLMServerPrefillTokensPerSecondSensor,
                LLMServerDecodeTokensPerSecondSensor,
                LLMServerPrefillTokensTotalSensor,
                LLMServerDecodeTokensTotalSensor,
            ):
                entities.append(
                    sensor_cls(
                        coordinator,
                        device_id=runtime.device_id,
                        identity=runtime.identity,
                        record=record,
                        economics=economics,
                    )
                )
        return entities

    sync = ServicesSync(
        hass,
        coordinator,
        async_add_entities,
        factory,
        device_id=runtime.device_id,
        identity=runtime.identity,
    )
    sync.start()
    entry.async_on_unload(sync.stop)
