"""The Jetson integration — one config entry per Jetson / DGX Spark agent."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from time import monotonic
from typing import Any, Final

import aiohttp
from homeassistant.components.energy.data import EnergyManager
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity import Undefined
from homeassistant.helpers.restore_state import async_get as async_get_restore_state

from .api import (
    AgentHttpError,
    AgentPayloadError,
    JetsonApi,
    create_agent_session,
    resolve_request_timeout,
)
from .card_frontend import (
    async_add_card_module,
    async_register_card_static,
    async_remove_card_module_if_last,
)
from .cluster import ClusterHub
from .const import (
    CONF_COST_TRACKING_ENABLED,
    CONF_DEVICE_ID,
    CONF_FX_ENTITY,
    CONF_FX_RATE,
    CONF_LOG_LEVEL,
    CONF_SERVICES_EXTRA_PORTS,
    CONF_SERVICES_SCAN_ENABLED,
    DEFAULT_COST_TRACKING_ENABLED,
    DOMAIN,
    IDENTITY_ENDPOINT,
    ISSUE_ENERGY_PRICE,
    LOG_LEVEL_CHOICES,
    SERVICES_ENDPOINT,
)
from .coordinator import JetsonCoordinator, resolve_interval
from .economics import TokenEconomics
from .energy_prefs import EnergyPrice, EnergyPriceResolver
from .entity import build_device_info
from .fx import FxRate, FxResolver
from .images import async_register_image_routes
from .litellm import fetch_model_info
from .litellm_settings import EffectiveLitellm, LitellmSettings, effective_for_entry
from .sensors_extract import clear_extract_cache
from .services_coordinator import (
    ServicesCoordinator,
    ServicesSnapshot,
    find_record_by_kind,
    parse_extra_ports,
    parse_services_payload,
    resolve_metrics_interval,
    resolve_services_interval,
)
from .transport import create_transport

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    # Control platforms — setup + symmetric unload.
    Platform.SWITCH,
    Platform.SELECT,
    Platform.FAN,
    Platform.BUTTON,
    Platform.NUMBER,
    # The agent self-update entity — update.<device>_agent.
    Platform.UPDATE,
]

_LOGGER = logging.getLogger(__name__)

_INTEGRATION_LOGGER_NAME: Final = "custom_components.jolt"
_LOG_LEVELS: Final[dict[str, int]] = {
    name: logging.getLevelName(name.upper()) for name in LOG_LEVEL_CHOICES
}
_LOG_LEVELS_KEY: Final = "_log_levels"
_LOG_LEVEL_BASELINE_KEY: Final = "_log_level_baseline"
_UNSET: Final = object()


def resolve_log_level(options: Mapping[str, Any]) -> int | None:
    """Resolve the integration logger level from an explicitly stored option.

    Absent or unrecognized values keep Home Assistant's own logger
    configuration untouched (the options form only admits known choices).
    """
    raw = options.get(CONF_LOG_LEVEL)
    if not isinstance(raw, str):
        return None
    return _LOG_LEVELS.get(raw.strip().lower())


def _sync_integration_log_level(hass: HomeAssistant) -> None:
    """Apply the most-verbose loaded-entry level; restore baseline when none.

    ``custom_components.jolt`` is a process-global logger while the option is
    stored per config entry: the effective level is the lowest (most verbose)
    explicit level across loaded entries, and removing the last override
    restores whatever level Home Assistant had before the integration touched
    it.
    """
    store: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    levels = store.get(_LOG_LEVELS_KEY)
    if not isinstance(levels, dict):
        levels = {}
    logger = logging.getLogger(_INTEGRATION_LOGGER_NAME)
    if levels:
        if _LOG_LEVEL_BASELINE_KEY not in store:
            store[_LOG_LEVEL_BASELINE_KEY] = logger.level
        logger.setLevel(min(levels.values()))
        return
    baseline = store.pop(_LOG_LEVEL_BASELINE_KEY, _UNSET)
    if baseline is not _UNSET:
        logger.setLevel(baseline)


def apply_log_level(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Record this entry's explicit log level and recompute the logger level."""
    store: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    levels = store.get(_LOG_LEVELS_KEY)
    if not isinstance(levels, dict):
        levels = {}
        store[_LOG_LEVELS_KEY] = levels
    level = resolve_log_level(entry.options)
    if level is None:
        levels.pop(entry.entry_id, None)
    else:
        levels[entry.entry_id] = level
    _sync_integration_log_level(hass)


def release_log_level(hass: HomeAssistant, entry_id: str) -> None:
    """Drop an unloaded entry's override and restore/recompute the level."""
    store: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    levels = store.get(_LOG_LEVELS_KEY)
    if isinstance(levels, dict):
        levels.pop(entry_id, None)
    _sync_integration_log_level(hass)


@dataclass(slots=True)
class JetsonRuntimeData:
    """Runtime state for one config entry."""

    session: aiohttp.ClientSession
    host: str
    port: int
    token: str
    device_id: str
    request_timeout: aiohttp.ClientTimeout
    coordinator: JetsonCoordinator
    # Live identity mapping (GET /api/v1/identity at setup, refreshed and
    # mutated in place on notices/hello) feeding the device registry and live
    # readers; empty dict when the setup fetch failed (degrade, never block).
    identity: dict[str, Any]
    # The second, slow services coordinator — set during
    # setup, before the platforms forward; ``None`` only mid-setup.
    services: ServicesCoordinator | None = None
    # the derived token-economics state fed by BOTH coordinators
    # (energy/spend/savings accumulators + per-server rates + litellm
    # pricing); ``None`` only mid-setup.
    economics: TokenEconomics | None = None
    # the energy-panel price resolver + its manager (async
    # singleton; ``None`` when the prefs storage could not load) and the
    # USD→display FX chain. Both are set during setup.
    price_resolver: EnergyPriceResolver | None = None
    energy_manager: EnergyManager | None = None
    fx_resolver: FxResolver | None = None
    # the resolved LiteLLM connection row (global store or this
    # entry's device fields — see ``litellm_settings``). Set during setup;
    # an options change reloads the entry and re-resolves.
    litellm: EffectiveLitellm | None = None


