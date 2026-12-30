"""Control-plane shared infrastructure for the control entities.

Three pieces, used by every controllable platform module:

- :func:`offered_controls` — the HA-side mirror of the agent's capability
  gating (client/jolt_agent/control.py ``allowed_controls``): unknown board
  family ⇒ ``power`` + ``drop_caches`` only.
- :class:`JetsonControlPanel` — one per config entry (cached in ``hass.data``):
  the authed POST surface (:meth:`JetsonApi.post_control`), the 401→reauth
  hook, the repair-issue bookkeeping (once per failure class) and the
  reboot-required flag surfaced from the last nvpmodel control response.
- :class:`JetsonControlEntity` — the optimistic-off base: command → pending →
  confirmed on the next coordinator snapshot; a failed POST keeps the entity
  available and records a ``last_action`` error attribute; a pending command
  the snapshot never confirms reverts after the timeout.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from time import monotonic
from typing import Any, Final, Protocol, runtime_checkable

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)

from . import JetsonRuntimeData, async_trigger_reauth, get_runtime_data
from .api import (
    AgentAuthError,
    AgentHttpError,
    AgentPayloadError,
    JetsonApi,
)
from .const import CONF_CONTROLS_DISABLED, CONF_CONTROLS_ENABLE, DOMAIN
from .coordinator import JetsonCoordinator
from .entity import JetsonEntity

# Board families and the contract capability matrix — mirrors of the agent
# constants (client/jolt_agent/control.py); the agent stays the source of
# truth for what it executes, this mirror only decides what HA *offers*.
JETSON_FAMILIES: Final = frozenset({"p3767", "p3701", "p3834"})
FAMILY_DGX_SPARK: Final = "dgx-spark"
BASELINE_CONTROLS: Final = frozenset({"power", "drop_caches"})
JETSON_CONTROLS: Final = frozenset({"nvpmodel", "jetson_clocks", "fan", "gpu_clock"})

# A pending command the next snapshots never confirm reverts after this.
# the revert is *lazy* — it fires on the next coordinator
# listener run past the deadline, so a silent-agent stretch defers it. The
# optimistic state stays consistent (snapshot-authoritative); a wall-clock
# enforcer (async_track_point_in_time) is a candidate if this ever matters.
CONTROL_CONFIRM_TIMEOUT_SECONDS: Final = 30.0

# Repair-issue keys (one per failure class; ``strings.json`` issues section).
ISSUE_CONTROL_FAILED: Final = "control_failed"
ISSUE_CONTROL_UNCONFIRMED: Final = "control_unconfirmed"


@runtime_checkable
class ControlApi(Protocol):
    """The POST surface the control panel depends on (dependency inversion)."""

    async def post_control(
        self, control: str, payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        """POST one control request; return the 202 ack envelope."""
        ...


def offered_controls(capabilities: Mapping[str, Any]) -> frozenset[str]:
    """Control families offered for the board family.

    Mirrors the agent's ``allowed_controls``: Jetson families get the probed
    L4T controls plus ``suspend`` (runtime-gated on the mem_sleep probe);
    DGX Spark gets power + drop_caches (``suspend``/``gpu_clock`` only when
    probed); an unknown board only power + drop_caches (unverified path).
    """
    probed = {c for c in capabilities.get("controls") or [] if isinstance(c, str)}
    family = capabilities.get("family")
    if family in JETSON_FAMILIES:
        return BASELINE_CONTROLS | (probed & JETSON_CONTROLS) | {"suspend"}
    if family == FAMILY_DGX_SPARK:
        suspended = {"suspend"} if "suspend" in probed else frozenset[str]()
        clocked = {"gpu_clock"} if "gpu_clock" in probed else frozenset[str]()
        return BASELINE_CONTROLS | suspended | clocked
    return frozenset(BASELINE_CONTROLS)


def controls_enabled(options: Mapping[str, Any]) -> bool:
    """Whether the entry-level control master switch is on (default true)."""
    value = options.get(CONF_CONTROLS_ENABLE, True)
    return value if isinstance(value, bool) else True


def control_family_enabled(options: Mapping[str, Any], family: str) -> bool:
    """Whether one control family is exposed for this entry's options.

    The master ``controls_enable`` switch hides every control entity;
    ``controls_disabled`` carries the per-family overrides. Stored garbage
    degrades to "not disabled" (the capability gate still applies).
    """
    if not controls_enabled(options):
        return False
    raw = options.get(CONF_CONTROLS_DISABLED, ())
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return True
    return not any(isinstance(name, str) and name == family for name in raw)


def enabled_controls(
    capabilities: Mapping[str, Any], options: Mapping[str, Any]
) -> frozenset[str]:
    """Capability-offered control families after the entry option filters."""
    return frozenset(
        family
        for family in offered_controls(capabilities)
        if control_family_enabled(options, family)
    )


def async_purge_control_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    device_id: str,
    domain: str,
    *,
    suffixes: Sequence[str] = (),
    prefixes: Sequence[str] = (),
) -> None:
    """Remove hidden control-entity registry rows for one platform/entry.

    Control platforms build only the entities enabled by the current
    capabilities/options; a reload after turning a control off would
    otherwise leave the old registry row behind as an unavailable ghost.
    Matching is scoped to this device's unique-id prefix and the platform
    domain, so telemetry entities and cluster-device controls are untouched.
    """
    registry = er.async_get(hass)
    prefix = f"{device_id}-"
    suffix_set = set(suffixes)
    prefix_set = tuple(prefixes)
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (
            reg_entry.entity_id is None
            or reg_entry.domain != domain
            or not (reg_entry.unique_id or "").startswith(prefix)
        ):
            continue
        suffix = (reg_entry.unique_id or "")[len(prefix) :]
        if suffix in suffix_set or any(
            suffix == base or suffix.startswith(f"{base}_") for base in prefix_set
        ):
            registry.async_remove(reg_entry.entity_id)


@dataclass(frozen=True, slots=True)
class NvpModelMode:
    """One nvpmodel mode: id + name + amber flag."""

    id: int
    name: str
    requires_reboot: bool


def nvpmodel_modes(capabilities: Mapping[str, Any]) -> list[NvpModelMode]:
    """The ``identity.nvpmodel.models`` list as typed modes (skip malformed)."""
    modes: list[NvpModelMode] = []
    raw = capabilities.get("nvpmodel_models")
    if not isinstance(raw, list):
        return modes
    for entry in raw:
        if not isinstance(entry, Mapping):
            continue
        mode_id, name = entry.get("id"), entry.get("name")
        if isinstance(mode_id, bool) or not isinstance(mode_id, int):
            continue
        if not isinstance(name, str) or not name:
            continue
        modes.append(
            NvpModelMode(
                id=mode_id,
                name=name,
                requires_reboot=bool(entry.get("requires_reboot")),
            )
        )
    return modes


def gpu_clock_presets(
    capabilities: Mapping[str, Any],
) -> tuple[list[int], int] | None:
    """The v2 ``capabilities.gpu_clock`` shape as ``(presets, default_mhz)``.

    ``None`` when the advert is absent or degraded — no usable preset ladder
    or no well-formed ``default_mhz`` — the setup gate reads that as "not
    offered" (a degraded advert never becomes an entity), like the other
    control platforms' capability gates. Malformed ladder entries are
    skipped; the surviving ladder must stay non-empty.
    """
    raw = capabilities.get("gpu_clock")
    if not isinstance(raw, Mapping):
        return None
    presets_raw = raw.get("presets_mhz")
    if not isinstance(presets_raw, list):
        return None
    presets = [
        preset
        for preset in presets_raw
        if isinstance(preset, int) and not isinstance(preset, bool)
    ]
    default = raw.get("default_mhz")
    if not presets or isinstance(default, bool) or not isinstance(default, int):
        return None
    return presets, default


def resolve_capabilities(runtime: JetsonRuntimeData) -> dict[str, Any]:
    """Capabilities for entity gating: live snapshot meta, identity fallback.

    The status snapshot's ``meta.capabilities`` is the live registry view the
    agent itself gates on; the live identity payload (fetched at setup and
    refreshed in place on notices/hello) carries the same dict and stands in
    until the first snapshot lands (or when the fetch failed — an empty mapping
    then offers the unknown-board baseline).
    """
    data = runtime.coordinator.data
    if data is not None:
        return data.capabilities
    identity_caps = runtime.identity.get("capabilities")
    return identity_caps if isinstance(identity_caps, dict) else {}


@dataclass(frozen=True, slots=True)
class ControlOutcome:
    """Result of one control POST: the ack, or the failure detail."""

    ack: dict[str, Any] | None
    error: str | None


class JetsonControlPanel:
    """Per-entry control plane: POSTs, reauth, repair issues, reboot flag.

    One instance per config entry, cached under ``hass.data`` and dropped on
    unload. Failure taxonomy: 401 routes to the reauth hook
    (deduped per episode like the transports); every other failure records a
    repair issue once per failure class — repeated failures update the same
    issue instead of spamming the repair log.
    """

    def __init__(
        self,
        api: ControlApi,
        *,
        hass: HomeAssistant,
        device_id: str,
        reauth: Callable[[], Any],
    ) -> None:
        """Bind the POST surface, the reauth hook and the issue identity."""
        self._api = api
        self._hass = hass
        self._device_id = device_id
        self._reauth = reauth
        self._reauth_pending = False
        self._reboot_required = False
        self._reboot_observers: list[Callable[[], None]] = []

    @property
    def reboot_required(self) -> bool:
        """Amber flag of the last nvpmodel control response.

        Cleared by the next nvpmodel ack (a v1 transport never re-reads the
        identity, so the flag persists until then).
        """
        return self._reboot_required

    @reboot_required.setter
    def reboot_required(self, value: bool) -> None:
        value = bool(value)
        if value == self._reboot_required:
            return
        self._reboot_required = value
        for observer in list(self._reboot_observers):
            observer()

    def observe_reboot_required(self, observer: Callable[[], None]) -> None:
        """Register a state-refresh callback fired on reboot-flag flips."""
        self._reboot_observers.append(observer)

    def forget_reboot_observer(self, observer: Callable[[], None]) -> None:
        """Drop a refresh callback (entity removed / entry unloaded)."""
        self._reboot_observers.remove(observer)

    async def async_send(
        self, control: str, payload: Mapping[str, Any]
    ) -> ControlOutcome:
        """POST one control request with the shared failure taxonomy."""
        try:
            ack = await self._api.post_control(control, payload)
        except AgentAuthError:
            await self._signal_reauth()
            return ControlOutcome(ack=None, error="agent rejected the token (401)")
        except AgentHttpError as err:
            detail = str(err)
            self.report_issue(ISSUE_CONTROL_FAILED, detail)
            return ControlOutcome(ack=None, error=detail)
        except (AgentPayloadError, TimeoutError, OSError, aiohttp.ClientError) as err:
            detail = f"control request to '{control}' failed: {err}"
            self.report_issue(ISSUE_CONTROL_FAILED, detail)
            return ControlOutcome(ack=None, error=detail)
        # A successful POST closes the reauth episode (parity with
        # the transports' success-resets-dedupe semantics) AND clears the
        # control-failed repair issue (a stale 503 from a dead
        # mechanism must not outlive the fix — success is the proof the
        # control plane works again).
        self._reauth_pending = False
        self.clear_issue(ISSUE_CONTROL_FAILED)
        self.clear_issue(ISSUE_CONTROL_UNCONFIRMED)
        return ControlOutcome(ack=ack, error=None)

    async def _signal_reauth(self) -> None:
        """Signal the reauth hook once per auth-error episode (transport_poll)."""
        if self._reauth_pending:
            return
        self._reauth_pending = True
        await self._reauth()

    def report_issue(self, key: str, detail: str) -> None:
        """Repair issue once per failure class per device (idempotent by id)."""
        async_create_issue(
            self._hass,
            DOMAIN,
            f"{key}_{self._device_id}",
            is_fixable=False,
            is_persistent=True,
            severity=IssueSeverity.WARNING,
            translation_key=key,
            translation_placeholders={"detail": detail},
        )

    def clear_issue(self, key: str) -> None:
        """Remove one failure-class repair issue for this device."""
        async_delete_issue(self._hass, DOMAIN, f"{key}_{self._device_id}")


_PANEL_KEY_PREFIX: Final = "jolt_control_panel"


def _panel_store_key(entry_id: str) -> str:
    return f"{_PANEL_KEY_PREFIX}:{entry_id}"


def get_control_panel(hass: HomeAssistant, entry: ConfigEntry) -> JetsonControlPanel:
    """The entry's control panel, built on first use and dropped on unload.

    The API client is stateless over the entry's session (created once in
    ``async_setup_entry``), so building one here reuses the connection pool
    instead of opening anything new.
    """
    store: dict[str, JetsonControlPanel] = hass.data.setdefault(DOMAIN, {})
    key = _panel_store_key(entry.entry_id)
    panel = store.get(key)
    if panel is None:
        runtime = get_runtime_data(entry)
        panel = JetsonControlPanel(
            JetsonApi(
                session=runtime.session,
                host=runtime.host,
                port=runtime.port,
                token=runtime.token,
                timeout=runtime.request_timeout,
            ),
            hass=hass,
            device_id=runtime.device_id,
            reauth=lambda: async_trigger_reauth(hass, entry),
        )
        store[key] = panel
        entry.async_on_unload(_drop_panel(store, key))
    return panel


def _drop_panel(store: dict[str, JetsonControlPanel], key: str) -> Callable[[], None]:
    """Unload callback: drop the entry's panel from ``hass.data``."""

    def _drop() -> None:
        store.pop(key, None)

    return _drop


