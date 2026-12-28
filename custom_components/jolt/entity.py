"""Shared entity base for the Jetson integration.

Every entity of the integration derives from :class:`JetsonEntity`: it binds
the entity to the entry's coordinator, derives a stable ``unique_id``
(``<device_id>-<suffix>``), and exposes the device-registry payload built
from the agent's identity — one device per host, no ``via_device`` hub (repo
AGENTS.md).

Availability deliberately overrides the framework default: entities follow
``JetsonCoordinator.available`` (the 3×interval semantics), NOT the
``CoordinatorEntity`` default ``last_update_success`` — one failed poll must
not darken every sensor.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, Final

from homeassistant.helpers.entity import DeviceInfo, Entity, Undefined
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import DOMAIN
from .coordinator import JetsonCoordinator

if TYPE_CHECKING:
    from . import JetsonRuntimeData  # circular at runtime: __init__ imports us

#: Cluster-group devices only (host devices take their manufacturer from the
#: identity payload).
MANUFACTURER: Final = "NVIDIA"


def product_name_without_manufacturer(name: str, manufacturer: str | None) -> str:
    """The model line names the product ONCE: a leading manufacturer
    token is stripped (the vendor reads under ``by <manufacturer>``
    right below). Legacy payloads without the field fall back to the
    constant's brand."""
    brand = (manufacturer or MANUFACTURER).strip()
    if brand and name.startswith(f"{brand} "):
        return name[len(brand) + 1 :]
    if name.startswith(f"{MANUFACTURER} "):
        return name[len(MANUFACTURER) + 1 :]
    return name


def _board_ids(board: Mapping[str, Any] | None) -> str | None:
    """Join the board section's BoardIDs (``hw_version``).

    The canonical board section serves ``board_ids``; an
    older agent's nested ``hardware.BoardIDs`` passthrough is still
    understood. ``None`` until it arrives either way.
    """
    board_ids = _as_mapping(board).get("board_ids")
    if not isinstance(board_ids, list):
        hardware = _as_mapping(board).get("hardware")
        board_ids = _as_mapping(hardware).get("BoardIDs")
    if not isinstance(board_ids, list):
        return None
    joined = ", ".join(str(board_id) for board_id in board_ids if board_id)
    return joined or None


def _as_mapping(value: Any) -> Mapping[str, Any]:
    """Defensive ``Mapping`` view of a served payload; empty otherwise."""
    return value if isinstance(value, Mapping) else {}


def runtime_data_for(coordinator: Any) -> Any | None:
    """Resolve a coordinator's config-entry runtime data, when bound."""
    entry = getattr(coordinator, "config_entry", None)
    if entry is None:
        return None
    runtime = getattr(entry, "runtime_data", None)
    return runtime if runtime is not None else None


def live_identity(coordinator: Any, fallback: Mapping[str, Any]) -> Mapping[str, Any]:
    """The entry's live runtime identity, falling back to a captured mapping.

    Entities receive the setup-time identity mapping, but runtime identity is
    refreshed on agent notices. Re-read it from the entry's runtime data at
    access time so a stale captured mapping never drives device info.
    """
    runtime = runtime_data_for(coordinator)
    identity = getattr(runtime, "identity", None)
    return identity if isinstance(identity, Mapping) else fallback