def get_runtime_data(entry: ConfigEntry) -> JetsonRuntimeData:
    """Return the runtime data of a loaded entry."""
    runtime_data: JetsonRuntimeData = entry.runtime_data
    return runtime_data


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Domain-level setup: serve the device hero images and card bundle.

    ``/jolt/images/<name>.png`` — the integration-served copy of the
    device renders (assets ship with the package; the matcher mirrors the
    frontend's ``device-images.ts`` semantics — see ``images.py``). The
    config-entry flow drives ``async_setup_component`` for the domain, so
    this runs once per process with the http component already up; a
    missing asset directory degrades to no route (setup never affected).
    ``/jolt/jolt-ha-card.js`` is the integration-served dashboard card
    (BYO-frontend; see card_frontend.py).
    """
    await async_register_image_routes(hass)
    await async_register_card_static(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Jetson from a config entry."""
    _mark_setup_ran(hass, entry.entry_id)
    apply_log_level(hass, entry)
    entry.async_on_unload(partial(release_log_level, hass, entry.entry_id))
    # Clear the applied-capability record and any pending reload on normal
    # unload AND on setup failure / cancellation (HA runs unload callbacks on
    # both), so a failed setup never leaves a signature that suppresses the
    # retry reload and an unloaded entry never has a pending reload resurrect it.
    entry.async_on_unload(partial(_record_applied_capabilities, hass, entry, None))
    entry.async_on_unload(partial(_cancel_pending_reload, hass, entry.entry_id))
    entry.async_on_unload(partial(_drop_setup_generation, hass, entry.entry_id))
    request_timeout = resolve_request_timeout(entry.options)
    session = create_agent_session(hass)
    api = JetsonApi(
        session=session,
        host=entry.data[CONF_HOST],
        port=entry.data[CONF_PORT],
        token=entry.data[CONF_TOKEN],
        timeout=request_timeout,
    )
    identity = await _async_fetch_identity(api)
    # Capture the capabilities the platforms below are built against
    # immediately after the setup fetch: an SSE notice/hello refresh can mutate
    # the live identity in place during any of the setup awaits below and the
    # record must reflect what was actually built.
    setup_signature = _identity_capabilities_signature(identity) if identity else None
    transport = create_transport(
        entry,
        api,
        reauth=partial(async_trigger_reauth, hass, entry),
        session=session,
        host=entry.data[CONF_HOST],
        port=entry.data[CONF_PORT],
        token=entry.data[CONF_TOKEN],
        identity_refresh=partial(_async_refresh_identity, hass, entry, api),
        options_refresh=partial(_repush_services_options, api, entry),
    )
    coordinator = JetsonCoordinator(
        hass, entry, transport, interval=resolve_interval(entry.options)
    )
    entry.runtime_data = JetsonRuntimeData(
        session=session,
        host=entry.data[CONF_HOST],
        port=entry.data[CONF_PORT],
        token=entry.data[CONF_TOKEN],
        device_id=entry.data[CONF_DEVICE_ID],
        request_timeout=request_timeout,
        coordinator=coordinator,
        identity=identity,
    )

    # the token-economics engine — ONE per entry, fed by BOTH
    # coordinators. The telemetry listener registers BEFORE the platforms
    # forward so the engine updates ahead of every entity's own update
    # listener (listener order is registration order).
    economics = TokenEconomics()
    entry.runtime_data.economics = economics
    # the ENERGY PANEL is the single source of truth for the price
    # + display currency; the FX chain converts the USD cloud prices into it.
    price_resolver = EnergyPriceResolver(hass)
    energy_manager = await price_resolver.async_init_manager()
    fx_resolver = FxResolver(
        hass,
        session,
        entity_option=_option_str(entry.options.get(CONF_FX_ENTITY)),
        rate_option=_option_float(entry.options.get(CONF_FX_RATE)),
    )
    entry.runtime_data.price_resolver = price_resolver
    entry.runtime_data.energy_manager = energy_manager
    entry.runtime_data.fx_resolver = fx_resolver
    # the GLOBAL LiteLLM connection settings — one shared store
    # per hass; this entry inherits it by default (source selector in the
    # options). The one-time migration seeds an empty store from this
    # entry's stored values (no silent behavior change).
    litellm_settings = LitellmSettings.get(hass)
    await litellm_settings.async_load()
    await litellm_settings.async_seed_from_entry(entry)
    entry.runtime_data.litellm = effective_for_entry(entry, litellm_settings)
    await _restore_economics(hass, entry, economics)

    # The repair-issue transition state, keyed by per-device issue id
    # (create on unresolved, delete on resolved — the registry write is
    # idempotent but chatty per tick).
    issue_state: dict[str, bool] = {}

    last_tick_key: dict[str, tuple[bool, int]] = {}

    @callback
    def _telemetry_tick() -> None:
        data = coordinator.data
        available = data is not None and coordinator.available
        # One accepted sample reaches this function from both the listener
        # (snapshot/availability change) and the accepted-sample hook
        # (identical-snapshot refresh): dedupe on the accepted-sample
        # sequence (NOT the timestamp — frozen/identical timestamps still
        # represent distinct refreshes that may carry a new panel price).
        key = (available, coordinator.accepted_seq)
        if last_tick_key.get("key") == key:
            return
        last_tick_key["key"] = key
        stamp = coordinator.last_snapshot_monotonic if available else None
        if not available or stamp is None:
            economics.reset_telemetry_baseline()
            telemetry_changed = False
        else:
            telemetry_changed = economics.note_telemetry(data.sections, stamp)
        config_changed = _sync_economics(hass, entry, economics, issue_state)
        if telemetry_changed or config_changed:
            # A price/currency/toggle change or a new energy/spend integration
            # re-renders the economics entities even when the snapshot itself
            # compared equal. Defer one frame: a changed-snapshot refresh or
            # push fans out synchronously right after the sample hook, and
            # the sequence check keeps that from double-notifying.
            seq = coordinator.accepted_seq

            def _notify_if_needed() -> None:
                if coordinator.last_economics_notify_seq != seq:
                    coordinator.async_notify_economics_listeners()

            hass.loop.call_soon(_notify_if_needed)

    entry.async_on_unload(coordinator.async_add_listener(_telemetry_tick))
    entry.async_on_unload(coordinator.async_add_sample_listener(_telemetry_tick))

    # Options changes (poll interval for now) reload the entry.
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    # The transport stops with the entry (the SSE transport owns a stream task).
    entry.async_on_unload(transport.stop)
    entry.async_on_unload(clear_extract_cache)

    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        # Agent unreachable at setup time: stay loaded. The coordinator keeps
        # polling and entities report unavailable until the first success
        # (auto recovery — the availability semantics).
        _LOGGER.info(
            "Agent not reachable for '%s' at setup; retries continue in background",
            entry.title,
        )

    # The second, slow coordinator — /api/v1/services on
    # its own timer; a services outage never blocks telemetry. A failed
    # first scan degrades to no service entities (never ConfigEntryNotReady).
    # the services_scan_enabled toggle is honoured — a
    # disabled scan creates NO coordinator (the platforms degrade gracefully
    # on ``runtime.services is None``); the options reload re-evaluates it.
    if entry.options.get(CONF_SERVICES_SCAN_ENABLED, True):
        services = ServicesCoordinator(
            hass, entry, api, interval=resolve_services_interval(entry.options)
        )
        entry.runtime_data.services = services
        try:
            await services.async_config_entry_first_refresh()
        except ConfigEntryNotReady:
            _LOGGER.info(
                "Services scan unavailable for '%s' at setup; retries continue",
                entry.title,
            )

        # The services tick refreshes the litellm pricing (+ the
        # FX chain) on the SLOW cadence: the coordinator's new-snapshot hook
        # fires once per fresh snapshot object, never on the fast metrics
        # feed's generic listener nudge. The coordinator listeners are
        # sync-only (HA contract), so the fetch runs as a background task; a
        # stale task is cancelled only by a NEW snapshot or the entry unload.
        # The engine's rate math is fed by the FAST metrics feed below
        # instead. The device-scope economics entities ride the TELEMETRY
        # coordinator — listeners are nudged after every feed/pricing binding
        # so the new derived views land immediately.
        pricing: dict[str, asyncio.Task[None] | None] = {"task": None}
        push: dict[str, asyncio.Task[None] | None] = {"task": None}
        options_pushed = False
        # ``None`` until the first successful snapshot is priced: the
        # setup-time refresh already completed before the callback was
        # registered, so _services_tick() is invoked once below to arm the
        # initial pricing/FX fetch on an unchanged litellm-only deployment.
        last_pricing_snapshot: ServicesSnapshot | None = None

        def _cancel_pricing() -> None:
            task = pricing["task"]
            if task is not None:
                task.cancel()

        def _cancel_push() -> None:
            task = push["task"]
            if task is not None:
                task.cancel()

        async def _attempt_push_options() -> None:
            nonlocal options_pushed
            if await _push_services_options(api, entry):
                options_pushed = True

        def _schedule_push_options() -> None:
            if options_pushed:
                return
            task = push["task"]
            if task is not None and not task.done():
                return
            push["task"] = hass.async_create_background_task(
                _attempt_push_options(), f"{DOMAIN} services options push"
            )

        @callback
        def _services_tick() -> None:
            nonlocal last_pricing_snapshot
            snapshot = services.data
            # The hook and the generic listener can both fire for one refresh
            # with the same snapshot object; handle each scan once.
            if snapshot is None or snapshot is last_pricing_snapshot:
                return
            # Retry the options push on every successful scan until it lands;
            # pricing/FX refresh for the first completed snapshot and whenever
            # the normalized snapshot changes (the baseline is unpriced, not
            # assumed priced).
            _schedule_push_options()
            if snapshot != last_pricing_snapshot:
                previous = pricing["task"]
                if previous is not None and not previous.done():
                    previous.cancel()
                pricing["task"] = hass.async_create_background_task(
                    _refresh_litellm_pricing(
                        entry,
                        economics,
                        snapshot,
                        coordinator.async_notify_economics_listeners,
                    ),
                    f"{DOMAIN} litellm pricing",
                )
            last_pricing_snapshot = snapshot

        services.set_snapshot_callback(_services_tick)
        entry.async_on_unload(services.async_add_listener(_services_tick))
        entry.async_on_unload(_cancel_pricing)
        entry.async_on_unload(_cancel_push)

        # The FAST metrics feed — GET /api/v1/services every
        # ``metrics_interval`` (the same band the agent clamps its dedicated
        # scrape loop into), feeding ONLY the engine's rate math. A feed
        # failure degrades to stale rates (never a phantom interval).
        @callback
        def _feed_notify() -> None:
            """The feed nudges BOTH coordinators' listeners: the telemetry
            one re-renders the device-scope economics entities, the services
            one re-renders the per-server tps entities (the rates are engine
            state — the nudge is what lands them at the fast cadence)."""
            coordinator.async_notify_economics_listeners()
            services.async_notify_metrics_listeners()

        feed_task = hass.async_create_background_task(
            _metrics_feed(
                api,
                economics,
                _feed_notify,
                resolve_metrics_interval(entry.options),
            ),
            f"{DOMAIN} metrics feed",
        )

        def _cancel_feed() -> None:
            feed_task.cancel()

        entry.async_on_unload(_cancel_feed)
        # The options block (scrape cadence + litellm pair + extra
        # ports) rides the agent's options route: best-effort and background —
        # platform forwarding never waits on it. It is paused until a
        # services snapshot exists; failures are logged and retried on the
        # next fresh services snapshot.
        if services.data is not None:
            _services_tick()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Join the cluster registry AFTER the platforms — the
    # member device must exist before a confirmed group can set via_device
    # on it, and the cluster entity syncs are already subscribed and react
    # to the hub-change the registration fires.
    ClusterHub.get(hass).register(entry, entry.runtime_data)
    # Record only AFTER the platforms were forwarded successfully; the
    # unload callback above clears it on failure/cancellation/removal.
    _record_applied_capabilities(hass, entry, setup_signature)
    # Load the dashboard card module on every page (BYO-frontend).
    async_add_card_module(hass)
    return True


async def _async_fetch_identity(api: JetsonApi) -> dict[str, Any]:
    """Fetch the agent identity for setup and notice/hello refresh.

    The payload feeds the device registry (name/model/serial/sw/hw). Any
    failure degrades to an empty identity — the entry stays loaded, the
    previous runtime identity is kept on refresh, and the transports own 401
    handling during updates, so this path never triggers reauth.
    """
    try:
        payload = await api.get_json(IDENTITY_ENDPOINT)
    except Exception as err:  # noqa: BLE001 — deliberate degrade, never block
        _LOGGER.warning("identity fetch failed: %s", err)
        return {}
    return payload if isinstance(payload, dict) else {}


_RELOAD_PENDING_KEY = "_entry_reload_pending"
_RELOAD_REQUESTED_KEY = "_entry_reload_requested"
_RELOAD_TASK_KEY = "_entry_reload_tasks"
_APPLIED_CAPS_KEY = "_entry_applied_capabilities"
_SETUP_GENERATION_KEY = "_entry_setup_generation"
# Process-wide sequence: a fresh token per setup so a reload can detect a real
# ``async_setup_entry`` run even after the unload-time cleanup drops the marker.
_SETUP_SEQUENCE = itertools.count(1)


def _setup_generations(hass: HomeAssistant) -> dict[str, int]:
    """Per-entry token of the latest ``async_setup_entry`` run (reload marker)."""
    store: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    generations = store.get(_SETUP_GENERATION_KEY)
    if not isinstance(generations, dict):
        generations = {}
        store[_SETUP_GENERATION_KEY] = generations
    return generations


def _mark_setup_ran(hass: HomeAssistant, entry_id: str) -> None:
    """Stamp a fresh setup token so a reload can detect a real setup."""
    _setup_generations(hass)[entry_id] = next(_SETUP_SEQUENCE)


def _drop_setup_generation(hass: HomeAssistant, entry_id: str) -> None:
    """Unload callback: drop the entry's setup-generation marker."""
    _setup_generations(hass).pop(entry_id, None)


def _reload_tasks(hass: HomeAssistant) -> dict[str, asyncio.Task[None]]:
    """Per-entry handle of the running coalesced reload task."""
    store: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    tasks = store.get(_RELOAD_TASK_KEY)
    if not isinstance(tasks, dict):
        tasks = {}
        store[_RELOAD_TASK_KEY] = tasks
    return tasks


def _cancel_pending_reload(hass: HomeAssistant, entry_id: str) -> None:
    """Cancel/clear any pending reload for an unloading or failed entry.

    A reload's own unload callback runs inside the reload task that drives it;
    in that case keep the pending/requested bookkeeping so follow-up capability
    requests arriving during setup forwarding coalesce onto the running loop.
    """
    store: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    tasks = store.get(_RELOAD_TASK_KEY)
    task = tasks.get(entry_id) if isinstance(tasks, dict) else None
    if task is asyncio.current_task():
        return
    if isinstance(tasks, dict):
        tasks.pop(entry_id, None)
    if isinstance(task, asyncio.Task) and not task.done():
        task.cancel()
    pending = store.get(_RELOAD_PENDING_KEY)
    if isinstance(pending, set):
        pending.discard(entry_id)
    requested = store.get(_RELOAD_REQUESTED_KEY)
    if isinstance(requested, dict):
        requested.pop(entry_id, None)


def _capabilities_view(value: Any) -> dict[str, Any]:
    """A capabilities mapping copy; missing/non-mapping is an empty mapping.

    Called only after the empty-payload guard so an omitted ``capabilities``
    key in a non-empty identity compares as an empty capability set (a
    removal when the previously applied set was populated).
    """
    return dict(value) if isinstance(value, Mapping) else {}


def _capabilities_signature(capabilities: Mapping[str, Any]) -> str:
    """Stable canonical signature of a capabilities mapping."""
    return json.dumps(capabilities, sort_keys=True, default=str)


def _identity_capabilities_signature(identity: Mapping[str, Any]) -> str:
    """Canonical signature of the capabilities carried by an identity."""
    return _capabilities_signature(_capabilities_view(identity.get("capabilities")))


def _applied_capabilities(hass: HomeAssistant) -> dict[str, str]:
    """Per-entry signatures of the capabilities the loaded setup was built for."""
    store: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    applied = store.get(_APPLIED_CAPS_KEY)
    if not isinstance(applied, dict):
        applied = {}
        store[_APPLIED_CAPS_KEY] = applied
    return applied


def _record_applied_capabilities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    signature: str | None,
) -> None:
    """Record (or clear) the capability signature the loaded entry carries.

    ``None`` (an empty/absent setup identity, or an unload) clears the record
    so the next successful refresh retries the reload instead of being deduped
    away.
    """
    applied = _applied_capabilities(hass)
    if signature is None:
        applied.pop(entry.entry_id, None)
        return
    applied[entry.entry_id] = signature


