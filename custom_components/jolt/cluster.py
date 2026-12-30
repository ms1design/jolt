"""DGX Spark cluster grouping.

Membership is *detected* (agent side), grouping is *confirmed* by the
user — never silently invented. This module owns the whole integration-side
lifecycle:

- :class:`ClusterHub` (one per HA instance, in ``hass.data``): member
  registry + mutual-peer candidate matching + options-driven group reconcile.
- :class:`ClusterGroup`: a confirmed cluster — its device registry device
  ``jolt_cluster_<uuid>``, the members' ``via_device`` links, and the
  fan-in coordinator.
- :class:`ClusterGroupCoordinator`: aggregates member coordinator snapshots
  from RESPONSIVE members only — NO device I/O.
- Entity classes: the Ⓓ ``cluster_candidate`` binary on member devices and
  the cluster-device entities (degraded binary + the contract aggregate
  table).
- :func:`async_confirm_cluster` / :func:`async_disband_cluster`: the
  service-level confirm/disband path. The options-flow UI prompt calls
  these; grouping persists as
  ``options[cluster_group] = <uuid>`` on every member entry.

``via_device`` semantics (verified against HA 2025.1.4): the device registry
is the single writer — ``async_update_device(..., via_device_id=...)``
(device_registry.py) sets/clears the link on already-registered member
devices and fires ``device_registry_updated``; entity re-registration never
touches it (``device_info`` without ``via_device`` leaves the field
UNDEFINED ⇒ unchanged).

Known v1 limits (documented, not enforced): "peer gone 24 h" demotion is
agent-side detection — the HA side keeps a group until disband or a member
entry unloads; cluster entities live on the platform of the group's owner
member (smallest ``entry_id``) and re-home on owner unload/re-register.
"""

from __future__ import annotations

import logging
import math
import uuid as uuid_lib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, PERCENTAGE, UnitOfDataRate
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import DeviceInfo, Entity
from homeassistant.helpers.entity_registry import (
    async_get as async_get_entity_registry,
)
from homeassistant.helpers.event import async_call_later

from .const import (
    CLUSTER_DEVICE_PREFIX,
    CONF_CLUSTER_GROUP,
    DOMAIN,
)
from .coordinator import JetsonCoordinator
from .entity import (
    MANUFACTURER,
    JetsonEntity,
    product_name_without_manufacturer,
)
from .sensors_extract import (
    TemperatureZone,
    _fan_records,
    _temperature_zone_records,
)
from .transport import AgentSnapshot

if TYPE_CHECKING:
    from . import JetsonRuntimeData

_LOGGER = logging.getLogger(__name__)

#: The cluster device model string (the name carries the member count).
CLUSTER_MODEL = "DGX Spark"


def cluster_device_name(member_count: int) -> str:
    """The device name: ``DGX Spark Cluster (<N> members)``."""
    return f"DGX Spark Cluster ({member_count} members)"


def cluster_device_identifier(group_uuid: str) -> tuple[str, str]:
    """Device-registry identifier of one cluster device."""
    return (DOMAIN, f"{CLUSTER_DEVICE_PREFIX}{group_uuid}")


# ------------------------------------------------------------- identity parse --


@dataclass(frozen=True, slots=True)
class ClusterIdentity:
    """The ``cluster`` section of an agent identity payload ."""

    score: int
    peers: tuple[str, ...]
    eligible: bool


def _shares_fabric(peers_a: Sequence[str], peers_b: Sequence[str]) -> bool:
    """True when any two peer addresses share a /24 — one cluster fabric."""

    def prefixes(ips: Sequence[str]) -> set[str]:
        out = set()
        for ip in ips:
            parts = str(ip).split(".")
            if len(parts) == 4:
                out.add(".".join(parts[:3]))
        return out

    return bool(prefixes(peers_a) & prefixes(peers_b))


def parse_cluster_identity(identity: Mapping[str, Any]) -> ClusterIdentity | None:
    """Typed view of ``identity.cluster``; ``None`` when absent/garbage.

    Non-Spark hosts never carry the key (agent-side family gate), so
    ``None`` doubles as "this entry has no cluster story".
    """
    raw = identity.get("cluster")
    if not isinstance(raw, dict):
        return None
    score_raw = raw.get("score")
    score = (
        score_raw
        if isinstance(score_raw, int) and not isinstance(score_raw, bool)
        else 0
    )
    peers_raw = raw.get("peers")
    peers = (
        tuple(peer for peer in peers_raw if isinstance(peer, str) and peer)
        if isinstance(peers_raw, list)
        else ()
    )
    return ClusterIdentity(score=score, peers=peers, eligible=bool(raw.get("eligible")))


def _qsfp_interfaces(identity: Mapping[str, Any]) -> tuple[str, ...]:
    """Cluster-signal QSFP interfaces (speed==200000 by the signal's definition)."""
    raw = identity.get("cluster")
    if not isinstance(raw, dict):
        return ()
    signals = raw.get("signals")
    if not isinstance(signals, dict):
        return ()
    interfaces = signals.get("qsfp_200g_link")
    if not isinstance(interfaces, list):
        return ()
    return tuple(name for name in interfaces if isinstance(name, str) and name)


def _qsfp_links(identity: Mapping[str, Any]) -> tuple[QsfpLink, ...]:
    """Per-link detail from the agent's cluster signals (agent ≥ links)."""
    raw = identity.get("cluster")
    if not isinstance(raw, dict):
        return ()
    signals = raw.get("signals")
    if not isinstance(signals, dict):
        return ()
    links_raw = signals.get("qsfp_links")
    if not isinstance(links_raw, list):
        return ()
    links: list[QsfpLink] = []
    for entry in links_raw:
        if not isinstance(entry, dict):
            continue
        name = entry.get("interface")
        if not isinstance(name, str) or not name:
            continue
        speed = entry.get("speed_mbps")
        links.append(
            QsfpLink(
                interface=name,
                operstate=entry.get("operstate")
                if isinstance(entry.get("operstate"), str)
                else None,
                speed_mbps=int(speed) if isinstance(speed, (int, float)) else None,
                ib_device=entry.get("ib_device")
                if isinstance(entry.get("ib_device"), str)
                else None,
                board_id=entry.get("board_id")
                if isinstance(entry.get("board_id"), str)
                else None,
                fw_ver=entry.get("fw_ver")
                if isinstance(entry.get("fw_ver"), str)
                else None,
            )
        )
    return tuple(links)


@dataclass(frozen=True, slots=True)
class ClusterCandidate:
    """One mutual-peer candidate pairing of a member entry."""

    entry_id: str
    title: str
    host: str


# ------------------------------------------------------- snapshot aggregation --


def _mapping(value: Any) -> Mapping[str, Any]:
    """Defensive ``Mapping`` view; non-mappings become empty."""
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> float | None:
    """A finite JSON number as float; bools/non-finite/oversized are ``None``."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if math.isfinite(number) else None
    return None


def _section(snapshot: AgentSnapshot, name: str) -> Mapping[str, Any]:
    """Defensive ``Mapping`` view of one snapshot section."""
    section = snapshot.sections.get(name)
    return section if isinstance(section, dict) else {}


def _median(values: Sequence[float]) -> float | None:
    """Median of numeric values (1 decimal); ``None`` when empty."""
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return round(float(ordered[middle]), 1)
    return round((ordered[middle - 1] + ordered[middle]) / 2.0, 1)


def _zone_temp(
    zones: Mapping[str, TemperatureZone], names: Sequence[str]
) -> float | None:
    """First finite zone reading among the preferred names."""
    for name in names:
        zone = zones.get(name)
        if zone is not None and zone.temp_c is not None:
            return zone.temp_c
    return None


def _temperature_parts(
    snapshot: AgentSnapshot,
) -> tuple[
    float | None,
    float | None,
    str | None,
    float | None,
    float | None,
    float | None,
]:
    """(GPU, CPU, CPU source, hottest, max limit, crit limit) from a snapshot.

    GPU prefers the ``GPU`` zone over the Spark duplicate ``TGPU``; CPU
    prefers ``CPU`` and falls back to the SoC zone ``TSOC`` (source ``soc``).
    Limits are the max finite positive values across all zones.
    """
    zones = _temperature_zone_records(_section(snapshot, "temperature"))
    by_lower = {name.strip().lower(): zone for name, zone in zones.items()}
    gpu = _zone_temp(by_lower, ("gpu", "tgpu"))
    cpu = _zone_temp(by_lower, ("cpu",))
    if cpu is not None:
        cpu_source: str | None = "cpu"
    else:
        cpu = _zone_temp(by_lower, ("tsoc",))
        cpu_source = "soc" if cpu is not None else None
    readings = [zone.temp_c for zone in zones.values() if zone.temp_c is not None]
    max_limits = [
        zone.max_temp_c for zone in zones.values() if zone.max_temp_c is not None
    ]
    crit_limits = [
        zone.crit_temp_c for zone in zones.values() if zone.crit_temp_c is not None
    ]
    return (
        gpu,
        cpu,
        cpu_source,
        max(readings) if readings else None,
        max(max_limits) if max_limits else None,
        max(crit_limits) if crit_limits else None,
    )


def _fan_parts(snapshot: AgentSnapshot) -> tuple[float | None, float | None]:
    """(median RPM, median PWM %) from the member's fan section."""
    records = _fan_records(_section(snapshot, "fan"))
    rpms = [record.rpm for record in records if record.rpm is not None]
    pwms = [record.pwm_percent for record in records if record.pwm_percent is not None]
    return _median(rpms), _median(pwms)


