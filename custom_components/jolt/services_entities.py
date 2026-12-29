"""Shared infrastructure for the inference-service entities.

One services coordinator feeds the service platform families; this module
carries the pieces they share so each platform file stays a thin append:

- :class:`JetsonServicesEntity` — the entity base bound to the
 :class:`~.services_coordinator.ServicesCoordinator` (same unique-id scheme
  and device info as :class:`~.entity.JetsonEntity`, services availability).
- :class:`ServicesSync` — reconciles one platform's entity set with the
  coordinator's latest snapshot through a
 :class:`~.services_coordinator.ServerGraceTracker` (30 s port-flap grace
  both ways) and the entity registry (removal contract as in ``sensor.py``).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from typing import Any, Generic, TypeVar

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo, Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.entity_registry import async_get as async_get_entity_registry
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import SERVICES_GRACE_SECONDS
from .entity import build_device_info, live_identity, runtime_data_for
from .services_coordinator import (
    ServerGraceTracker,
    ServerKey,
    ServerRecord,
    ServicesCoordinator,
    find_record,
)

_LOGGER = logging.getLogger(__name__)

EntityT = TypeVar("EntityT", bound=Entity)

# entity-id safety for arbitrary kinds (custom probe names ride
# the same per-server suffix scheme) — lowercase, every non-[a-z0-9_]
# character becomes ``_``; the empty result falls back to a stable word.
_KIND_SANITIZE = re.compile(r"[^a-z0-9_]")


def sanitize_kind(kind: str) -> str:
    """The ``[a-z0-9_]`` entity-id form of a server kind."""
    return _KIND_SANITIZE.sub("_", kind.lower()) or "server"


class JetsonServicesEntity(CoordinatorEntity[ServicesCoordinator]):
    """Base of the service entities: device info, unique id, availability.

    Mirrors :class:`~.entity.JetsonEntity` (same ``<device_id>-<suffix>``
    unique ids and device payload) but binds the SERVICES coordinator —
    availability follows the slow scan, never the telemetry cadence.
    """

    _attr_has_entity_name = True
    # Fast metrics-feed entities opt in to the dedicated metrics listener
    # channel; metadata entities stay on the slow snapshot channel only.
    _metrics_driven = False

    async def async_added_to_hass(self) -> None:
        """Subscribe to the fast metrics channel when the entity opts in."""
        await super().async_added_to_hass()
        if self._metrics_driven:
            add_metrics = getattr(self.coordinator, "async_add_metrics_listener", None)
            if callable(add_metrics):
                self.async_on_remove(add_metrics(self._handle_coordinator_update))

    def __init__(
        self,
        coordinator: ServicesCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        kind: str,
        port: int,
    ) -> None:
        """Bind to the services coordinator with a stable ``unique_id``."""
        super().__init__(coordinator)
        self._device_id = device_id
        self._identity = identity
        self._attr_unique_id = f"{device_id}-{suffix}"
        self._kind = kind
        self._port = port

    @property
    def device_info(self) -> DeviceInfo:
        """Device payload with the live identity and telemetry board section.

        The services coordinator is separate from telemetry; resolve the
        board section from the entry's telemetry coordinator so this entity
        never clears ``hw_version`` with an absent board.
        """
        runtime = runtime_data_for(self.coordinator)
        telemetry = getattr(runtime, "coordinator", None)
        data = getattr(telemetry, "data", None)
        sections = getattr(data, "sections", None)
        board = sections.get("board") if isinstance(sections, Mapping) else None
        return build_device_info(
            live_identity(self.coordinator, self._identity),
            board,
            self._device_id,
        )

    @property
    def available(self) -> bool:
        """3×interval services-coordinator availability."""
        return self.coordinator.available

    def record(self) -> ServerRecord | None:
        """This server's record in the latest snapshot (may be gone)."""
        return find_record(self.coordinator.data, self._kind, self._port)

    @property
    def key(self) -> ServerKey:
        """The (kind, port) identity of this server."""
        return (self._kind, self._port)


#: the ``loaded_model`` entity exists ONLY for
#: kinds whose services-probe payload carries REAL load/unload semantics:
#:
#: - **ollama** — loaded models arrive via ``/api/ps`` (the ``loaded`` flag);
#: - **triton** — the repository index carries ``state`` (``READY``).
#:
#: Every other kind gets no such entity — there is no loaded-state to show:
#:
#: - **vllm** — the served list IS the loaded list, static (no state to
#:   track; the engine holds the weights by definition);
#: - **litellm** — a proxy: it holds no weights of its own (always None);
#: - **future / unknown kinds** — no loaded source exists; the data-driven
#:   default stays "no entity" until a probe actually serves load state.
LOADED_CAPABLE_KINDS = frozenset({"ollama", "triton"})