def _schedule_entry_reload(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    capability_signature: str | None = None,
    force_reload: bool = False,
) -> bool:
    """Schedule ONE coalesced entry reload when capabilities or options change.

    Concurrent triggers collapse onto the same pending entry id while the
    latest requested capability signature is retained and ``force_reload`` is
    sticky, so a capability notice and an options update can never queue
    overlapping unload/setup cycles and an options update is never cancelled
    by a concurrent unchanged-capability refresh. A capability-only request
    whose signature matches the capabilities the loaded setup was built for is
    skipped, bounding an agent that keeps reporting the same transition into a
    reload loop. Requests arriving while a reload is in flight are retained and
    reconciled by a follow-up reload in the same task. The applied signature is
    recorded only after a setup's platforms were forwarded successfully; a
    failed setup leaves it untouched for retry.
    """
    store: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    pending = store.get(_RELOAD_PENDING_KEY)
    if not isinstance(pending, set):
        pending = set()
        store[_RELOAD_PENDING_KEY] = pending
    requested = store.get(_RELOAD_REQUESTED_KEY)
    if not isinstance(requested, dict):
        requested = {}
        store[_RELOAD_REQUESTED_KEY] = requested
    record = requested.get(entry.entry_id)
    if not isinstance(record, dict):
        record = {"capability_signature": None, "force_reload": False}
    if entry.entry_id in pending:
        if capability_signature is not None:
            record["capability_signature"] = capability_signature
        if force_reload:
            record["force_reload"] = True
        requested[entry.entry_id] = record
        return False
    if (
        not force_reload
        and capability_signature is not None
        and _applied_capabilities(hass).get(entry.entry_id) == capability_signature
    ):
        return False
    requested[entry.entry_id] = {
        "capability_signature": capability_signature,
        "force_reload": force_reload,
    }
    pending.add(entry.entry_id)

    async def _reload() -> None:
        try:
            while True:
                # Wait for an in-progress setup (SSE hello can fire during
                # setup) so a reload never races the initial setup lock/state.
                async with entry.setup_lock:
                    pass
                if entry.state is ConfigEntryState.NOT_LOADED:
                    # The entry was unloaded while this reload was pending;
                    # never call async_reload on it (it would re-setup). A
                    # failed setup (SETUP_ERROR) still retries on refresh.
                    break
                if entry.entry_id not in requested:
                    break
                record = requested.pop(entry.entry_id)
                requested_signature = (
                    record.get("capability_signature")
                    if isinstance(record, dict)
                    else None
                )
                force_reload = bool(
                    record.get("force_reload") if isinstance(record, dict) else False
                )
                if (
                    not force_reload
                    and requested_signature is not None
                    and _applied_capabilities(hass).get(entry.entry_id)
                    == requested_signature
                ):
                    # Setup already landed the requested capabilities while
                    # this reload was pending (refresh arrived before the
                    # platform forward).
                    continue
                setup_generation_before = _setup_generations(hass).get(
                    entry.entry_id, 0
                )
                applied = False
                try:
                    applied = await hass.config_entries.async_reload(entry.entry_id)
                except Exception as err:  # noqa: BLE001 — retry on next refresh
                    _LOGGER.warning("%s entry reload failed: %s", DOMAIN, err)
                if (
                    applied
                    and _setup_generations(hass).get(entry.entry_id, 0)
                    == setup_generation_before
                ):
                    # A reload that bypassed async_setup_entry (test/fake
                    # reload) never recorded a signature; fall back to the live
                    # identity. A real setup's record (including its cleared or
                    # failed record) is authoritative and is never overwritten.
                    runtime = getattr(entry, "runtime_data", None)
                    identity = getattr(runtime, "identity", None)
                    _record_applied_capabilities(
                        hass,
                        entry,
                        (
                            _identity_capabilities_signature(identity)
                            if isinstance(identity, Mapping) and identity
                            else None
                        ),
                    )
                # Loop again when a request arrived while the reload was in
                # flight (capability change during setup/platform forwarding).
                if entry.entry_id not in requested:
                    break
        finally:
            pending.discard(entry.entry_id)
            requested.pop(entry.entry_id, None)
            tasks = _reload_tasks(hass)
            if tasks.get(entry.entry_id) is asyncio.current_task():
                tasks.pop(entry.entry_id, None)

    task = hass.async_create_task(
        _reload(), f"{DOMAIN} capability reload", eager_start=False
    )
    _reload_tasks(hass)[entry.entry_id] = task
    return True