def _mib_to_gib(mib: float | None) -> float | None:
    """MiB → GiB, None-preserving (memory entities render GiB, agent MiB)."""
    return None if mib is None else mib / 1024.0


def _cpu_percent(snapshot: AgentSnapshot) -> float | None:
    """Total CPU utilization: jtop ``total.user`` or the Spark per-core mean."""
    cpu = _section(snapshot, "cpu")
    total = cpu.get("total")
    if isinstance(total, dict):
        if (user := _number(total.get("user"))) is not None:
            return user
    per_core = [
        value
        for core in cpu.values()
        if isinstance(core, dict) and (value := _number(core.get("user"))) is not None
    ]
    return sum(per_core) / len(per_core) if per_core else None


def _gpu_percent(snapshot: AgentSnapshot) -> float | None:
    """GPU load: the Spark flat ``load`` or the first jtop GPU record."""
    gpu = _section(snapshot, "gpu")
    if (load := _number(gpu.get("load"))) is not None:
        return load
    for entry in gpu.values():
        if isinstance(entry, dict):
            status = entry.get("status")
            if isinstance(status, dict):
                return _number(status.get("load"))
    return None


def _memory_mib(snapshot: AgentSnapshot) -> tuple[float | None, float | None]:
    """(RAM used, RAM total) in MiB — jtop KB pools or the Spark flat record."""
    memory = _section(snapshot, "memory")
    ram = memory.get("RAM")
    if isinstance(ram, dict):
        used, total = _number(ram.get("used")), _number(ram.get("tot"))
        return (
            None if used is None else used / 1024.0,
            None if total is None else total / 1024.0,
        )
    return _number(memory.get("used_mib")), _number(memory.get("total_mib"))


def _power_parts(
    snapshot: AgentSnapshot,
) -> tuple[float | None, float | None, float | None]:
    """(total W, GPU-rail W, CPU-rail W) from the member power section.

    Mirrors the sensor entity's canonical parse: ``total_w`` wins, the
    legacy jtop ``tot`` dict is the fallback; rails come from the
    ``rails`` map (verbatim names — ``VDD_GPU``, ``VDD_CPU_SOC_MSS``, …)
    with the legacy ``rail`` dict shape understood. GPU/CPU are the SUM of
    classified rails — a combined ``VDD_CPU_GPU_CV`` rail is allocated once
    (GPU) and never double-counted; the DGX Spark serves no rails (nvidia-smi
    total only) → both None, the cluster sums simply skip them.
    """
    power = _section(snapshot, "power")
    total: float | None = None
    if "total_w" in power:
        total = _number(power.get("total_w"))
    rails_raw = power.get("rails")
    if isinstance(rails_raw, dict):
        rails = {str(name): _number(value) for name, value in rails_raw.items()}
    else:
        rails = {}
        legacy_rails = power.get("rail")
        if isinstance(legacy_rails, dict):
            rails = {
                str(name): _number(_mapping(rail).get("power"))
                for name, rail in legacy_rails.items()
            }
        if total is None:
            total = _number(_mapping(power.get("tot")).get("power"))
    gpu = _rail_sum(rails, "GPU")
    cpu = _rail_sum(rails, "CPU")
    return total, gpu, cpu


def _rail_category(name: str) -> str | None:
    """Explicit rail bucket: a combined CPU+GPU rail belongs to GPU only.

    ``VDD_CPU_GPU_CV`` carries both tokens; checking GPU first allocates it
    once (to GPU) so neither aggregate double-counts the shared rail.
    """
    upper = name.upper()
    if "GPU" in upper:
        return "GPU"
    if "CPU" in upper:
        return "CPU"
    return None


def _rail_sum(rails: Mapping[str, float | None], token: str) -> float | None:
    """Sum of one rail bucket; combined CPU/GPU rails are counted once."""
    want = token.upper()
    values: list[float] = []
    for name, value in rails.items():
        if value is None:
            continue
        category = _rail_category(name)
        if category is not None:
            if category == want:
                values.append(value)
        elif want in name.upper():
            values.append(value)
    return sum(values) if values else None


@dataclass(frozen=True, slots=True)
class QsfpLink:
    """One member interconnect link — read-only sysfs/IB sysfs facts."""

    interface: str
    operstate: str | None
    speed_mbps: int | None
    ib_device: str | None
    board_id: str | None
    fw_ver: str | None


@dataclass(frozen=True, slots=True)
class MemberStat:
    """One member's contribution to the aggregate — ``None``s are skipped."""

    entry_id: str
    title: str
    host: str
    online: bool
    cpu_percent: float | None
    gpu_percent: float | None
    mem_used_mib: float | None
    mem_total_mib: float | None
    total_power_w: float | None = None
    gpu_power_w: float | None = None
    cpu_power_w: float | None = None
    hostname: str | None = None
    qsfp_interfaces: tuple[str, ...] = ()
    qsfp_links: tuple[QsfpLink, ...] = ()
    gpu_temperature_c: float | None = None
    cpu_temperature_c: float | None = None
    cpu_temperature_source: str | None = None
    max_temperature_c: float | None = None
    max_temp_c: float | None = None
    crit_temp_c: float | None = None
    fan_rpm: float | None = None
    fan_percent: float | None = None