def loaded_model_id(record: ServerRecord | None) -> str | None:
    """The server's PRIMARY served model.

    Kind-aware semantics — every answer still comes from runtime data:

    - **vllm**: the served models ARE resident (the engine holds the weights
      to serve them) — the first served model id is the loaded model;
      unknown only when the server lists no models.
    - **litellm**: a PROXY — it holds no weights of its own, so the row
      stays ``None`` by design (never invented; the registry is untouched).
    - **ollama / triton / others**: unchanged — the first model flagged
      ``loaded`` (ollama ``/api/ps``) or ``READY`` (Triton repository state).
    """
    if record is None:
        return None
    kind = sanitize_kind(record.kind)
    if kind == "litellm":
        return None  # proxy: no resident weights — honest unknown, never guessed
    if kind == "vllm":
        for model in record.models:
            if not isinstance(model, Mapping):
                continue
            model_id = model.get("id")
            if isinstance(model_id, str) and model_id:
                return model_id
        return None  # nothing served: unknown
    for model in record.models:
        if not isinstance(model, Mapping):
            continue
        model_id = model.get("id")
        if not isinstance(model_id, str) or not model_id:
            continue
        if model.get("loaded") is True or model.get("state") == "READY":
            return model_id
    return None


MAX_RETRY_ATTEMPTS = 3


class ServicesSync(Generic[EntityT]):
    """Keeps one platform's service-entity set in sync with the coordinator.

    Every coordinator update reconciles through the grace tracker: servers
    that crossed the 30 s add-grace gain entities (via the platform factory),
    servers whose remove-grace expired lose theirs through the entity
    registry (the same removal contract as ``sensor.py``'s ``_SensorSync`` —
    registry removal fires the cleanup events).
    """

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: ServicesCoordinator,
        add_entities: AddEntitiesCallback,
        factory: Callable[[ServerRecord], list[EntityT]],
        *,
        device_id: str,
        identity: Mapping[str, Any],
        grace: float | None = None,
    ) -> None:
        """Capture the platform wiring for one config entry."""
        self._hass = hass
        self._coordinator = coordinator
        self._add_entities = add_entities
        self._factory = factory
        self._device_id = device_id
        self._identity = identity
        self._tracker = ServerGraceTracker(
            grace=SERVICES_GRACE_SECONDS if grace is None else grace
        )
        self._entities: dict[ServerKey, list[EntityT]] = {}
        self._unsub: Callable[[], None] | None = None
        self._pending_seed = True  # waive add-grace on the first sync
        self._pending_removals: set[ServerKey] = set()
        self._removal_attempts: dict[ServerKey, int] = {}
        self._add_attempts: dict[ServerKey, int] = {}

    def start(self) -> None:
        """Listen to every coordinator update and reconcile once now.

        the first sync waives the add-grace — on restart or
        options-reload the entity registry already holds this platform's
        entities while the tracker starts empty; without the waiver every
        server would vanish for one grace window. The first snapshot's
        servers are trusted (they come from the same agent the registry was
        built from); the remove-grace is unaffected.
        """
        self._unsub = self._coordinator.async_add_listener(self.sync)
        self.sync()

    def stop(self) -> None:
        """Unsubscribe on entry unload (registered via ``async_on_unload``)."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    @callback
    def sync(self) -> None:
        """Reconcile the entity set with the latest services snapshot."""
        snapshot = self._coordinator.data
        servers = snapshot.servers if snapshot is not None else ()
        decision = self._tracker.sync(
            servers,
            waive_add_grace=self._pending_seed,
        )
        # The add-grace waiver is only consumed by a real non-empty snapshot;
        # an unavailable/empty scan must not burn it.
        if snapshot is not None and servers:
            self._pending_seed = False
        registry = async_get_entity_registry(self._hass)

        # A key that came back cancels its pending removal.
        for key in list(self._pending_removals):
            if key in decision.entities:
                self._pending_removals.discard(key)
                self._removal_attempts.pop(key, None)

        removals = set(decision.removed) | self._pending_removals
        self._pending_removals = set()
        for key in removals:
            pending_entities = self._entities.get(key)
            if not pending_entities:
                self._removal_attempts.pop(key, None)
                continue
            unregistered: list[EntityT] = []
            for entity in pending_entities:
                if entity.entity_id is None:
                    unregistered.append(entity)
                else:
                    registry.async_remove(entity.entity_id)
            if unregistered:
                attempts = self._removal_attempts.get(key, 0) + 1
                if attempts >= MAX_RETRY_ATTEMPTS:
                    self._entities.pop(key, None)
                    self._removal_attempts.pop(key, None)
                    self._add_attempts.pop(key, None)
                else:
                    self._removal_attempts[key] = attempts
                    self._entities[key] = unregistered
                    self._pending_removals.add(key)
            else:
                self._entities.pop(key, None)
                self._removal_attempts.pop(key, None)
                self._add_attempts.pop(key, None)

        # Bounded retry for an entity whose registration never completed:
        # drop the in-flight state so the factory can try again. Runs after
        # removals so registered counterparts are never orphaned.
        for key, entities in list(self._entities.items()):
            if key in self._pending_removals:
                continue
            if any(entity.entity_id is None for entity in entities):
                attempts = self._add_attempts.get(key, 0) + 1
                if attempts >= MAX_RETRY_ATTEMPTS:
                    del self._entities[key]
                    self._add_attempts.pop(key, None)
                else:
                    self._add_attempts[key] = attempts
            else:
                self._add_attempts.pop(key, None)

        new: list[Entity] = []
        for key, record in decision.entities.items():
            if key in self._entities:
                continue
            entities = self._factory(record)
            if not entities:
                continue  # platform filter — the factory may reject a record
            self._entities[key] = entities
            new.extend(entities)

        if new:
            self._add_entities(new)