#: Identity fields that prove the agent resolved real device identity.
#: A degraded-boot ``fallback_identity()`` payload carries none of these and
#: an empty ``sources`` list (``/identity`` still adds ``rev``/``capabilities``
#: so the payload is truthy).
_IDENTITY_FACT_KEYS: Final = (
    "module",
    "model",
    "serial",
    "p_number",
    "soc",
    "l4t",
    "jetpack",
    "manufacturer",
    "gpu_name",
    "dgx_release",
    "memory_total_gib",
    "cluster",
)


def _identity_value_present(value: Any) -> bool:
    """True for a non-null, non-empty identity field value."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list | tuple | dict | set):
        return bool(value)
    return True


def _is_sparse_identity(payload: Mapping[str, Any]) -> bool:
    """True when a payload carries no resolved identity evidence.

    The agent's degraded-boot fallback fills ``module``/``model``/``serial``/
    ``p_number``/... with ``None`` and reports ``sources == []``; treating it
    as a full replacement would erase known runtime identity.
    """
    sources = payload.get("sources")
    if isinstance(sources, list) and sources:
        return False
    return not any(
        _identity_value_present(payload.get(key)) for key in _IDENTITY_FACT_KEYS
    )


#: Operational metadata the agent pairs with every ``/identity`` response,
#: including degraded-boot fallbacks. These describe the *current* agent
#: state (capability set, revision, version) and must refresh even when the
#: hardware identity is sparse, or capability reloads and update reporting
#: stay frozen on setup-time values.
_SPARSE_OPERATIONAL_KEYS: Final = (
    "capabilities",
    "rev",
    "agent",
    "agent_semver",
)


def _merge_sparse_identity(identity: dict[str, Any], fresh: Mapping[str, Any]) -> None:
    """Merge a sparse payload into known identity.

    Known hardware identity fields survive unless missing/empty; present
    operational metadata (capabilities/rev/agent version) always refreshes.
    """
    for key, value in fresh.items():
        if not _identity_value_present(value):
            continue
        if key in _SPARSE_OPERATIONAL_KEYS:
            identity[key] = value
            continue
        if _identity_value_present(identity.get(key)):
            continue
        identity[key] = value


async def _async_refresh_identity(
    hass: HomeAssistant, entry: ConfigEntry, api: JetsonApi
) -> None:
    """Re-read /identity and refresh runtime data + the device registry.

    The SSE transport fires this hook on an agent ``notice``/``hello`` frame
    (upgrade / capability change). A failed fetch leaves the previous identity
    intact (mutated in place on success so live readers see updates). A sparse
    degraded-boot payload only fills missing hardware fields while refreshing
    current operational metadata (capabilities/rev/agent version), so known
    identity, device info and cluster assessment survive until a substantive
    identity arrives.
    ``hw_version`` only refreshes while the board section is known — BoardIDs
    come from the live snapshot, not the identity payload. A capability change
    relative to the loaded setup schedules one coalesced entry reload so
    setup-time capability-gated entities rebuild.
    """
    payload = await _async_fetch_identity(api)
    runtime_data = get_runtime_data(entry)
    if not payload:
        # A degraded refresh must not wipe known runtime identity or wear the
        # entry title over known registry fields — keep the old identity,
        # retry on the next notice/hello.
        return

    fresh = dict(payload)
    identity = runtime_data.identity
    if _is_sparse_identity(fresh):
        _merge_sparse_identity(identity, fresh)
    else:
        identity.clear()
        identity.update(fresh)

    device_registry = dr.async_get(hass)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.data[CONF_DEVICE_ID]), entry.entry_id
    )
    if device is not None:
        snapshot = runtime_data.coordinator.data
        board = snapshot.sections.get("board") if snapshot is not None else None
        info = build_device_info(identity, board, entry.data[CONF_DEVICE_ID])
        # Only fields the identity actually provides update the registry;
        # omitted/Undefined fields leave known registry values untouched.
        updates: dict[str, Any] = {}
        for key in ("name", "model", "serial_number", "sw_version", "hw_version"):
            value = getattr(info, key)
            if value is not None and value is not Undefined:
                updates[key] = value
        if updates:
            device_registry.async_update_device(device.id, **updates)

    _schedule_entry_reload(
        hass,
        entry,
        capability_signature=_identity_capabilities_signature(identity),
    )


async def _repush_services_options(api: JetsonApi, entry: ConfigEntry) -> None:
    """Idempotently re-POST the stored services options after hello/notice.

    A stream ``hello`` means a fresh connection (possibly a restarted or
    self-upgraded agent); a ``notice`` means agent-level state changed. The
    agent persists options on disk, but re-pushing the full stored block
    converges even an agent whose state was lost. Disabled services scan and
    a not-yet-resolved LiteLLM row skip the push so an empty key can never
    clear a configured agent.
    """
    if not entry.options.get(CONF_SERVICES_SCAN_ENABLED, True):
        return
    try:
        runtime = get_runtime_data(entry)
    except AttributeError:
        return
    if runtime.litellm is None:
        return
    await _push_services_options(api, entry)


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when its options change (poll interval etc.).

    Routed through the same coalesced reload helper as capability changes so
    the two triggers can never queue overlapping unload/setup cycles (T11
    owns the single reload-owner decision for entry updates). The forced flag
    keeps the reload from being skipped by an unchanged-capability dedupe.
    """
    _schedule_entry_reload(hass, entry, force_reload=True)