@dataclass(frozen=True, slots=True)
class ClusterSnapshot:
    """Aggregate state of a confirmed cluster(pure computation).

    Aggregates compute from RESPONSIVE members only; ``members_online``
    carries the truth about the rest (the availability rule).
    """

    members: tuple[MemberStat, ...]

    @property
    def live(self) -> tuple[MemberStat, ...]:
        """The responsive members — the only aggregate inputs."""
        return tuple(member for member in self.members if member.online)

    @property
    def degraded(self) -> bool:
        """Any member unreachable (coordinator not available = >2 intervals stale)."""
        return any(not member.online for member in self.members)

    def _live_values(self, field: str) -> list[float]:
        return [
            float(value)
            for member in self.live
            if (value := getattr(member, field)) is not None
        ]

    def _median_of(self, field: str) -> float | None:
        return _median(self._live_values(field))

    def _min_of(self, field: str) -> float | None:
        values = self._live_values(field)
        return min(values) if values else None

    def _max_of(self, field: str) -> float | None:
        values = self._live_values(field)
        return max(values) if values else None

    def _positive_max(self, field: str) -> float | None:
        values = [
            value
            for value in self._live_values(field)
            if math.isfinite(value) and value > 0
        ]
        return max(values) if values else None

    def _per_member_values(
        self, field: str, *, with_source: bool = False
    ) -> dict[str, dict[str, Any]]:
        attrs: dict[str, dict[str, Any]] = {}
        for member in self.members:
            value = getattr(member, field)
            entry: dict[str, Any] = {
                "hostname": member.hostname,
                "value": float(value) if member.online and value is not None else None,
            }
            if with_source:
                entry["source"] = (
                    member.cpu_temperature_source if member.online else None
                )
            attrs[member.title] = entry
        return attrs

    @property
    def cpu_avg(self) -> float | None:
        values = self._live_values("cpu_percent")
        return round(sum(values) / len(values), 1) if values else None

    @property
    def cpu_max(self) -> float | None:
        values = self._live_values("cpu_percent")
        return max(values) if values else None

    @property
    def cpu_per_member(self) -> dict[str, float]:
        return {
            member.title: float(value)
            for member in self.live
            if (value := member.cpu_percent) is not None
        }

    @property
    def gpu_avg(self) -> float | None:
        values = self._live_values("gpu_percent")
        return round(sum(values) / len(values), 1) if values else None

    @property
    def gpu_max(self) -> float | None:
        values = self._live_values("gpu_percent")
        return max(values) if values else None

    @property
    def gpu_per_member(self) -> dict[str, float]:
        return {
            member.title: float(value)
            for member in self.live
            if (value := member.gpu_percent) is not None
        }

    @property
    def mem_used_sum_mib(self) -> float | None:
        values = self._live_values("mem_used_mib")
        return sum(values) if values else None

    @property
    def mem_total_sum_mib(self) -> float | None:
        values = self._live_values("mem_total_mib")
        return sum(values) if values else None

    @property
    def mem_percent(self) -> float | None:
        used, total = self.mem_used_sum_mib, self.mem_total_sum_mib
        if used is None or not total:
            return None
        return round(100.0 * used / total, 1)

    @property
    def mem_per_member(self) -> dict[str, float]:
        return {
            member.title: float(value)
            for member in self.live
            if (value := member.mem_used_mib) is not None
        }

    @property
    def gpu_power_sum_w(self) -> float | None:
        values = self._live_values("gpu_power_w")
        return sum(values) if values else None

    @property
    def total_power_sum_w(self) -> float | None:
        values = self._live_values("total_power_w")
        return sum(values) if values else None

    @property
    def cpu_power_sum_w(self) -> float | None:
        values = self._live_values("cpu_power_w")
        return sum(values) if values else None

    @property
    def online_count(self) -> int:
        return sum(1 for member in self.members if member.online)

    @property
    def offline_titles(self) -> list[str]:
        return [member.title for member in self.members if not member.online]

    @property
    def gpu_temperature_median(self) -> float | None:
        return self._median_of("gpu_temperature_c")

    @property
    def gpu_temperature_min(self) -> float | None:
        return self._min_of("gpu_temperature_c")

    @property
    def gpu_temperature_max(self) -> float | None:
        return self._max_of("gpu_temperature_c")

    @property
    def gpu_temperature_per_member(self) -> dict[str, dict[str, Any]]:
        return self._per_member_values("gpu_temperature_c")

    @property
    def cpu_temperature_median(self) -> float | None:
        return self._median_of("cpu_temperature_c")

    @property
    def cpu_temperature_min(self) -> float | None:
        return self._min_of("cpu_temperature_c")

    @property
    def cpu_temperature_max(self) -> float | None:
        return self._max_of("cpu_temperature_c")

    @property
    def cpu_temperature_per_member(self) -> dict[str, dict[str, Any]]:
        return self._per_member_values("cpu_temperature_c", with_source=True)

    @property
    def max_temperature_median(self) -> float | None:
        return self._median_of("max_temperature_c")

    @property
    def max_temperature_min(self) -> float | None:
        return self._min_of("max_temperature_c")

    @property
    def max_temperature_max(self) -> float | None:
        return self._max_of("max_temperature_c")

    @property
    def max_temperature_per_member(self) -> dict[str, dict[str, Any]]:
        return self._per_member_values("max_temperature_c")

    @property
    def fan_rpm_median(self) -> float | None:
        return self._median_of("fan_rpm")

    @property
    def fan_rpm_min(self) -> float | None:
        return self._min_of("fan_rpm")

    @property
    def fan_rpm_max(self) -> float | None:
        return self._max_of("fan_rpm")

    @property
    def fan_rpm_per_member(self) -> dict[str, dict[str, Any]]:
        return self._per_member_values("fan_rpm")

    @property
    def fan_percent_median(self) -> float | None:
        return self._median_of("fan_percent")

    @property
    def fan_percent_min(self) -> float | None:
        return self._min_of("fan_percent")

    @property
    def fan_percent_max(self) -> float | None:
        return self._max_of("fan_percent")

    @property
    def fan_percent_per_member(self) -> dict[str, dict[str, Any]]:
        return self._per_member_values("fan_percent")

    @property
    def temperature_limit_c(self) -> float | None:
        return self._positive_max("max_temp_c")

    @property
    def crit_limit_c(self) -> float | None:
        return self._positive_max("crit_temp_c")


def build_member_stat(
    member_entry_id: str,
    title: str,
    host: str,
    coordinator: JetsonCoordinator,
    identity: Mapping[str, Any],
) -> MemberStat:
    """One member's stat from its coordinator + identity — never raises."""
    qsfp = _qsfp_interfaces(identity)
    links = _qsfp_links(identity)
    raw_hostname = identity.get("hostname")
    hostname = (
        raw_hostname.strip()
        if isinstance(raw_hostname, str) and raw_hostname.strip()
        else None
    )
    snapshot = coordinator.data
    if not coordinator.available or snapshot is None:
        return MemberStat(
            entry_id=member_entry_id,
            title=title,
            host=host,
            online=False,
            cpu_percent=None,
            gpu_percent=None,
            mem_used_mib=None,
            mem_total_mib=None,
            total_power_w=None,
            gpu_power_w=None,
            cpu_power_w=None,
            hostname=hostname,
            qsfp_interfaces=qsfp,
            qsfp_links=links,
        )
    used_mib, total_mib = _memory_mib(snapshot)
    total_w, gpu_w, cpu_w = _power_parts(snapshot)
    gpu_temperature, cpu_temperature, cpu_source, max_temperature, max_limit, crit = (
        _temperature_parts(snapshot)
    )
    fan_rpm, fan_percent = _fan_parts(snapshot)
    return MemberStat(
        entry_id=member_entry_id,
        title=title,
        host=host,
        online=True,
        cpu_percent=_cpu_percent(snapshot),
        gpu_percent=_gpu_percent(snapshot),
        mem_used_mib=used_mib,
        mem_total_mib=total_mib,
        total_power_w=total_w,
        gpu_power_w=gpu_w,
        cpu_power_w=cpu_w,
        hostname=hostname,
        qsfp_interfaces=qsfp,
        qsfp_links=links,
        gpu_temperature_c=gpu_temperature,
        cpu_temperature_c=cpu_temperature,
        cpu_temperature_source=cpu_source,
        max_temperature_c=max_temperature,
        max_temp_c=max_limit,
        crit_temp_c=crit,
        fan_rpm=fan_rpm,
        fan_percent=fan_percent,
    )


# ------------------------------------------------------------- group runtime --


class ClusterGroupCoordinator:
    """Fan-in coordinator over member coordinators — NO device I/O.

    The minimal surface the cluster entities rely on: a ``data`` snapshot and
    listener registration (the contract coordinator entities consume, minus
    the update machinery — there is nothing to poll; member coordinator
    updates drive recomputation).
    """

    def __init__(self) -> None:
        """Start with no snapshot (a formed group computes one immediately)."""
        self.data: ClusterSnapshot | None = None
        self._listeners: list[Callable[[], None]] = []

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Register a listener; returns its removal callback."""
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    @callback
    def async_update_listeners(self) -> None:
        """Notify every listener of the current snapshot."""
        for listener in list(self._listeners):
            listener()

    @callback
    def set_snapshot(self, snapshot: ClusterSnapshot | None) -> None:
        """Publish a new aggregate and wake the listeners only when changed."""
        if snapshot == self.data:
            return
        self.data = snapshot
        self.async_update_listeners()


class ClusterMember:
    """One loaded config entry participating in cluster grouping."""

    def __init__(self, entry: ConfigEntry, runtime: JetsonRuntimeData) -> None:
        """Capture the member facts; identity stays a live view of runtime."""
        self._runtime = runtime
        self.entry = entry
        self.coordinator: JetsonCoordinator = runtime.coordinator
        self.device_id: str = runtime.device_id
        self.host: str = str(entry.data[CONF_HOST])
        self.title: str = entry.title

    @property
    def entry_id(self) -> str:
        """The registry key of this member."""
        return self.entry.entry_id

    @property
    def identity(self) -> Mapping[str, Any]:
        """Live identity view (the runtime refreshes it in place on notices)."""
        return self._runtime.identity

    @property
    def group_uuid(self) -> str | None:
        """This member's confirmed group (``options``), or ``None``."""
        value = self.entry.options.get(CONF_CLUSTER_GROUP)
        return value if isinstance(value, str) and value else None


