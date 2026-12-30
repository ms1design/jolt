"""Binary sensor platform for the Jetson integration.

v1 ships two binary entities: the agent-connectivity sensor derived from
coordinator availability (last row — a DIAGNOSTIC category row:
link health, not primary data) and the reboot-required sensor
fed from the last nvpmodel control response(amber mode
transitions demand a reboot; the integration surfaces it, never reboots on
its own initiative; default-enabled). All other telemetry
is sensors (``sensor.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import get_runtime_data
from .cluster import (
    ClusterCandidateBinarySensor,
    ClusterEntitySync,
    ClusterHub,
    parse_cluster_identity,
)
from .control import (
    JetsonControlPanel,
    async_purge_control_entities,
    control_family_enabled,
    enabled_controls,
    get_control_panel,
    resolve_capabilities,
)
from .coordinator import JetsonCoordinator
from .entity import JetsonEntity
from .platform import PlatformContext, device_platform
from .presence import PresenceEntitySync
from .sensors_services import start_llm_registry_sweep
from .services_coordinator import ServerRecord, ServicesCoordinator
from .services_entities import JetsonServicesEntity, ServicesSync, sanitize_kind

# Entity updates read the entry coordinator's cache — no per-entity I/O,
# so the platform never throttles (Silver parallel-updates).
PARALLEL_UPDATES = 0


class AgentConnectivityBinarySensor(JetsonEntity, BinarySensorEntity):
    """Agent reachability, mirrored from coordinator availability.

    This entity is deliberately always available: its *state* is the
    availability signal (``on`` = last success within 3×interval, ``off``
    = agent unreachable), so it must never flip to unavailable itself when
    the coordinator goes stale — that would hide the very failure it
    reports.
    """

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC  # link health
    _attr_translation_key = "agent_connected"

    @property
    def available(self) -> bool:
        """Always available — the state carries the availability signal."""
        return True

    @property
    def is_on(self) -> bool:
        """The coordinator's 3×interval availability.

        ``BinarySensorEntity`` derives its state from ``is_on`` (HA 2025.1
        has no ``native_value`` on binary sensors).
        """
        return self.coordinator.available


class GpuNotDetectedBinarySensor(JetsonEntity, BinarySensorEntity):
    """Ⓓ Diagnostic: the provider reports no usable GPU.

    ``on`` while the live snapshot's capabilities carry
    ``gpu_available: false`` — the latched-GPU case (upstream Thor bug: the
    GPU stays available while NVML reports an empty state) where the gpu
    sensors go unavailable and this names WHY. The
    capability key's presence gates creation at setup; ``is_on`` reads the
    LIVE snapshot, so a latch recovery flips the state without a reload.
    A missing key is unknown, never a problem — no invented diagnostics.
    Disabled by default (diagnostic entity).
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "gpu_not_detected"

    @property
    def is_on(self) -> bool:
        """True while the provider reports the GPU absent/latched."""
        data = self.coordinator.data
        if data is None:
            return False
        capabilities = data.capabilities
        if "gpu_available" not in capabilities:
            return False  # unknown ≠ latched
        return capabilities.get("gpu_available") is not True


class RebootRequiredBinarySensor(JetsonEntity, BinarySensorEntity):
    """Amber flag of the last nvpmodel control response.

    ``on`` while the last power-mode change came back ``requires_reboot``
    (the select carries the same flag as an attribute). A v1 transport never
    re-reads the identity, so the flag persists until the next nvpmodel ack
    replaces it.

    Default-enabled: the flag always has a real value (``off``
    on a healthy device), so a hidden Ⓓ row was a permanently-invisible
    entity — registries created while it was default-disabled are healed by
    the setup-time migration (``_SensorSync._migrate_legacy_entries``).
    DIAGNOSTIC category (it stays enabled —
    category ≠ visibility).
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "reboot_required"

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        panel: JetsonControlPanel,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
    ) -> None:
        """Bind to the entry's control panel (the flag's source)."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._panel = panel

    @property
    def is_on(self) -> bool:
        """The panel's reboot-required flag from the last control response."""
        return self._panel.reboot_required


class ThrottleActiveBinarySensor(JetsonEntity, BinarySensorEntity):
    """Ⓓ Thermal-throttle flag from the agent's health probes.

    ``on`` while any thermal zone sits at/above its trip point (the
    agent's ``throttle_active`` over hwmon/thermal-zone reads — the same
    signal jtop's SYSFS page draws). Presence is keyed on the FLAG, not
    the section: a health payload without trip data never serves
    ``throttle_active``, and a permanently-unknown binary is noise —
    unknown, never a fabricated healthy.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "throttle_active"

    @property
    def is_on(self) -> bool | None:
        """The agent's throttle flag; ``None`` (unavailable) without data."""
        data = self.coordinator.data
        health = data.sections.get("health") if data is not None else None
        if not isinstance(health, Mapping):
            return None
        value = health.get("throttle_active")
        return value if isinstance(value, bool) else None


class HealthBinarySync(PresenceEntitySync):
    """The throttle binary, present while the health flag is served.

    The health block is capability-shaped (boards without the hwmon
    classes serve no section, or serve it without trip zones), so the
    entity cannot be created unconditionally at setup — the generic
    ``PresenceEntitySync`` contract, keyed on the FLAG not the section:
    a health payload with oc/codec only (e.g. a containerized agent)
    never serves ``throttle_active``, and a permanently-unknown binary
    is noise, not presence.
    """

    @staticmethod
    def _health_present(coordinator: JetsonCoordinator) -> bool:
        data = coordinator.data
        health = data.sections.get("health") if data is not None else None
        return isinstance(health, Mapping) and "throttle_active" in health

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: JetsonCoordinator,
        add_entities: AddEntitiesCallback,
        *,
        device_id: str,
        identity: Mapping[str, Any],
    ) -> None:
        super().__init__(
            hass,
            coordinator,
            add_entities,
            present=self._health_present,
            factory=lambda: ThrottleActiveBinarySensor(
                coordinator,
                device_id=device_id,
                identity=identity,
                suffix="throttle_active",
            ),
        )