# ---------------------------------------------------------- economics --


def _option_str(value: Any) -> str | None:
    """A stored string option as a stripped non-empty str, else ``None``."""
    stripped = value.strip() if isinstance(value, str) else ""
    return stripped or None


def _option_float(value: Any) -> float | None:
    """A stored numeric option as a finite float, else ``None``."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:
            return None
        if math.isfinite(number):
            return number
    return None


def _resolve_device_price(
    hass: HomeAssistant, runtime: JetsonRuntimeData
) -> EnergyPrice | None:
    """This device's energy entity (registry lookup) → the panel price row.

    The entity id resolves lazily (the platform sync registers it after the
    first setup); ``None`` until then — the repair issue owns that state.
    """
    resolver = runtime.price_resolver
    if resolver is None:
        return None
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{runtime.device_id}-energy"
    )
    return resolver.resolve(runtime.energy_manager, entity_id)


def _sync_economics(
    hass: HomeAssistant,
    entry: ConfigEntry,
    economics: TokenEconomics,
    issue_state: dict[str, bool],
) -> bool:
    """One telemetry tick's pricing sync; returns True when config changed.

    Resolves the Energy-panel price row for THIS device (cheap sync reads:
    prefs are cached on the manager, states are sync lookups) and binds
    price + display currency + the cost-tracking toggle. The display
    currency is the panel's for the resolved source, falling back to the
    home currency (``hass.config.currency`` — always a str).
    """
    runtime = get_runtime_data(entry)
    price = _resolve_device_price(hass, runtime)
    currency = price.currency if price is not None else hass.config.currency
    cost_tracking = bool(
        entry.options.get(CONF_COST_TRACKING_ENABLED, DEFAULT_COST_TRACKING_ENABLED)
    )
    resolved_price = price.price_per_kwh if price is not None else None
    resolved_source = price.source if price is not None else None
    before = (
        economics.price_per_kwh,
        economics.price_source,
        economics.cost_tracking,
        economics.currency,
    )
    economics.configure(
        price_per_kwh=resolved_price,
        price_source=resolved_source,
        cost_tracking=cost_tracking,
        currency=currency,
    )
    after = (
        economics.price_per_kwh,
        economics.price_source,
        economics.cost_tracking,
        economics.currency,
    )
    issue_id = f"{ISSUE_ENERGY_PRICE}_{runtime.device_id}"
    _manage_price_issue(
        hass,
        issue_id=issue_id,
        cost_tracking=cost_tracking,
        resolved=price is not None,
        state=issue_state,
    )
    return before != after


def _manage_price_issue(
    hass: HomeAssistant,
    *,
    issue_id: str,
    cost_tracking: bool,
    resolved: bool,
    state: dict[str, bool],
) -> None:
    """Create/delete this device's repair issue on TRANSITIONS only.

    The issue id is per device (``<ISSUE_ENERGY_PRICE>_<device_id>``) so a
    multi-host setup's entries never delete or suppress each other's issue.
    Raised while cost tracking is ON but the panel carries no price for
    this device (with the toggle off the money sensors are gated anyway and
    the panel price is irrelevant). Transient (``is_persistent=False``):
    dismissing it sticks until the next restart — the issue registry keeps
    no dismissal memory.

    DEVIATION (documented): the brief asked for severity ``info`` — HA's
    ``IssueSeverity`` has NO INFO member (2025.1 nor current core);
    ``WARNING`` is the gentlest available level. The getattr keeps the
    intent should a future HA add one.
    """
    needed = cost_tracking and not resolved
    if state.get(issue_id, False) == needed:
        return
    state[issue_id] = needed
    if needed:
        severity = getattr(ir.IssueSeverity, "INFO", ir.IssueSeverity.WARNING)
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=severity,
            translation_key=ISSUE_ENERGY_PRICE,
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


def _finite_float(value: Any) -> float | None:
    """Parse a stored state/extra value to a finite float, else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except OverflowError, ValueError:
            return None
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped in ("unknown", "unavailable"):
            return None
        try:
            number = float(stripped)
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _stored_extra(stored: Any) -> Mapping[str, Any] | None:
    """The stored entity's extra restore payload as a mapping, if any."""
    extra = getattr(stored, "extra_data", None)
    if extra is None:
        return None
    as_dict = getattr(extra, "as_dict", None)
    if not callable(as_dict):
        return None
    data = as_dict()
    return data if isinstance(data, Mapping) else None