@dataclass(frozen=True, slots=True)
class PendingControl:
    """One optimistic command awaiting snapshot confirmation."""

    target: Any
    deadline: float


class JetsonControlEntity(JetsonEntity):
    """Base of the controllable entities: optimistic-off + error surface.

    Command flow: POST → pending target shown optimistically →
    the next coordinator snapshot confirms it (``_pending_confirmed``) or the
    pending command reverts after :data:`CONTROL_CONFIRM_TIMEOUT_SECONDS`.
    A failed POST never darkens the entity (availability stays the
    coordinator's): it records ``last_action`` = error + a repair issue.
    """

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        panel: JetsonControlPanel,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
    ) -> None:
        """Bind to the coordinator and the entry's control panel."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._panel = panel
        self._pending: PendingControl | None = None
        self._last_action: dict[str, str | None] | None = None

    # -- optimistic command flow ------------------------------------------------

    async def _async_fire(
        self, control: str, payload: Mapping[str, Any]
    ) -> ControlOutcome:
        """POST without a pending state; failures land in ``last_action``.

        For entities with no snapshot-confirmable state (the boot-flag
        switch, the Ⓓ GPU-scaling number): the 202 ack *is* the confirmation.
        """
        outcome = await self._panel.async_send(control, payload)
        if outcome.error is not None:
            self._last_action = {"status": "error", "detail": outcome.error}
            self.async_write_ha_state()
        return outcome

    async def _async_command(
        self, control: str, payload: Mapping[str, Any], target: Any
    ) -> ControlOutcome:
        """POST + optimistic pending; the next snapshot confirms or reverts."""
        outcome = await self._async_fire(control, payload)
        if outcome.ack is not None:
            self._pending = PendingControl(
                target=target, deadline=monotonic() + CONTROL_CONFIRM_TIMEOUT_SECONDS
            )
            self._last_action = {"status": "pending", "detail": None}
            self.async_write_ha_state()
        return outcome

    def _served_target(self) -> Any:
        """The value the latest snapshot reports for this control.

               ``None`` when the source section/value is absent this cycle; the
               default confirmation compares it to the pending target. Entities
               whose confirmation is not a plain equality (the fan) override
        :meth:`_pending_confirmed` instead.
        """
        raise NotImplementedError

    def _pending_confirmed(self, pending: PendingControl) -> bool:
        """True once the snapshot reports the pending target."""
        return bool(self._served_target() == pending.target)

    async def async_added_to_hass(self) -> None:
        """Also receive accepted-sample ticks (equal SSE pushes included)."""
        await super().async_added_to_hass()
        add_sample = getattr(self.coordinator, "async_add_sample_listener", None)
        if callable(add_sample):
            self.async_on_remove(add_sample(self._handle_coordinator_update))

    @callback
    def _handle_coordinator_update(self) -> None:
        """Resolve the pending command before the state is re-written.

        Runs from both the normal coordinator listener and the accepted-sample
        tick; the per-sequence key dedupes the two paths for one sample while
        still letting an identical-push tick confirm or time out a command.
        """
        key = (
            getattr(self.coordinator, "accepted_seq", None),
            bool(getattr(self.coordinator, "available", True)),
        )
        if getattr(self, "_last_update_key", None) == key:
            return
        self._last_update_key = key
        self._resolve_pending()
        super()._handle_coordinator_update()

    def _resolve_pending(self) -> None:
        pending = self._pending
        if pending is None:
            return
        if self._pending_confirmed(pending):
            self._pending = None
            self._last_action = {"status": "confirmed", "detail": None}
            self._panel.clear_issue(ISSUE_CONTROL_UNCONFIRMED)
        elif monotonic() >= pending.deadline:
            self._pending = None
            detail = (
                "not confirmed by the agent within "
                f"{CONTROL_CONFIRM_TIMEOUT_SECONDS:g}s"
            )
            self._last_action = {"status": "error", "detail": detail}
            self._panel.report_issue(ISSUE_CONTROL_UNCONFIRMED, detail)

    # -- attribute surface -------------------------------------------------------

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """``last_action`` history once any command touched the entity."""
        if self._last_action is None:
            return None
        return {"last_action": dict(self._last_action)}