def build_device_info(
    identity: Mapping[str, Any],
    board: Mapping[str, Any] | None,
    device_id: str,
) -> DeviceInfo:
    """Device-registry payload from identity + board section.

    ``name`` = jtop ``Module`` with fallback to ``Model`` (an empty ``Module``
    is never an error) — the ACTUAL PRODUCT NAME, per the device-page
    contract; entity-id slugs are disambiguated from the hostname instead
    (see ``host_prefixed_add``); ``model`` = ``P-Number`` + ``Module``;
    ``sw_version`` = Jetpack / L4T; ``hw_version`` = ``BoardIDs``;
    ``manufacturer`` = the identity's ``manufacturer`` field when the agent
    serves one, else the integration constant — every device this
    integration represents is NVIDIA silicon by construction, and the
    Devices page must not read ``<unknown>``;
    no via hub (one entry per host). Unknown fields stay ``Undefined`` so
    HA omits them and never clears known registry values; with no identity
    name HA leaves ``name`` unset and applies the entry title on creation.
    """
    module = identity.get("module") or None
    model = identity.get("model") or None
    p_number = identity.get("p_number") or None

    sw_parts: list[str] = []
    if jetpack := identity.get("jetpack"):
        sw_parts.append(f"Jetpack {jetpack}")
    if l4t := identity.get("l4t"):
        sw_parts.append(f"L4T {l4t}")

    # The model line names the PRODUCT, never the vendor twice: the
    # manufacturer prefix is stripped from the name (it already reads
    # ``by <manufacturer>`` right under), the unified-memory size rides
    # along (Jetson VRAM == MemTotal, agent ``memory_total_gib``), and the
    # P-number trails when known — ``<name> <vram> <p-number>``.
    name_value = module or model
    name = product_name_without_manufacturer(
        name_value or "",
        identity.get("manufacturer"),
    )
    memory_gib = identity.get("memory_total_gib")
    model_parts = [name]
    if isinstance(memory_gib, int | float) and memory_gib > 0:
        model_parts.append(f"{round(memory_gib)}GB")
    if p_number and p_number not in name:
        model_parts.append(p_number)

    return DeviceInfo(
        identifiers={(DOMAIN, device_id)},
        name=name_value or Undefined,
        manufacturer=identity.get("manufacturer") or MANUFACTURER,
        model=(" ".join(model_parts) if name_value else Undefined),
        serial_number=identity.get("serial") or Undefined,
        sw_version=" / ".join(sw_parts) or Undefined,
        hw_version=_board_ids(board) or Undefined,
    )


class JetsonEntity(CoordinatorEntity[JetsonCoordinator]):
    """Base of every Jetson entity: device info, unique id, availability."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
    ) -> None:
        """Bind to the entry coordinator with a stable ``unique_id``."""
        super().__init__(coordinator)
        self._device_id = device_id
        self._identity = identity
        self._attr_unique_id = f"{device_id}-{suffix}"

    @property
    def live_identity(self) -> Mapping[str, Any]:
        """The entry's live runtime identity (captured fallback for unit fakes)."""
        return live_identity(self.coordinator, self._identity)

    @property
    def device_info(self) -> DeviceInfo:
        """Device payload; ``BoardIDs`` appear once the board section lands."""
        data = self.coordinator.data
        board = data.sections.get("board") if data is not None else None
        return build_device_info(self.live_identity, board, self._device_id)

    @property
    def available(self) -> bool:
        """3×interval coordinator availability — not ``last_update_success``.

               the framework default would mark entities unavailable after a
               single failed poll; the coordinator's window semantics is the contract
        .
        """
        return self.coordinator.available


def host_prefixed_add(
    domain: str,
    runtime: JetsonRuntimeData,  # type-hint only
    add_entities: AddEntitiesCallback,
) -> AddEntitiesCallback:
    """Wrap ``async_add_entities`` with HOSTNAME-prefixed entity-id suggestions.

    Same-board fleets (two identical AGX Orins) produce identical device
    names — the device name MUST stay the actual product name — so the
    entity-id slug is disambiguated by the host instead:
    ``<hostname> <entity name>``. The platform derives the object id from a
    pre-set ``entity_id`` verbatim (``internal_integration_suggested_object_id``
    — no device-name prefix, HA-native conflict suffixing still applies), and
    already-registered entities keep their stable ids: only NEW entities get
    the scheme, so upgrades never rename anything.

    Agents without a ``hostname`` (pre-0.1.2) skip the wrapper: the
    device-name-derived slug remains, which is exactly the legacy behavior.
    """
    hostname = (runtime.identity or {}).get("hostname")
    if not isinstance(hostname, str) or not hostname.strip():
        return add_entities
    host = slugify(hostname.strip())

    def _add(new_entities: Iterable[Entity], update_before_add: bool = False) -> None:
        # Lazy imports: entity.py is imported by both base modules.
        from .cluster import ClusterEntity
        from .services_entities import JetsonServicesEntity

        for entity in new_entities:
            if not isinstance(
                entity, (JetsonEntity, JetsonServicesEntity, ClusterEntity)
            ):
                continue
            name = getattr(entity, "_attr_name", None)
            if not isinstance(name, str) or not name:
                uid = entity._attr_unique_id  # noqa: SLF001
                name = uid.rsplit("-", 1)[-1] if isinstance(uid, str) else "entity"
            entity.entity_id = f"{domain}.{slugify(f'{host} {name}')}"
        add_entities(new_entities, update_before_add)

    return _add