def _restore_model_map(raw: Any, target: dict[str, float]) -> None:
    """Copy a stored per-model accumulator mapping into ``target``."""
    if not isinstance(raw, Mapping):
        return
    for name, saved in raw.items():
        if not isinstance(name, str) or not name.strip():
            continue
        value = _finite_float(saved)
        if value is not None:
            target[name] = value


def _model_maps_from_attributes(
    attributes: Any,
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    """Legacy fallback: per-model accumulators from state attributes."""
    model_saved: dict[str, float] = {}
    model_local: dict[str, float] = {}
    model_cloud: dict[str, float] = {}
    if not isinstance(attributes, Mapping):
        return model_saved, model_local, model_cloud
    per_model = attributes.get("per_model")
    if not isinstance(per_model, Mapping):
        return model_saved, model_local, model_cloud
    for name, row in per_model.items():
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(row, Mapping):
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
    return model_saved, model_local, model_cloud


async def _restore_economics(
    hass: HomeAssistant, entry: ConfigEntry, economics: TokenEconomics
) -> None:
    """Rehydrate cumulative totals + ledger from restore storage.

    The three cumulative sensors inherit ``RestoreEntity`` and persist their
    raw accumulators through ``extra_restore_state_data`` — independent of
    the gated display state (cost tracking off / unresolved pricing still
    persist). This setup-time pass reads the same stored record through the
    registry-id-aware restore lookup BEFORE the first coordinator tick (so
    the pairing baseline initializes at restored spend); each entity's own
    ``async_added_to_hass`` restore stays the fallback.

    Missing/unparseable states stay unknown (never a fabricated zero); the
    engine's own guard applies the per-accumulator semantics — savings
    restore SIGNED, energy/spend finite-and-nonnegative.
    """
    registry = er.async_get(hass)
    restore_data = async_get_restore_state(hass)
    device_id = entry.data[CONF_DEVICE_ID]
    values: dict[str, float] = {}
    model_saved: dict[str, float] = {}
    model_local: dict[str, float] = {}
    model_cloud: dict[str, float] = {}
    for suffix, key in (
        ("energy", "energy_kwh"),
        ("token_spend_total", "spend_total"),
        ("token_savings_total", "savings_total"),
    ):
        entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{device_id}-{suffix}"
        )
        if entity_id is None:
            continue
        stored = restore_data.async_get_stored_state(entity_id)
        if stored is None:
            continue
        extra = _stored_extra(stored)
        if extra is not None and key in extra:
            value = _finite_float(extra.get(key))
            if value is not None:
                values[key] = value
        else:
            value = _finite_float(stored.state.state)
            if value is not None:
                values[key] = value
        if key == "energy_kwh":
            for split_key in ("inference_kwh", "idle_kwh"):
                if extra is not None and split_key in extra:
                    raw_split = extra.get(split_key)
                else:
                    # State-based restore fallback (older blob / extra data
                    # lacking the split keys): read the live attributes.
                    raw_split = stored.state.attributes.get(split_key)
                split_value = _finite_float(raw_split)
                if split_value is not None:
                    values[split_key] = split_value
        if key == "savings_total":
            if extra is not None and "model_saved" in extra:
                _restore_model_map(extra.get("model_saved"), model_saved)
                _restore_model_map(extra.get("model_local"), model_local)
                _restore_model_map(extra.get("model_cloud"), model_cloud)
            else:
                # OLD blobs: the ledger rides the savings state attributes.
                attr_saved, attr_local, attr_cloud = _model_maps_from_attributes(
                    stored.state.attributes
                )
                model_saved.update(attr_saved)
                model_local.update(attr_local)
                model_cloud.update(attr_cloud)
    economics.restore(
        energy_kwh=values.get("energy_kwh"),
        inference_kwh=values.get("inference_kwh"),
        idle_kwh=values.get("idle_kwh"),
        spend_total=values.get("spend_total"),
        savings_total=values.get("savings_total"),
        model_saved=model_saved,
        model_local=model_local,
        model_cloud=model_cloud,
    )
    economics.mark_restored_from_storage()