async def _build(ctx: PlatformContext) -> None:
    """Build the binary sensors (capability-, cluster- and health-gated)."""
    runtime = ctx.runtime
    capabilities = resolve_capabilities(runtime)
    hub = ClusterHub.get(ctx.hass)
    entities: list[JetsonEntity] = [
        AgentConnectivityBinarySensor(
            ctx.coordinator,
            **ctx.entity_kwargs(suffix="agent_connected"),
        )
    ]
    # The Ⓓ "gpu not detected" diagnostic rides
    # the provider's gpu_available capability — entries whose agent never
    # reports it (DGX Spark) never show it.
    if "gpu_available" in capabilities:
        entities.append(
            GpuNotDetectedBinarySensor(
                ctx.coordinator,
                **ctx.entity_kwargs(suffix="gpu_not_detected"),
            )
        )
    # The Ⓓ provisional-grouping prompt lives on Spark
    # hosts only — entries without an identity.cluster section never show it.
    if parse_cluster_identity(runtime.identity) is not None:
        entities.append(
            ClusterCandidateBinarySensor(
                ctx.coordinator,
                hub=hub,
                entry=ctx.entry,
                **ctx.entity_kwargs(),
            )
        )
    # The group's degraded binary — added/removed by the
    # sync on the owner platform of a confirmed cluster (registry pattern).
    cluster_sync = ClusterEntitySync(
        ctx.hass, hub, ctx.entry, kind="binary", add_entities=ctx.add_entities
    )
    cluster_sync.subscribe()
    ctx.entry.async_on_unload(cluster_sync.disable)
    # The reboot flag only exists when nvpmodel is offered(no
    # nvpmodel on DGX OS / unknown boards ⇒ nothing can ever set it).
    nvpmodel_enabled = "nvpmodel" in enabled_controls(capabilities, ctx.entry.options)
    if not nvpmodel_enabled and not control_family_enabled(
        ctx.entry.options, "nvpmodel"
    ):
        async_purge_control_entities(
            ctx.hass,
            ctx.entry,
            ctx.device_id,
            "binary_sensor",
            suffixes=("reboot_required",),
        )
    if nvpmodel_enabled:
        panel = get_control_panel(ctx.hass, ctx.entry)
        reboot_required = RebootRequiredBinarySensor(
            ctx.coordinator,
            panel=panel,
            **ctx.entity_kwargs(suffix="reboot_required"),
        )
        entities.append(reboot_required)
        # The flag flips inside control-response handling (not on a
        # coordinator tick): observe it so the sensor re-renders
        # immediately; forget the observer on unload.
        observer = reboot_required.async_write_ha_state
        panel.observe_reboot_required(observer)
        ctx.entry.async_on_unload(partial(panel.forget_reboot_observer, observer))
    ctx.add_entities(entities)
    # The thermal-throttle binary rides the health section's presence —
    # added when the agent first serves it, removed when it goes away.
    health_sync = HealthBinarySync(
        ctx.hass,
        ctx.coordinator,
        ctx.add_entities,
        device_id=ctx.device_id,
        identity=ctx.identity,
    )
    health_sync.subscribe()
    ctx.entry.async_on_unload(health_sync.disable)
    # The inference-service binary sensors ride the SECOND, slow
    # services coordinator — added/removed with 30 s grace.
    _setup_llm_services(ctx.hass, ctx.entry, ctx.add_entities)


async_setup_entry = device_platform("binary_sensor", _build)


# ------------------------------------------------------ services (llm) --


class LLMServerBinarySensor(JetsonServicesEntity, BinarySensorEntity):
    """One detected inference server: reachability + probe attributes.

    ``on`` while the latest services scan serves the server; attributes carry
    the stable probe detail (port, version, auth_required). Rides the
    services coordinator — a services outage never darkens telemetry.
    """

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(
        self,
        coordinator: ServicesCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        record: ServerRecord,
    ) -> None:
        """Bind the per-server entity (unique id carries the port)."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=f"llm_{sanitize_kind(record.kind)}_{record.port}",
            kind=record.kind,
            port=record.port,
        )
        self._attr_name = f"llm {record.kind} {record.port}"

    @property
    def is_on(self) -> bool:
        """The server is served by the latest scan."""
        return self.record() is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Probe detail of the latest scan (attribute row)."""
        record = self.record()
        if record is None:
            return None
        return {
            "port": record.port,
            "version": record.version,
            "auth_required": record.auth_required,
        }


def _setup_llm_services(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Wiring: keep the llm binary sensors in sync with the services scan."""
    runtime = get_runtime_data(entry)
    coordinator = runtime.services
    if coordinator is None:
        return
    start_llm_registry_sweep(
        hass, entry, coordinator=coordinator, device_id=runtime.device_id
    )

    def factory(record: ServerRecord) -> list[BinarySensorEntity]:
        """One binary sensor per detected server."""
        return [
            LLMServerBinarySensor(
                coordinator,
                device_id=runtime.device_id,
                identity=runtime.identity,
                record=record,
            )
        ]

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