class ClusterGroup:
    """A confirmed cluster: device, via_device links, fan-in aggregation."""

    def __init__(
        self, hass: HomeAssistant, group_uuid: str, members: list[ClusterMember]
    ) -> None:
        """Form the group: device + via_device + coordinator fan-in."""
        self._hass = hass
        self.uuid = group_uuid
        self.members: dict[str, ClusterMember] = {
            member.entry_id: member for member in members
        }
        self.coordinator = ClusterGroupCoordinator()
        self._device_id: str | None = None
        self._coordinator_unsubs: dict[str, Callable[[], None]] = {}
        self._global_unsubs: list[Callable[[], None]] = []
        self._via_heal: Callable[[], None] | None = None
        self._form()

    @property
    def member_count(self) -> int:
        """Number of member entries in the group."""
        return len(self.members)

    @property
    def device_id(self) -> str | None:
        """Registry device id owned by this group (if any)."""
        return self._device_id

    def is_owner(self, entry_id: str) -> bool:
        """Whether this entry hosts the group's entities (smallest entry_id)."""
        return bool(self.members) and min(self.members) == entry_id

    def _ordered_members(self) -> list[ClusterMember]:
        return [self.members[key] for key in sorted(self.members)]

    @property
    def device_model(self) -> str:
        """``<product name> Cluster`` -- the primary member's identity
        model, manufacturer prefix stripped (shared
        ``product_name_without_manufacturer`` -- the device-info contract:
        the vendor reads once, under ``by <manufacturer>``), Cluster
        suffix appended. Members of one group are the same board by
        construction, so the primary's identity stands for all."""
        identity = self._ordered_members()[0].identity
        raw = identity.get("model") or identity.get("module")
        product = (
            product_name_without_manufacturer(raw.strip(), identity.get("manufacturer"))
            if isinstance(raw, str) and raw.strip()
            else None
        )
        return f"{product} Cluster" if product else CLUSTER_MODEL

    def _ensure_device(self) -> str:
        """Get or create the cluster device, updating owner/name/model."""
        ordered = self._ordered_members()
        primary = ordered[0]
        registry = dr.async_get(self._hass)
        identifier = cluster_device_identifier(self.uuid)
        name = cluster_device_name(self.member_count)
        model = self.device_model
        devices = registry.async_get_devices(identifiers={identifier})
        device = devices[0] if devices else None
        if device is None:
            device = registry.async_get_or_create(
                config_entry_id=primary.entry.entry_id,
                identifiers={identifier},
                name=name,
                manufacturer=MANUFACTURER,
                model=model,
            )
        else:
            updates: dict[str, Any] = {}
            if device.config_entry_id != primary.entry.entry_id:
                updates["new_config_entry_id"] = primary.entry.entry_id
            if device.name != name:
                updates["name"] = name
            if device.model != model:
                updates["model"] = model
            if updates:
                updated = registry.async_update_device(device.id, **updates)
                if updated is not None:
                    device = updated
        self._device_id = device.id
        return device.id

    def _form(self) -> None:
        ordered = self._ordered_members()
        device_id = self._ensure_device()
        _LOGGER.info(
            "cluster %s formed: device=%s members=%s",
            self.uuid[:8],
            device_id[:8],
            [m.entry_id[:8] for m in ordered],
        )
        for member in ordered:
            self._coordinator_unsubs[member.entry_id] = (
                member.coordinator.async_add_listener(self._member_updated)
            )
        for member in ordered:
            self._set_via_device(member, device_id)
        # Entity registration races the via link: a device_info WITHOUT
        # via_device must leave the field untouched, but registry versions
        # differ on that merge — self-heal instead of assuming. Re-assert
        # on every device-registry touch of a member, plus once after the
        # post-form registration window settles.
        self._global_unsubs.append(
            self._hass.bus.async_listen(
                "device_registry_updated", self._handle_registry_event
            )
        )
        self._via_heal = async_call_later(self._hass, 10, self._enforce_via)
        self._global_unsubs.append(self._via_heal)
        self._recompute()

    @callback
    def rebind(self, members: list[ClusterMember]) -> None:
        """Update membership in place, keeping the device + coordinator."""
        old_members = dict(self.members)
        new_members = {member.entry_id: member for member in members}
        if not new_members:
            return
        self.members = new_members
        for entry_id, old_member in old_members.items():
            new_member = new_members.get(entry_id)
            if new_member is None:
                if (unsub := self._coordinator_unsubs.pop(entry_id, None)) is not None:
                    unsub()
                self._set_via_device(old_member, None)
            elif new_member.coordinator is not old_member.coordinator:
                if (unsub := self._coordinator_unsubs.pop(entry_id, None)) is not None:
                    unsub()
        for entry_id, member in new_members.items():
            if entry_id not in self._coordinator_unsubs:
                self._coordinator_unsubs[entry_id] = (
                    member.coordinator.async_add_listener(self._member_updated)
                )
        device_id = self._ensure_device()
        for member in new_members.values():
            self._set_via_device(member, device_id)
        self._recompute()

    def _member_device_ids(self) -> set[str]:
        registry = dr.async_get(self._hass)
        out: set[str] = set()
        for member in self.members.values():
            device = registry.async_get_device_by_identifier(
                (DOMAIN, member.device_id), member.entry_id
            )
            if device is not None:
                out.add(device.id)
        return out

    @callback
    def _enforce_via(self, *_args: Any) -> None:
        # Re-point any member whose via link drifted from the cluster.
        registry = dr.async_get(self._hass)
        for device_id in self._member_device_ids():
            device = registry.async_get(device_id)
            if device is None or isinstance(device, dr.ChildDeviceEntry):
                continue
            if device.via_device_id == self._device_id:
                continue
            registry.async_update_device(device_id, via_device_id=self._device_id)

    @callback
    def _handle_registry_event(self, event: Event) -> None:
        data = event.data
        if data.get("action") == "remove":
            return
        if data.get("device_id") in self._member_device_ids():
            self._enforce_via()

    def _set_via_device(self, member: ClusterMember, via_device_id: str | None) -> None:
        """Point (or clear, ``None``) the member device at the cluster device.

        Registry-update path: ``async_update_device`` accepts ``via_device_id``
        on HA 2025.1 and fires the registry-updated event the UI follows —
        entity re-registration must never fight this (device_info payloads
        without ``via_device`` leave the field UNDEFINED ⇒ unchanged).
        """
        registry = dr.async_get(self._hass)
        device = registry.async_get_device_by_identifier(
            (DOMAIN, member.device_id), member.entry_id
        )
        if device is not None:
            _LOGGER.info(
                "via set: %s -> %s (entry %s)",
                device.id[:8],
                via_device_id,
                member.entry_id[:8],
            )
            registry.async_update_device(device.id, via_device_id=via_device_id)
        else:
            _LOGGER.warning(
                "via skip: no device for identifier %s entry %s",
                member.device_id,
                member.entry_id[:8],
            )

    def _member_updated(self) -> None:
        """A member coordinator ticked or flipped availability."""
        # The via link loses to entity re-registration races (registry
        # versions differ on whether a via-less device_info clears it) —
        # re-assert on every tick: two dict lookups, change-gated write.
        self._enforce_via()
        self._recompute()

    def _recompute(self) -> None:
        members = tuple(
            build_member_stat(
                member.entry_id,
                member.title,
                member.host,
                member.coordinator,
                member.identity,
            )
            for member in self._ordered_members()
        )
        self.coordinator.set_snapshot(ClusterSnapshot(members))

    def teardown(self) -> None:
        """Drop fan-in + via_device links; the device removal is deferred."""
        for unsub in self._coordinator_unsubs.values():
            unsub()
        self._coordinator_unsubs.clear()
        for unsub in self._global_unsubs:
            unsub()
        self._global_unsubs.clear()
        self._via_heal = None
        for member in self._ordered_members():
            self._set_via_device(member, None)
        self.coordinator.set_snapshot(None)

    def remove_device(self) -> None:
        """Remove the cluster device from the registry (after entity cleanup)."""
        if self._device_id is None:
            return
        registry = dr.async_get(self._hass)
        if any(device.id == self._device_id for device in registry.devices):
            registry.async_remove_device(self._device_id)
        self._device_id = None