async def _refresh_litellm_pricing(
    entry: ConfigEntry,
    economics: TokenEconomics,
    snapshot: ServicesSnapshot,
    notify: Callable[[], None],
) -> None:
    """Poll the litellm proxy's ``/v1/model/info`` + resolve the FX chain.

    The proxy target is runtime data, never a constant: the
    resolved connection row (global store or this entry's device fields),
    with the port falling back to the detected record's port. Without an
    admin key or without a port the pricing clears (cloud sensors ``None``).
    The FX chain converts the USD prices into the panel's
    display currency — ``None`` rate leaves the cloud side honestly unknown.
    ``notify`` re-runs the telemetry coordinator's listeners after the
    bindings.
    """
    runtime = get_runtime_data(entry)
    conn = runtime.litellm
    if conn is None:  # never happens (setup always resolves) — degrade honestly
        economics.set_pricing(None)
        economics.set_fx(None, None, None)
        notify()
        return
    record = find_record_by_kind(snapshot, "litellm")
    port = conn.port
    key = conn.key
    if port is None and record is not None:
        port = record.port
    if not key or port is None:
        economics.set_pricing(None)
        economics.set_fx(None, None, None)
        notify()
        return
    prices = await fetch_model_info(
        runtime.session,
        host=conn.host or entry.data[CONF_HOST],
        port=port,
        key=key,
        timeout=resolve_request_timeout(entry.options),
    )
    if prices is not None:
        entry_host = entry.data.get(CONF_HOST)
        device_ip = economics.device_ip
        proxy_host = conn.host
        proxy_is_local = bool(proxy_host) and (
            proxy_host == entry_host
            or (device_ip is not None and proxy_host == device_ip)
        )
        economics.set_pricing(
            prices,
            proxy_host=proxy_host,
            proxy_is_local=proxy_is_local,
        )
    else:
        _LOGGER.debug(
            "litellm model info unavailable on %s:%s — keeping last-known pricing",
            conn.host or entry.data[CONF_HOST],
            port,
        )
    fx_resolver = runtime.fx_resolver
    if fx_resolver is not None:
        rate: FxRate = await fx_resolver.resolve(economics.currency)
        economics.set_fx(rate.rate, rate.source, rate.updated)
    else:
        economics.set_fx(None, None, None)
    notify()


async def _fetch_services(api: JetsonApi) -> Any:
    """One GET of the agent's cached services metrics projection.

    ``?metrics=1`` is additive: older agents ignore the unknown query and
    serve the full payload, which ``parse_services_payload`` accepts.
    """
    return await api.get_json(SERVICES_ENDPOINT, params={"metrics": "1"})


def _feed_snapshot(
    payload: Any, economics: TokenEconomics, notify: Callable[[], None]
) -> None:
    """One feed iteration's parse+feed part (raises ``AgentPayloadError``)."""
    snapshot = parse_services_payload(payload)
    consumed = economics.note_services(
        [(server.key, server.metrics) for server in snapshot.servers],
        monotonic(),
    )
    # Duplicate-stamp ticks changed nothing in the engine: skip the listener
    # fan-out so entities do not re-render/re-append rings for a stale sample.
    if consumed:
        notify()


