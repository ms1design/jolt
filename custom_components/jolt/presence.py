"""Single-entity presence sync — the one-entity slice of ``sensor._SensorSync``.

Some entities exist only while the agent serves a payload shape that
backs them (capability-shaped sections, opt-in flags). This helper owns
the subscribe/add/remove/retry contract once so each user is a predicate
plus a factory. Removal goes through the entity registry
(``async_remove`` fires the registry-update event that cleans state and
platform bookkeeping — the HA 2025.1 contract), so a vanished section
truly removes the entity instead of freezing on its last value; an
in-flight registration/removal is retried for a bounded number of ticks
before its in-flight state is cleared so a later tick can add a replacement.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.entity_registry import (
    async_get as async_get_entity_registry,
)

from .services_entities import MAX_RETRY_ATTEMPTS

if TYPE_CHECKING:
    from .coordinator import JetsonCoordinator
    from .entity import JetsonEntity


class PresenceEntitySync:
    """Keeps ONE entity in step with a presence predicate.

    ``present`` is evaluated against the coordinator on every tick; the
    factory builds the entity lazily on the first present tick (so the
    constructor can capture per-entry wiring without an entity yet).
    """

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: JetsonCoordinator,
        add_entities: AddEntitiesCallback,
        *,
        present: Callable[[JetsonCoordinator], bool],
        factory: Callable[[], JetsonEntity],
    ) -> None:
        self._hass = hass
        self._coordinator = coordinator
        self._add_entities = add_entities
        self._present = present
        self._factory = factory
        self._entity: JetsonEntity | None = None
        self._unsub: Callable[[], None] | None = None
        self._add_attempts = 0
        self._removal_attempts = 0

    def subscribe(self) -> None:
        """Listen to coordinator updates and reconcile once now."""
        self._unsub = self._coordinator.async_add_listener(self.sync)
        self.sync()

    def disable(self) -> None:
        """Unsubscribe on entry unload."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    @callback
    def sync(self) -> None:
        """Reconcile the single entity with the predicate's verdict."""
        present = self._present(self._coordinator)
        if present:
            self._removal_attempts = 0
            if self._entity is None:
                self._add_attempts = 0
                self._entity = self._factory()
                self._add_entities([self._entity])
                return
            if self._entity.entity_id is None:
                self._add_attempts += 1
                if self._add_attempts >= MAX_RETRY_ATTEMPTS:
                    # registration never completed — replace the in-flight state
                    self._add_attempts = 0
                    self._entity = self._factory()
                    self._add_entities([self._entity])
            else:
                self._add_attempts = 0
            return
        self._add_attempts = 0
        if self._entity is None:
            self._removal_attempts = 0
            return
        if self._entity.entity_id is None:
            self._removal_attempts += 1
            if self._removal_attempts >= MAX_RETRY_ATTEMPTS:
                # registration never completed — clear state so a later
                # present tick can add a replacement entity
                self._entity = None
                self._removal_attempts = 0
            return
        registry = async_get_entity_registry(self._hass)
        registry.async_remove(self._entity.entity_id)
        self._entity = None
        self._removal_attempts = 0