# ------------------------------------------------------------------- the hub --


class ClusterHub:
    """Registry lifecycle: members, candidates, options-driven groups.

       Stored under ``hass.data[DOMAIN]["cluster_hub"]``. Every mutation runs
    :meth:`_reconcile`, which is idempotent: groups exist exactly when >=2
       loaded members share ``options[cluster_group]``.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Empty registry."""
        self._hass = hass
        self._members: dict[str, ClusterMember] = {}
        self._groups: dict[str, ClusterGroup] = {}
        self._change_listeners: list[Callable[[], None]] = []

    @classmethod
    def get(cls, hass: HomeAssistant) -> ClusterHub:
        """The instance hub, created on first use."""
        store: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
        hub = store.get("cluster_hub")
        if not isinstance(hub, cls):
            hub = cls(hass)
            store["cluster_hub"] = hub
        return hub

    # -- lifecycle ----------------------------------------------------------

    @callback
    def register(self, entry: ConfigEntry, runtime: JetsonRuntimeData) -> None:
        """Add a loaded entry; groups re-form from the options view."""
        self._members[entry.entry_id] = ClusterMember(entry, runtime)
        self._reconcile()

    @callback
    def unregister(self, entry_id: str) -> None:
        """Drop a member (unload/removal); groups re-reconcile."""
        self._members.pop(entry_id, None)
        self._reconcile()

    def group_for(self, entry_id: str) -> ClusterGroup | None:
        """The group this member belongs to, or ``None``."""
        member = self._members.get(entry_id)
        if member is None or member.group_uuid is None:
            return None
        return self._groups.get(member.group_uuid)

    def candidates_for(self, entry_id: str) -> tuple[ClusterCandidate, ...]:
        """Mutual-peer candidates of one entry(Ⓓ prompt data).

        A candidate needs BOTH directions (A's peers reference B's host AND
        vice versa) — a solo Spark whose peers name an unconfigured host gets
        no prompt (the contract false-positive gate). Entries already in a
        confirmed group never re-prompt.
        """
        member = self._members.get(entry_id)
        if member is None or member.group_uuid is not None:
            return ()
        mine = parse_cluster_identity(member.identity)
        if mine is None:
            return ()
        candidates: list[ClusterCandidate] = []
        for other_id, other in self._members.items():
            if other_id == entry_id:
                continue
            theirs = parse_cluster_identity(other.identity)
            if theirs is None:
                continue
            if member.host in theirs.peers and other.host in mine.peers:
                candidates.append(
                    ClusterCandidate(
                        entry_id=other_id,
                        title=other.title,
                        host=other.host,
                    )
                )
            elif _shares_fabric(mine.peers, theirs.peers):
                # Fabric-subnet fallback: entries reach their agents via the
                # LAN/mgmt address, while the peers lists carry the point-to
                # -point fabric /32s — the literal-host gate above can never
                # fire on the standard topology. Same-subnet peer lists mean
                # both agents sit on ONE cluster fabric; the prompt stays
                # confirm-gated, so this only widens the candidate pool.
                candidates.append(
                    ClusterCandidate(
                        entry_id=other_id, title=other.title, host=other.host
                    )
                )
        return tuple(candidates)

    # -- change notification -------------------------------------------------

    @callback
    def async_add_change_listener(
        self, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Listen for registry/group changes; returns the removal callback."""
        self._change_listeners.append(listener)

        def _remove() -> None:
            if listener in self._change_listeners:
                self._change_listeners.remove(listener)

        return _remove

    @callback
    def _fire_change(self) -> None:
        for listener in list(self._change_listeners):
            listener()

    # -- reconcile ------------------------------------------------------------

    def _desired_groups(self) -> dict[str, list[ClusterMember]]:
        """Options view: uuid -> members, only groups with >=2 members."""
        by_uuid: dict[str, list[ClusterMember]] = {}
        for member in self._members.values():
            if (uuid := member.group_uuid) is not None:
                by_uuid.setdefault(uuid, []).append(member)
        return {uuid: members for uuid, members in by_uuid.items() if len(members) >= 2}

    @callback
    def _reconcile(self) -> None:
        """Form/dissolve groups to match the options view (idempotent)."""
        desired = self._desired_groups()
        torn_down: list[ClusterGroup] = []
        for uuid, group in list(self._groups.items()):
            want = desired.get(uuid)
            if want is None:
                group.teardown()
                del self._groups[uuid]
                torn_down.append(group)
            elif {m.entry_id for m in want} != set(group.members):
                group.rebind(want)
        for uuid, members in desired.items():
            if uuid not in self._groups:
                self._groups[uuid] = ClusterGroup(self._hass, uuid, members)
        # Entity syncs reconcile (remove/add) while old devices still exist…
        self._fire_change()
        # …then the dissolved devices go away — never one still claimed by a
        # live group (same-uuid membership edits reused the device in place).
        for group in torn_down:
            if any(
                live.device_id is not None and live.device_id == group.device_id
                for live in self._groups.values()
            ):
                continue
            group.remove_device()


# ------------------------------------------------------------------- entities --


class ClusterEntity(Entity):
    """Base of the cluster-device entities (table).

    Entities bind to the group's fan-in coordinator, live on the cluster
    device, and carry stable unique ids ``cluster-<uuid>-<suffix>`` — the
    ids never depend on names (acceptance: stable across renames).
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    # Dynamic per-member/min/max blobs feed the cluster card live and are
    # excluded from the recorder's stored attribute blob.
    _unrecorded_attributes = frozenset({"per_member", "min", "max"})

    def __init__(self, group: ClusterGroup, suffix: str) -> None:
        """Bind to a group; the unique id derives from uuid + suffix."""
        self._group = group
        self._coordinator_unsub: Callable[[], None] | None = None
        self._attr_unique_id = f"cluster-{group.uuid}-{suffix}"

    @property
    def device_info(self) -> DeviceInfo:
        """The cluster device (the hub owns its name — no name here)."""
        return DeviceInfo(
            identifiers={cluster_device_identifier(self._group.uuid)},
            manufacturer=MANUFACTURER,
            model=self._group.device_model,
        )

    @property
    def available(self) -> bool:
        """Existence is availability: hide/show is the sync's job (registry)."""
        return True

    async def async_added_to_hass(self) -> None:
        """Re-render on every aggregate change."""
        await super().async_added_to_hass()
        self._coordinator_unsub = self._group.coordinator.async_add_listener(
            self.async_write_ha_state
        )
        self.async_on_remove(self._detach_coordinator)

    @callback
    def _detach_coordinator(self) -> None:
        if self._coordinator_unsub is not None:
            self._coordinator_unsub()
            self._coordinator_unsub = None

    @callback
    def async_rebind_group(self, group: ClusterGroup) -> None:
        """Follow a group/coordinator swap without touching registry ids."""
        if group is self._group:
            return
        was_attached = self._coordinator_unsub is not None
        self._detach_coordinator()
        self._group = group
        if was_attached:
            self._coordinator_unsub = group.coordinator.async_add_listener(
                self.async_write_ha_state
            )
            self.async_write_ha_state()

    @property
    def _snapshot(self) -> ClusterSnapshot | None:
        return self._group.coordinator.data


class ClusterCpuUtilizationSensor(ClusterEntity, SensorEntity):
    """Cluster CPU utilization — avg with max + per-member attrs."""

    _attr_translation_key = "cpu_utilization"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the cpu aggregate."""
        super().__init__(group, "cpu_utilization")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return snapshot.cpu_avg if snapshot is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        return {"max": snapshot.cpu_max, "per_member": snapshot.cpu_per_member}


class ClusterGpuUtilizationSensor(ClusterEntity, SensorEntity):
    """Cluster GPU utilization — avg with max + per-member attrs."""

    _attr_translation_key = "gpu_utilization"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the gpu aggregate."""
        super().__init__(group, "gpu_utilization")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return snapshot.gpu_avg if snapshot is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        return {"max": snapshot.gpu_max, "per_member": snapshot.gpu_per_member}


class ClusterMemoryUsedSensor(ClusterEntity, SensorEntity):
    """Cluster memory used — sum GiB + per-member/total/percent attrs.

    The aggregation math stays MiB (agent contract); the entity converts
    at the border — the unit the user sees is GiB, everywhere.
    """

    _attr_translation_key = "memory_used"
    _attr_native_unit_of_measurement = "GiB"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the memory aggregate."""
        super().__init__(group, "memory_used")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return _mib_to_gib(snapshot.mem_used_sum_mib) if snapshot is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        return {
            "per_member": {
                name: _mib_to_gib(mib) for name, mib in snapshot.mem_per_member.items()
            },
            "total_gib": _mib_to_gib(snapshot.mem_total_sum_mib),
            "percent": snapshot.mem_percent,
        }


class ClusterTotalPowerSensor(ClusterEntity, SensorEntity):
    """Cluster total power — the members' onboard module/GPU draw, summed W.

    The hero-grade number: canonical agent totals (jtop ``tot`` on Jetson,
    ``nvidia-smi power.draw`` on DGX Spark); the GPU/CPU rails sum into
    their own entities where the hardware serves them.
    """

    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = "W"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "total_power"
    _attr_suggested_display_precision = 1

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the total-power aggregate."""
        super().__init__(group, "total_power")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return snapshot.total_power_sum_w if snapshot is not None else None


class ClusterCpuPowerSensor(ClusterEntity, SensorEntity):
    """Cluster CPU-rail power — sum W, only when members serve rails.

    Jetson rails (``VDD_CPU_*``) sum per member; DGX Spark serves no rails
    (nvidia-smi total only) → the entity exists only when at least one
    responsive member reports (see the sync hide rule).
    """

    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = "W"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "cpu_power"
    _attr_suggested_display_precision = 1

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the CPU-power aggregate."""
        super().__init__(group, "cpu_power")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return snapshot.cpu_power_sum_w if snapshot is not None else None


class ClusterGpuPowerSensor(ClusterEntity, SensorEntity):
    """Cluster GPU power — sum W from the responsive members' GPU rails.

    Rail-backed on Jetson (``VDD_GPU``); DGX Spark members report no rails
    (the nvidia-smi draw is board-level) and are skipped by the sum — the
    total-power entity carries the always-there number.
    """

    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = "W"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "gpu_power"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the power aggregate."""
        super().__init__(group, "gpu_power")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return snapshot.gpu_power_sum_w if snapshot is not None else None


class ClusterGpuTemperatureSensor(ClusterEntity, SensorEntity):
    """Cluster GPU temperature — median °C across live members.

    Per-member attrs follow the interconnect join contract (title → hostname +
    value); the thermal limit attrs carry the highest positive limits reported
    by any live member as the cluster gauge scale.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = "°C"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_translation_key = "gpu_temperature"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the GPU-temperature aggregate."""
        super().__init__(group, "gpu_temperature")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return snapshot.gpu_temperature_median if snapshot is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        return {
            "min": snapshot.gpu_temperature_min,
            "max": snapshot.gpu_temperature_max,
            "per_member": snapshot.gpu_temperature_per_member,
            "max_temp_c": snapshot.temperature_limit_c,
            "crit_temp_c": snapshot.crit_limit_c,
        }


class ClusterCpuTemperatureSensor(ClusterEntity, SensorEntity):
    """Cluster CPU temperature — median °C across live members.

    Per-member entries carry the ``source`` row (``cpu`` for a dedicated CPU
    zone, ``soc`` for the SoC fallback) alongside hostname and value.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = "°C"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_translation_key = "cpu_temperature"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the CPU-temperature aggregate."""
        super().__init__(group, "cpu_temperature")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return snapshot.cpu_temperature_median if snapshot is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        return {
            "min": snapshot.cpu_temperature_min,
            "max": snapshot.cpu_temperature_max,
            "per_member": snapshot.cpu_temperature_per_member,
            "max_temp_c": snapshot.temperature_limit_c,
            "crit_temp_c": snapshot.crit_limit_c,
        }


class ClusterMaxTemperatureSensor(ClusterEntity, SensorEntity):
    """Cluster max temperature — hottest zone reading of the hottest member.

    State is the maximum across live members' hottest-zone readings. Attrs
    carry ``min`` (least-hot member's hottest-zone reading), ``max`` (the same
    value as the state), per-member values and the aggregate thermal limits.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = "°C"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_translation_key = "max_temperature"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the max-temperature aggregate."""
        super().__init__(group, "max_temperature")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return snapshot.max_temperature_max if snapshot is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        return {
            "min": snapshot.max_temperature_min,
            "max": snapshot.max_temperature_max,
            "per_member": snapshot.max_temperature_per_member,
            "max_temp_c": snapshot.temperature_limit_c,
            "crit_temp_c": snapshot.crit_limit_c,
        }


class ClusterFanRpmSensor(ClusterEntity, SensorEntity):
    """Cluster fan RPM — median across live members' finite channels."""

    _attr_native_unit_of_measurement = "RPM"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _attr_translation_key = "fan_rpm"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the fan-RPM aggregate."""
        super().__init__(group, "fan_rpm")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return snapshot.fan_rpm_median if snapshot is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        return {
            "min": snapshot.fan_rpm_min,
            "max": snapshot.fan_rpm_max,
            "per_member": snapshot.fan_rpm_per_member,
        }


class ClusterFanPercentSensor(ClusterEntity, SensorEntity):
    """Cluster fan duty — median PWM % across live members' finite channels."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_translation_key = "fan_percent"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the fan-percentage aggregate."""
        super().__init__(group, "fan_percent")

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        return snapshot.fan_percent_median if snapshot is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        return {
            "min": snapshot.fan_percent_min,
            "max": snapshot.fan_percent_max,
            "per_member": snapshot.fan_percent_per_member,
        }


class ClusterMembersOnlineSensor(ClusterEntity, SensorEntity):
    """Members online ``N/M`` with the offline titles as attrs.

    The truth carrier for the aggregation: it stays present (with the
    degraded binary) while the numeric aggregates hide below 2 live members.
    """

    _attr_translation_key = "members_online"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the online counter."""
        super().__init__(group, "members_online")

    @property
    def native_value(self) -> str | None:
        snapshot = self._snapshot
        if snapshot is None:
            return None
        return f"{snapshot.online_count}/{len(snapshot.members)}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        return {
            "total": len(snapshot.members),
            "offline": snapshot.offline_titles,
        }


def _live_up_links(member: MemberStat) -> tuple[QsfpLink, ...]:
    """Up links of a LIVING member; offline cached identity lists rejected."""
    if not member.online:
        return ()
    return tuple(link for link in member.qsfp_links if link.operstate == "up")


class ClusterInterconnectSensor(ClusterEntity, SensorEntity):
    """Ⓓ Per-member link summary from the cluster signals.

    The agent serves per-link sysfs facts (operstate, negotiated speed, IB
    board id / firmware); the state counts LIVE members with an ``up`` link,
    the attributes carry the detail with per-member state derived from the
    actual operstate. Offline members' cached identity lists are rejected;
    a member without live link data shows ``unknown``.
    """

    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "interconnect"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the interconnect summary."""
        super().__init__(group, "interconnect")

    @property
    def native_value(self) -> str | None:
        snapshot = self._snapshot
        if snapshot is None:
            return None
        up = sum(1 for member in snapshot.live if _live_up_links(member))
        return f"{up}/{len(snapshot.live)} links up"

    @staticmethod
    def _member_links(member: MemberStat) -> list[dict[str, Any]]:
        if not member.online:
            return []
        return [
            {
                "interface": link.interface,
                "operstate": link.operstate,
                "speed_mbps": link.speed_mbps,
                "ib_device": link.ib_device,
                "board_id": link.board_id,
                "fw_ver": link.fw_ver,
            }
            for link in member.qsfp_links
        ]

    @staticmethod
    def _member_state(member: MemberStat, links: list[dict[str, Any]]) -> str:
        if not member.online:
            return "unknown"
        if any(link["operstate"] == "up" for link in links):
            return "up"
        if any(link["operstate"] for link in links):
            return "down"
        return "unknown"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        attrs: dict[str, Any] = {}
        for member in snapshot.members:
            if member.online:
                links = self._member_links(member)
                up_speeds = [
                    link["speed_mbps"] or 0
                    for link in links
                    if link["operstate"] == "up"
                ]
                interfaces = [link["interface"] for link in links] or list(
                    member.qsfp_interfaces
                )
            else:
                links = []
                up_speeds = []
                interfaces = []
            # Keyed by the entry title (unique — serial tails). ``hostname``
            # rides along as the card-side join key: registry device names
            # collide on twin boards, entry titles do not, and the hostname
            # is what the member's board sensor serves the UI.
            attrs[member.title] = {
                "hostname": member.hostname,
                "state": self._member_state(member, links),
                "speed_mbps": max(up_speeds) if up_speeds else None,
                "interfaces": interfaces,
                "links": links,
            }
        return attrs


class ClusterInterconnectSpeedSensor(ClusterEntity, SensorEntity):
    """Fabric speed — best UP link per member; the aggregate is the MINIMUM
    (the fabric runs at the slowest member). Data-rated: ``None`` until
    members report links. Registered disabled by default: diagnostic-grade.

    Note: the sync gate cannot data-hide this one (the snapshot carries no
    link truth until agents upgrade) — it renders ``None`` attrs meanwhile.
    """

    _attr_device_class = SensorDeviceClass.DATA_RATE
    _attr_native_unit_of_measurement = UnitOfDataRate.MEGABITS_PER_SECOND
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "interconnect_speed"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the speed aggregate."""
        super().__init__(group, "interconnect_speed")

    @staticmethod
    def _member_top_speed(member: MemberStat) -> int | None:
        speeds = [
            link.speed_mbps
            for link in _live_up_links(member)
            if link.speed_mbps is not None
        ]
        return max(speeds) if speeds else None

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        if snapshot is None:
            return None
        tops = [
            speed
            for speed in (self._member_top_speed(m) for m in snapshot.live)
            if speed is not None
        ]
        return float(min(tops)) if tops else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        return {
            member.title: self._member_top_speed(member) for member in snapshot.members
        }


class ClusterMembersDataRateSensor(ClusterEntity, SensorEntity):
    """Per-member fabric throughput, GiB/s -- the Diagnostics panel row
    value (the card joins attrs by hostname, exactly the interconnect
    entity's contract). State: the SLOWEST member's up-link (the fabric
    runs at its minimum); data-gated at the builder -- no member links
    means no entity, never a permanent-unknown.

    Binary-prefix unit by user contract (``GiB/s``); no device class --
    ``UnitOfDataRate`` is decimal-only and the card renders verbatim.
    """

    _attr_native_unit_of_measurement = "GiB/s"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "members_data_rate"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the per-member data rate."""
        super().__init__(group, "members_data_rate")

    @classmethod
    def _top_speed_mbps(cls, member: MemberStat) -> int | None:
        speeds = [
            link.speed_mbps
            for link in _live_up_links(member)
            if link.speed_mbps is not None
        ]
        return max(speeds) if speeds else None

    @classmethod
    def _member_gib_s(cls, member: MemberStat) -> float | None:
        top = cls._top_speed_mbps(member)
        # Mbit/s -> bytes/s: *1e6/8; -> GiB: /2**30.
        return round(top * 1e6 / 8 / 2**30, 2) if top else None

    @property
    def native_value(self) -> float | None:
        snapshot = self._snapshot
        if snapshot is None:
            return None
        rates = [
            rate
            for rate in (self._member_gib_s(m) for m in snapshot.live)
            if rate is not None
        ]
        return min(rates) if rates else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        attrs: dict[str, Any] = {}
        for member in snapshot.members:
            attrs[member.title] = {
                "hostname": member.hostname,
                "speed_mbps": self._top_speed_mbps(member),
                "gib_s": self._member_gib_s(member),
            }
        return attrs


class ClusterDegradedBinarySensor(ClusterEntity, BinarySensorEntity):
    """Any member unreachable >2 intervals (degraded row).

    Member loss flips it on and recomputes the aggregates; recovery is
    automatic on the member's next successful snapshot.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "degraded"

    def __init__(self, group: ClusterGroup) -> None:
        """Bind the degraded flag."""
        super().__init__(group, "degraded")

    @property
    def is_on(self) -> bool:
        snapshot = self._snapshot
        return snapshot.degraded if snapshot is not None else False


class ClusterCandidateBinarySensor(JetsonEntity, BinarySensorEntity):
    """Ⓓ Provisional grouping prompt on a member device.

       ``on`` while another configured entry mutually references this host in
       its ``cluster.peers`` (both directions). The confirm path is
    :func:`async_confirm_cluster` — the options-flow UI prompt calls it; a
       solo Spark (eligible but no peer match) never prompts. The state is a
       configuration fact, so the sensor never goes unavailable with the agent
       like telemetry does.
    """

    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "cluster_candidate"

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        hub: ClusterHub,
        entry: ConfigEntry,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str = "cluster_candidate",
    ) -> None:
        """Bind to the member entry with a stable unique id."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._hub = hub
        self._entry_id = entry.entry_id

    @property
    def available(self) -> bool:
        """Always available — the state carries a config-level fact."""
        return True

    @property
    def is_on(self) -> bool:
        return bool(self._hub.candidates_for(self._entry_id))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "peers": [
                {"entry_id": c.entry_id, "title": c.title, "host": c.host}
                for c in self._hub.candidates_for(self._entry_id)
            ]
        }

    async def async_added_to_hass(self) -> None:
        """Re-render when the registry changes (peers load/unload)."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._hub.async_add_change_listener(self.async_write_ha_state)
        )


# --------------------------------------------------------- entity sync (hide) --


class ClusterButton(ClusterEntity, ButtonEntity):
    """One whole-cluster power action: fan-out to every member's agent.

    Press = the single-device power POST against EACH member's control
    panel (same ``power`` endpoint, same polkit precheck), gathered
    per-member into the attributes. Members whose entry disabled the
    ``power`` family are skipped (their entry-level choice wins); failures
    land per member and never abort the fan-out.
    """

    def __init__(
        self,
        group: ClusterGroup,
        suffix: str,
        action: str,
        name: str,
        *,
        device_class: ButtonDeviceClass | None = None,
        icon: str | None = None,
        disabled_by_default: bool = False,
    ) -> None:
        """Bind one action across the group."""
        super().__init__(group, suffix)
        self._action = action
        self._attr_name = name
        self._attr_device_class = device_class
        self._attr_icon = icon
        self._attr_entity_registry_enabled_default = not disabled_by_default
        self._last_action: dict[str, Any] | None = None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Per-member outcome of the last press, plus the aggregate."""
        if self._last_action is None:
            return None
        results = self._last_action.get("members", {})
        return {
            "members": results,
            "confirmed": bool(results)
            and all(r.get("status") == "confirmed" for r in results.values()),
        }

    async def async_press(self) -> None:
        """Fan the power action to every member; per-member outcome kept."""
        results: dict[str, dict[str, Any]] = {}
        for member in self._group.members.values():
            title = member.title
            try:
                # Local import: control imports the package __init__ — a
                # module-level edge here would close the init→cluster→control circle.
                from .control import control_family_enabled, get_control_panel

                family = "suspend" if self._action == "suspend" else "power"
                if not control_family_enabled(member.entry.options, family):
                    results[title] = {"status": "skipped"}
                    continue

                panel = get_control_panel(self._group._hass, member.entry)
                outcome = await panel.async_send("power", {"action": self._action})
            except Exception as error:  # noqa: BLE001 — one member's failure isolates
                results[title] = {"status": "error", "detail": str(error)}
                continue
            if outcome.error is not None:
                results[title] = {"status": "error", "detail": outcome.error}
            else:
                results[title] = {"status": "confirmed"}
        self._last_action = {"action": self._action, "members": results}
        self.async_write_ha_state()


def _cluster_button_entities(
    group: ClusterGroup, _snapshot: ClusterSnapshot
) -> dict[str, ClusterEntity]:
    """Cluster power actions — present when at least one member exposes them.

    Member entries opt out through ``controls_enable`` / the ``power`` and
    ``suspend`` overrides; when no member allows a family the matching
    cluster button is not created (and the registry sync removes it).
    """
    from .control import control_family_enabled

    def _allows(action: str) -> bool:
        family = "suspend" if action == "suspend" else "power"
        return any(
            control_family_enabled(member.entry.options, family)
            for member in group.members.values()
        )

    entities: list[ClusterButton] = []
    if _allows("restart"):
        entities.extend(
            [
                ClusterButton(
                    group,
                    "restart",
                    "restart",
                    name="restart",
                    device_class=ButtonDeviceClass.RESTART,
                ),
                ClusterButton(
                    group,
                    "shutdown",
                    "poweroff",
                    name="shutdown",
                    icon="mdi:power",
                ),
            ]
        )
    if _allows("suspend"):
        entities.append(
            ClusterButton(
                group,
                "suspend",
                "suspend",
                name="suspend",
                icon="mdi:power-sleep",
                disabled_by_default=True,
            )
        )
    return {
        str(entity.unique_id): entity  # ClusterEntity always derives one
        for entity in entities
    }


def _cluster_sensor_entities(
    group: ClusterGroup, snapshot: ClusterSnapshot
) -> dict[str, ClusterEntity]:
    """The sensor set the group state calls for, keyed by unique_id.

    Hide rule ("<2 live members hides aggregate entities"):
    below 2 responsive members the numeric aggregates + interconnect go
    away; ``members_online`` stays — it carries the truth.
    """
    entities: dict[str, ClusterEntity] = {}

    def add(entity: ClusterEntity) -> None:
        assert entity.unique_id is not None  # ClusterEntity always derives one
        entities[entity.unique_id] = entity

    if len(snapshot.live) >= 2:
        add(ClusterCpuUtilizationSensor(group))
        add(ClusterGpuUtilizationSensor(group))
        add(ClusterMemoryUsedSensor(group))
        add(ClusterTotalPowerSensor(group))
        # GPU-rail power only where members serve rails; an all-Spark
        # cluster has no gpu entity at all (the user-facing rule: no
        # permanent-unknown sensors).
        if snapshot.gpu_power_sum_w is not None:
            add(ClusterGpuPowerSensor(group))
        # CPU-rail power only where members serve rails (Jetson); an
        # all-Spark cluster has no cpu entity at all.
        if snapshot.cpu_power_sum_w is not None:
            add(ClusterCpuPowerSensor(group))
        add(ClusterInterconnectSensor(group))
        add(ClusterInterconnectSpeedSensor(group))
        # Per-member fabric rate: data-gated like the rails — no link
        # SPEED on any member, no entity (links-without-speed is the
        # agent-mid-upgrade window; a bare-links gate would render a
        # permanent unknown).
        if any(link.speed_mbps for m in snapshot.live for link in _live_up_links(m)):
            add(ClusterMembersDataRateSensor(group))
        if snapshot.gpu_temperature_median is not None:
            add(ClusterGpuTemperatureSensor(group))
        if snapshot.cpu_temperature_median is not None:
            add(ClusterCpuTemperatureSensor(group))
        if snapshot.max_temperature_max is not None:
            add(ClusterMaxTemperatureSensor(group))
        if snapshot.fan_rpm_median is not None:
            add(ClusterFanRpmSensor(group))
        if snapshot.fan_percent_median is not None:
            add(ClusterFanPercentSensor(group))
    add(ClusterMembersOnlineSensor(group))
    return entities


def _cluster_binary_entities(
    group: ClusterGroup, snapshot: ClusterSnapshot
) -> dict[str, ClusterEntity]:
    """The degraded binary — always present while the group is formed."""
    entity = ClusterDegradedBinarySensor(group)
    assert entity.unique_id is not None
    return {entity.unique_id: entity}


class ClusterEntitySync:
    """Keeps one platform's cluster entities in sync with the group state.

    Mirrors ``sensor._SensorSync``: the desired set follows the group
    snapshot (hide/show on live count), removal goes through the entity
    registry so states and bookkeeping clean up, and the group fan-in drives
    recomputation without any device I/O.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        hub: ClusterHub,
        entry: ConfigEntry,
        *,
        kind: str,
        add_entities: Callable[[list[ClusterEntity]], None],
    ) -> None:
        """Capture the platform wiring for one config entry."""
        self._hass = hass
        self._hub = hub
        self._entry = entry
        self._kind = kind
        self._add_entities = add_entities
        self._entities: dict[str, ClusterEntity] = {}
        self._hub_unsub: Callable[[], None] | None = None
        self._group: ClusterGroup | None = None
        self._group_unsub: Callable[[], None] | None = None

    def subscribe(self) -> None:
        """Listen for registry changes + the current group; sync once."""
        self._hub_unsub = self._hub.async_add_change_listener(self.sync)
        self.sync()

    def disable(self) -> None:
        """Unsubscribe on entry unload."""
        if self._hub_unsub is not None:
            self._hub_unsub()
            self._hub_unsub = None
        if self._group_unsub is not None:
            self._group_unsub()
            self._group_unsub = None

    def _resubscribe_group(self, group: ClusterGroup | None) -> None:
        if group is self._group:
            return
        if self._group_unsub is not None:
            self._group_unsub()
            self._group_unsub = None
        self._group = group
        if group is not None:
            self._group_unsub = group.coordinator.async_add_listener(self.sync)

    @callback
    def sync(self) -> None:
        """Reconcile the entity set with the current group state."""
        group = self._hub.group_for(self._entry.entry_id)
        self._resubscribe_group(group)
        desired: dict[str, ClusterEntity] = {}
        snapshot = group.coordinator.data if group is not None else None
        if (
            group is not None
            and snapshot is not None
            and group.is_owner(self._entry.entry_id)
        ):
            builder = (
                _cluster_binary_entities
                if self._kind == "binary"
                else _cluster_button_entities
                if self._kind == "button"
                else _cluster_sensor_entities
            )
            # The builders are total over the kind dispatch above.
            desired = builder(group, snapshot)

        registry = async_get_entity_registry(self._hass)
        new: list[ClusterEntity] = []
        for unique_id, entity in desired.items():
            existing = self._entities.get(unique_id)
            if existing is None:
                self._entities[unique_id] = entity
                new.append(entity)
            else:
                # Same unique id: keep the entity object (user customisations
                # survive) and follow a swapped group/coordinator in place.
                existing.async_rebind_group(entity._group)

        for unique_id in set(self._entities) - desired.keys():
            entity = self._entities[unique_id]
            if entity.entity_id is None:
                continue  # registration still in flight — retry next cycle
            del self._entities[unique_id]
            registry.async_remove(entity.entity_id)

        # Restored-orphan prune: registry rows of THIS group + domain whose
        # unique id is no longer desired (data-gated entities on boards
        # without the data, post-rename leftovers) — with live snapshot
        # data the desired set is authoritative, so the row goes. Without
        # a snapshot we skip: startup ordering must not nuke the registry.
        if (
            group is not None
            and snapshot is not None
            and group.is_owner(self._entry.entry_id)
        ):
            prefix = f"cluster-{group.uuid}-"
            kind_domains = {
                "sensor": "sensor",
                "binary": "binary_sensor",
                "button": "button",
            }
            domain = kind_domains[self._kind]
            for entry in list(registry.entities.values()):
                if (
                    entry.domain == domain
                    and entry.platform == DOMAIN
                    and entry.unique_id.startswith(prefix)
                    and entry.unique_id not in desired
                ):
                    registry.async_remove(entry.entity_id)

        if new:
            self._add_entities(new)


# ------------------------------------------------------ confirm / disband path --


@callback
def async_confirm_cluster(
    hass: HomeAssistant, entry_a: ConfigEntry, entry_b: ConfigEntry
) -> str:
    """Confirm a provisional cluster: both entries get ``cluster_group=<uuid>``.

    The options update reloads both entries (house behavior); the group then
    forms at setup — device, via_device links, aggregates. The options-flow
    prompt wires to this function; the candidate binary sensor is the
    Ⓓ surface that points at it. Returns the new group uuid.
    """
    group_uuid = str(uuid_lib.uuid4())
    for entry in (entry_a, entry_b):
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_CLUSTER_GROUP: group_uuid}
        )
    return group_uuid


@callback
def async_disband_cluster(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Disband a cluster: remove ``cluster_group`` from every member entry.

    Never deletes member entries. The member reloads dissolve
    the group; aggregates hide and member devices lose their via_device.
    """
    group_uuid = entry.options.get(CONF_CLUSTER_GROUP)
    if not isinstance(group_uuid, str) or not group_uuid:
        return
    for member_entry in hass.config_entries.async_entries(DOMAIN):
        if member_entry.options.get(CONF_CLUSTER_GROUP) == group_uuid:
            hass.config_entries.async_update_entry(
                member_entry,
                options={
                    key: value
                    for key, value in member_entry.options.items()
                    if key != CONF_CLUSTER_GROUP
                },
            )