async def _metrics_feed(
    api: JetsonApi,
    economics: TokenEconomics,
    notify: Callable[[], None],
    interval: float,
) -> None:
    """The FAST metrics feed loop.

    GETs the agent's cached services payload every ``interval`` seconds and
    feeds ONLY the engine's rate math (``note_services``) — the agent's
    dedicated scrape loop owns the counter cadence now. The services
    coordinator keeps the slow cadence for entities/pricing/availability;
    this loop never touches them. Failures degrade to stale rates: the
    engine's sampled_at windows simply stop advancing (first failure logs
    a warning, the rest stay quiet — the coordinator owns availability).
    """
    warned = False
    while True:
        try:
            payload = await _fetch_services(api)
        except AgentHttpError as err:
            # 503 is the agent's upgrade gate (normal during a staged
            # self-upgrade) — degrade quietly at DEBUG; other HTTP failures
            # keep the first-failure warning.
            if err.status == 503:
                if not warned:
                    _LOGGER.debug("metrics feed paused: %s", err)
                    warned = True
            elif not warned:
                _LOGGER.warning("metrics feed unavailable: %s", err)
                warned = True
        except Exception as err:  # noqa: BLE001 — the loop must never die
            # A services outage degrades to stale rates: the engine's
            # sampled_at windows simply stop advancing. First failure logs
            # a warning, the rest stay quiet (the coordinator owns
            # availability) — same degrade contract as the identity fetch.
            if not warned:
                _LOGGER.warning("metrics feed unavailable: %s", err)
                warned = True
        else:
            warned = False
            try:
                _feed_snapshot(payload, economics, notify)
            except AgentPayloadError:
                # Malformed payload: the slow coordinator surfaces the
                # contract break; this loop just skips the tick.
                pass
        await asyncio.sleep(interval)


async def _push_services_options(api: JetsonApi, entry: ConfigEntry) -> bool:
    """Push the services options block to the agent's options route.

    The block ALWAYS carries ``interval`` (the resolved scan cadence),
    ``metrics_interval`` (the agent's dedicated scrape loop) and the litellm
    pair — presence-is-the-intent semantics: an empty ``litellm_key`` clears
    a stale agent-side key and a ``None`` ``litellm_port`` removes the port
    override. The pair comes from the RESOLVED connection row (global store
    or device fields). ``extra_ports`` mirrors the stored list (empty =
    nothing extra). The push is idempotent and re-sent on SSE
    ``hello``/``notice`` (agent restart/reconnect) in addition to setup.
    Best-effort by contract: any failure (including a 404 from an agent
    that predates the route) degrades to a log line and returns ``False``
    so the caller can retry on the next available snapshot — the entry
    stays loaded and the default scan keeps working.
    """
    runtime = get_runtime_data(entry)
    conn = runtime.litellm
    block: dict[str, Any] = {
        "interval": resolve_services_interval(entry.options),
        "metrics_interval": resolve_metrics_interval(entry.options),
        "litellm_key": conn.key if conn is not None else "",
        "litellm_port": conn.port if conn is not None else None,
        "extra_ports": parse_extra_ports(
            str(entry.options.get(CONF_SERVICES_EXTRA_PORTS) or "")
        ),
    }
    try:
        await api.post_services_options({"services": block})
    except Exception as err:  # noqa: BLE001 — best-effort by contract
        # An older agent (404), an auth rotation (401), a transport blip —
        # the entry stays loaded and the agent's own defaults keep working.
        _LOGGER.warning("services options push failed for '%s': %s", entry.title, err)
        return False
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry.

    The entry's client session is closed by HA's auto-cleanup registered in
    ``async_setup_entry``, and HA removes ``runtime_data`` itself after a
    successful unload — closing it here would trip the frame helper.

    Leave the cluster registry after the platforms are down — the
    reconcile then dissolves/shrinks any group the entry belonged to (via_device
    cleared, cluster device removed once the entity syncs have reconciled).
    """
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        ClusterHub.get(hass).unregister(entry.entry_id)
        async_remove_card_module_if_last(hass, entry)
    return unloaded


def _is_detail_sensor_unique_id(unique_id: str, device_id: str | None) -> bool:
    """True for the high-cardinality detail sensors that are opt-in now.

    Kept in sync with the classes that set
    ``_attr_entity_registry_enabled_default = False``: per-core CPU, power
    rails (never ``power_total``), codec blocks and engine loads.
    """
    if device_id:
        prefix = f"{device_id}-"
        if not unique_id.startswith(prefix):
            return False
        suffix = unique_id[len(prefix) :]
    else:
        suffix = unique_id
    if suffix == "power_total":
        return False
    return (
        (suffix.startswith("cpu_core_") and suffix.endswith("_utilization"))
        or (suffix.startswith("codec_") and suffix.endswith("_utilization"))
        or (suffix.startswith("engine_") and suffix.endswith("_load"))
        # jtop rails are VDD_* / VIN_* (power_vdd_*, power_vin_*); keep the
        # match narrow so a future non-rail ``power_*`` sensor is not caught.
        or suffix.startswith(("power_vdd_", "power_vin_"))
    )


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate config/entity state created by an older entry schema.

    Version 2 flips the high-cardinality detail sensors (per-core CPU,
    power rails, codec blocks, engine loads) from default-enabled to
    opt-in: existing enabled registry rows are disabled by integration so
    the recorder stops taking their rows immediately; a user-disabled row
    stays user-disabled. ``power_total`` stays enabled.
    """
    if entry.version < 2:
        registry = er.async_get(hass)
        device_id = entry.data.get(CONF_DEVICE_ID)
        disabled_rows: list[str] = []
        for reg in er.async_entries_for_config_entry(registry, entry.entry_id):
            if (
                reg.domain == "sensor"
                and reg.entity_id is not None
                and _is_detail_sensor_unique_id(reg.unique_id or "", device_id)
                and reg.disabled_by is None
            ):
                registry.async_update_entity(
                    reg.entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION
                )
                disabled_rows.append(reg.entity_id)
        if disabled_rows:
            _LOGGER.warning(
                "Disabled %d high-cardinality detail entities for '%s' "
                "(one-time entry v2 opt-in migration): %s. Re-enable any of "
                "them from Settings → Devices & services → Jolt → Entities.",
                len(disabled_rows),
                entry.title,
                ", ".join(sorted(disabled_rows)),
            )
        # Corrupted out-of-range integers (from old hand-edited storage) are
        # not JSON-serializable by HA's orjson storage; dropping the key lets
        # its resolver fall back to the documented default.
        options = {
            key: value
            for key, value in entry.options.items()
            if not (
                isinstance(value, int)
                and not isinstance(value, bool)
                and abs(value) > 2**63 - 1
            )
        }
        updates: dict[str, Any] = {"version": 2}
        if options != dict(entry.options):
            updates["options"] = options
        hass.config_entries.async_update_entry(entry, **updates)
    return True


async def async_trigger_reauth(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reauth hook: called when the agent rejects the stored token (401).

    Starts the reauth flow (token-only form, rotation grace
    window); dedupe is flow-framework-owned.
    """
    entry.async_start_reauth(hass)
