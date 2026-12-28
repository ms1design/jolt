# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""DGX Spark cluster membership detection — root-free.

No single authoritative flag exists upstream (NCCL leaves no on-disk
trace), so this module weighs world-readable evidence on Spark hardware
only and reports ``{score, signals, peers, eligible}```. The contract's signal
table is normative on *which* signals fire at *which* strength; the
strong/medium/weak labels map onto numbers here (strong=3, medium=2,
weak=1) and ``GROUP_THRESHOLD=5`` is chosen so a single strong signal stays
below the group threshold. On a solo Spark with the QSFP link up, the paired
mlx5 RDMA device is the same physical link, so ``infiniband_present`` only
emits active IB devices not already paired to a counted ``qsfp_200g_link``:
the solo false-positive gate (QSFP up, no peers) scores 3, while any two
independent strong signals (or strong+medium) reach the threshold.

Every read is async (``to_thread`` / subprocess) and never raises: an
absent file or directory simply means the signal is absent. Peers come
from ``/proc/net/arp`` on the cluster (``enp*``) interfaces; the SSH
probe (NVIDIA's autodiscover trick: ``nvidia-smi`` name ``NVIDIA GB10``)
is opt-in and off by default.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from jolt_agent.providers.spark_provider import FAMILY_DGX_SPARK
from jolt_agent.sysio import list_dir, read_text_file

LOGGER = logging.getLogger("jolt_agent.cluster.detect")

# --------------------------------------------------------------------------
# Weights & threshold (normative signal table)
# --------------------------------------------------------------------------

WEIGHT_STRONG = 3
WEIGHT_MEDIUM = 2
WEIGHT_WEAK = 1

#: Signal name -> weight. Keys double as ``signals`` map entries; only
#: names present here contribute to the score (``ssh_probe`` is
#: informational and unweighted).
SIGNAL_WEIGHTS: dict[str, int] = {
    "qsfp_200g_link": WEIGHT_STRONG,
    "infiniband_present": WEIGHT_STRONG,
    "netplan_sync_marker": WEIGHT_STRONG,
    "ssh_peer_aliases": WEIGHT_MEDIUM,
    "cluster_packages": WEIGHT_WEAK,
    "orchestrator_procs": WEIGHT_WEAK,
}

#: Score at/above which the host looks like a cluster *member* rather than
#: a solo Spark (see module docstring for the derivation).
GROUP_THRESHOLD = 5

#: Re-evaluation cadence of the cached detector (5 min).
REVALUATE_INTERVAL = 300.0

# --------------------------------------------------------------------------
# World-readable evidence paths (no root required)
# --------------------------------------------------------------------------

NET_CLASS_DIR = "/sys/class/net"
QSFP_PREFIX = "enp"
QSFP_SPEED = "200000"  # sysfs ``speed`` value of a 200 Gb QSFP link
INFINIBAND_CLASS_DIR = "/sys/class/infiniband"

NETPLAN_MARKER_FILENAME = "99-nvidia-sync-cluster.yaml"
# names /etc/netplan; the /run/netplan drop-in location is
# allowed too. Both are checked, /etc first.
NETPLAN_MARKER_PATHS: tuple[str, ...] = (
    f"/etc/netplan/{NETPLAN_MARKER_FILENAME}",
    f"/run/netplan/{NETPLAN_MARKER_FILENAME}",
)

#: Peer alias pattern in the running user's ssh config — Sync Cluster
#: Assistant writes ``Host`` aliases for the cluster nodes. TODO(hw): tune
#: against a real Sync-generated config during the 2xSpark sweep.
SSH_PEER_RE = re.compile("spark", re.IGNORECASE)

DPKG_STATUS_PATH = "/var/lib/dpkg/status"
CLUSTER_PACKAGES: tuple[str, ...] = ("nvidia-spark-avahi-conf", "lldpd")

PROC_DIR = "/proc"
PROC_NET_ARP = f"{PROC_DIR}/net/arp"
ORCHESTRATOR_PROCS: tuple[str, ...] = ("slurmd", "kubelet", "k3s", "raylet")

# --------------------------------------------------------------------------
# IO seams (dependency inversion — defaults hit the real system, tests inject)
# --------------------------------------------------------------------------

FileReader = Callable[[str], Awaitable[str | None]]
DirLister = Callable[[str], Awaitable[list[str] | None]]
PathChecker = Callable[[str], Awaitable[bool]]
PathRealizer = Callable[[str], Awaitable[str | None]]
ProcScanner = Callable[[], Awaitable[list[str]]]
PeerProber = Callable[[str], Awaitable[str | None]]
Clock = Callable[[], float]


async def resolve_path(path: str) -> str | None:
    """Canonical path (symlinks resolved) or None — the PCI-match seam.

    Never raises: ``Path.resolve(strict=False)`` reports symlink loops as
    ``RuntimeError`` on Python 3.10-3.12 and ``OSError`` on newer versions.
    """

    def _realpath() -> str | None:
        try:
            return str(Path(path).resolve(strict=False))
        except (OSError, RuntimeError):
            return None

    return await asyncio.to_thread(_realpath)


async def path_exists(path: str) -> bool:
    """``stat`` success for a path — the netplan-marker probe."""

    def _stat() -> bool:
        try:
            Path(path).stat()
        except OSError:
            return False
        return True

    return await asyncio.to_thread(_stat)


async def scan_proc_comms() -> list[str]:
    """World-readable ``/proc/<pid>/comm`` names — the root-free ``pgrep``.

    One thread walks the numeric ``/proc`` entries once (a per-pid await
    would spawn hundreds of thread hops per cycle).
    """

    def _scan() -> list[str]:
        comms: list[str] = []
        try:
            entries = list(Path(PROC_DIR).iterdir())
        except OSError:
            return comms
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue  # process exited mid-scan — never an error
            if comm:
                comms.append(comm)
        return comms

    return await asyncio.to_thread(_scan)


# OpenSSH client stays PATH-resolved (unprivileged, opt-in probe).
SSH_PROBE_OPTIONS: tuple[str, ...] = (
    "ssh",
    "-o",
    "ConnectTimeout=3",
    "-o",
    "StrictHostKeyChecking=no",
    "-o",
    "BatchMode=yes",
)
SSH_PROBE_REMOTE_COMMAND = "nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null"
SSH_PROBE_TIMEOUT = 5.0  # total budget per peer probe


async def probe_peer_gpu(ip: str) -> str | None:
    """SSH probe mirroring NVIDIA's ``autodiscover.sh``: GPU name, or None.

    The ``NVIDIA GB10`` comparison itself is left to the consumer — this
    reports the raw evidence (signals honesty). Never blocks the loop.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            *SSH_PROBE_OPTIONS,
            ip,
            SSH_PROBE_REMOTE_COMMAND,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=SSH_PROBE_TIMEOUT)
    except (TimeoutError, asyncio.TimeoutError):  # distinct classes on py3.10
        proc.kill()
        await proc.wait()
        return None
    if stdout is None:
        return None
    output = stdout.decode("utf-8", errors="replace").strip()
    return output or None


# --------------------------------------------------------------------------
# Pure parsers (unit-tested against recorded-style fixtures)
# --------------------------------------------------------------------------


def parse_arp_entries(text: str) -> list[tuple[str, str]]:
    """``/proc/net/arp`` → ``[(ip, iface)]`` for complete entries only.

    Incomplete (``0x0``) and placeholder (``0.0.0.0``) rows carry no peer
    information; header/malformed lines are skipped by the shape check.
    """
    entries: list[tuple[str, str]] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 6 or not parts[2].startswith("0x"):
            continue
        ip, flags, device = parts[0], parts[2], parts[5]
        if ip == "0.0.0.0" or flags == "0x0":
            continue
        entries.append((ip, device))
    return entries


def parse_ssh_peer_aliases(text: str) -> list[str]:
    """``Host`` aliases matching the peer pattern, in file order, deduped."""
    aliases: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if parts[0].lower() != "host":
            continue
        for token in parts[1:]:
            if SSH_PEER_RE.search(token) and token not in aliases:
                aliases.append(token)
    return aliases


def parse_dpkg_installed(text: str) -> set[str]:
    """Installed ``Package:`` names from ``/var/lib/dpkg/status`` stanzas.

    Only stanzas whose ``Status:`` is ``install ok installed`` are accepted;
    removed packages that keep config files (``deinstall ok config-files``)
    or were purged (``purge ok not-installed``) carry no install evidence.
    """
    installed: set[str] = set()
    for stanza in re.split(r"\n\s*\n", text.strip()):
        package = ""
        status = ""
        for line in stanza.splitlines():
            if not line or line[0].isspace():
                continue  # continuation line of a multiline field
            field, sep, value = line.partition(":")
            if not sep:
                continue
            key = field.strip().lower()
            if key == "package":
                package = value.strip()
            elif key == "status":
                status = " ".join(value.split())
        if package and status == "install ok installed":
            installed.add(package)
    return installed


_ACTIVE_IB_STATES = frozenset({"active", "active_defer", "linkup", "link_up"})


def _ib_state_field_active(raw: str | None) -> bool:
    """True when an IB sysfs state field reports an up/active link.

    Kernel format is ``<code>: <Label>``; only active labels count —
    transient/error states (``LinkErrorRecovery``, ``Phy Test``, ``Training``)
    do not.
    """
    if not raw:
        return False
    text = raw.strip().lower()
    label = text.partition(":")[2].strip() if ":" in text else text
    return label in _ACTIVE_IB_STATES


# --------------------------------------------------------------------------
# Detector
# --------------------------------------------------------------------------


class ClusterDetectorProtocol(Protocol):
    """The surface :class:`IdentityResolver` depends on (dependency inversion)."""

    async def detect(self) -> dict[str, Any]:
        """Return the current ``{score, signals, peers, eligible}`` assessment."""


class ClusterDetector:
    """Weighted cluster-evidence detector with a 5-minute TTL cache.

    ``detect()`` re-evaluates at most every :data:`REVALUATE_INTERVAL`
    seconds — re-evaluation is caller-driven (the ``/identity`` refresh
    path). All IO goes through injectable seams; a missing file/directory
    means an absent signal, never an error.
    """

    def __init__(
        self,
        *,
        file_reader: FileReader | None = None,
        dir_lister: DirLister | None = None,
        path_checker: PathChecker | None = None,
        path_realizer: PathRealizer | None = None,
        proc_scanner: ProcScanner | None = None,
        peer_prober: PeerProber | None = None,
        monotonic: Clock | None = None,
        ssh_config_path: str | None = None,
        ssh_probe: bool = False,
        reevaluate_interval: float = REVALUATE_INTERVAL,
    ) -> None:
        self._read_file: FileReader = file_reader or read_text_file
        self._list_dir: DirLister = dir_lister or list_dir
        self._path_exists: PathChecker = path_checker or path_exists
        self._realpath: PathRealizer = path_realizer or resolve_path
        self._proc_scan: ProcScanner = proc_scanner or scan_proc_comms
        self._probe_peer: PeerProber = peer_prober or probe_peer_gpu
        self._monotonic: Clock = monotonic or time.monotonic
        self._ssh_config_path = ssh_config_path
        self._ssh_probe = ssh_probe
        self._reevaluate_interval = reevaluate_interval
        self._cache: tuple[float, dict[str, Any]] | None = None

    async def detect(self) -> dict[str, Any]:
        """Cached assessment; re-evaluates once the TTL has expired.

        An unexpected evaluation failure is logged and returns an empty
        (ineligible) assessment without poisoning the cache, so a transient
        probe error never aborts startup or the periodic refresh.
        """
        now = self._monotonic()
        if self._cache is not None and now - self._cache[0] < self._reevaluate_interval:
            return dict(self._cache[1])
        try:
            assessed = await self._evaluate()
        except Exception:
            LOGGER.warning("cluster detection failed; reporting ineligible", exc_info=True)
            return empty_cluster_assessment()
        self._cache = (self._monotonic(), assessed)
        return dict(assessed)

    async def _evaluate(self) -> dict[str, Any]:
        signals: dict[str, Any] = {}

        interfaces = await self._list_dir(NET_CLASS_DIR) or []
        cluster_ifaces = [name for name in interfaces if name.startswith(QSFP_PREFIX)]
        qsfp = await self._qsfp_interfaces(cluster_ifaces)
        links: list[dict[str, Any] | None] = []
        if qsfp:
            signals["qsfp_200g_link"] = qsfp
            # Read-only per-link facts (sysfs + ib cores): operstate, the
            # negotiated speed, and the IB device identity. Best-effort per
            # link — a half-readable link serves partial keys, never fails
            # the scan.
            links = [await self._link_details(name) for name in qsfp]
            signals["qsfp_links"] = [link for link in links if link is not None]

        active_ifaces = [name for name in cluster_ifaces if await self._operstate_up(name)]
        infiniband = await self._active_infiniband(active_ifaces)
        # A QSFP netdev and its mlx5 IB device are one physical link — never
        # count the same link twice (the solo-Spark QSFP-up gate).
        paired_to_qsfp = await self._paired_ib_devices(qsfp)
        for link in links:
            if link is None:
                continue
            ib_device = link.get("ib_device")
            if isinstance(ib_device, str):
                paired_to_qsfp.add(ib_device)
        infiniband = [device for device in infiniband if device not in paired_to_qsfp]
        if infiniband:
            signals["infiniband_present"] = infiniband

        for marker in NETPLAN_MARKER_PATHS:
            if await self._path_exists(marker):
                signals["netplan_sync_marker"] = marker
                break

        aliases = await self._ssh_peer_aliases()
        if aliases:
            signals["ssh_peer_aliases"] = aliases

        packages = await self._cluster_packages()
        if packages:
            signals["cluster_packages"] = packages

        procs = await self._orchestrator_procs()
        if procs:
            signals["orchestrator_procs"] = procs

        peers = await self._arp_peers(cluster_ifaces)
        if self._ssh_probe and peers:
            signals["ssh_probe"] = await self._probe_peers(peers)

        score = sum(SIGNAL_WEIGHTS[name] for name in signals if name in SIGNAL_WEIGHTS)
        return {
            "score": score,
            "signals": signals,
            "peers": peers,
            "eligible": score >= GROUP_THRESHOLD,
        }

    # -- evidence collectors -------------------------------------------------

    async def _qsfp_interfaces(self, candidates: Sequence[str]) -> list[str]:
        """``enp*`` interfaces whose sysfs speed reads 200000 (QSFP link up)."""
        fast: list[str] = []
        for name in candidates:
            speed = await self._read_file(f"{NET_CLASS_DIR}/{name}/speed")
            if speed is not None and speed.strip() == QSFP_SPEED:
                fast.append(name)
        return fast

    async def _operstate_up(self, iface: str) -> bool:
        """True when a netdev's sysfs ``operstate`` is ``up``."""
        operstate = await self._read_file(f"{NET_CLASS_DIR}/{iface}/operstate")
        return operstate is not None and operstate.strip().lower() == "up"

    async def _active_infiniband(self, active_ifaces: Sequence[str]) -> list[str]:
        """IB devices with an active port state or an active netdev pairing.

        A bare ``/sys/class/infiniband`` listing is not cluster evidence —
        DGX Spark hosts expose mlx5 RDMA devices regardless of clustering.
        """
        devices = await self._list_dir(INFINIBAND_CLASS_DIR) or []
        paired = await self._paired_ib_devices(active_ifaces)
        active: list[str] = []
        for device in devices:
            if device in paired or await self._ib_port_active(device):
                active.append(device)
        return sorted(active)

    async def _paired_ib_devices(self, ifaces: Sequence[str]) -> set[str]:
        """IB devices paired to any of ``ifaces`` in the Linux RDMA sysfs layout.

        ``/sys/class/infiniband/<ibdev>/device`` symlinks to the PCI function
        whose ``net/<iface>`` directory holds the paired netdev — the standard
        kernel layout (not ``<ibdev>/net/<iface>``).
        """
        if not ifaces:
            return set()
        devices = await self._list_dir(INFINIBAND_CLASS_DIR) or []
        paired: set[str] = set()
        for device in devices:
            for iface in ifaces:
                path = f"{INFINIBAND_CLASS_DIR}/{device}/device/net/{iface}"
                if await self._path_exists(path):
                    paired.add(device)
                    break
        return paired

    async def _ib_port_active(self, device: str) -> bool:
        """True when any port of an IB device reports LinkUp/ACTIVE."""
        ports_dir = f"{INFINIBAND_CLASS_DIR}/{device}/ports"
        ports = await self._list_dir(ports_dir)
        for port in ports or ["1", "2"]:
            base = f"{ports_dir}/{port}"
            phys_state = await self._read_file(f"{base}/phys_state")
            state = await self._read_file(f"{base}/state")
            if _ib_state_field_active(phys_state) or _ib_state_field_active(state):
                return True
        return False

    async def _link_details(self, iface: str) -> dict[str, Any] | None:
        """Read-only identity of one link; ``None`` when even the name fails.

        Sources: netdev sysfs (operstate/speed) + the IB class dir matched
        by PCI address (``netdev/device`` realpath == ``ibdev/device``
        realpath — kernel-layout agnostic, no ``net/`` dir required) for
        board id / fw version. Nothing here needs root.
        """
        detail: dict[str, Any] = {"interface": iface}
        operstate = await self._read_file(f"{NET_CLASS_DIR}/{iface}/operstate")
        if operstate is not None:
            detail["operstate"] = operstate.strip()
        speed = await self._read_file(f"{NET_CLASS_DIR}/{iface}/speed")
        if speed is not None:
            with contextlib.suppress(ValueError):
                detail["speed_mbps"] = int(speed.strip())
        net_pci = await self._realpath(f"{NET_CLASS_DIR}/{iface}/device")
        if net_pci is None:
            return detail
        ib_devices = await self._list_dir(INFINIBAND_CLASS_DIR) or []
        for device in ib_devices:
            dev_pci = await self._realpath(f"{INFINIBAND_CLASS_DIR}/{device}/device")
            if dev_pci is None or dev_pci != net_pci:
                continue
            detail["ib_device"] = device
            board = await self._read_file(f"{INFINIBAND_CLASS_DIR}/{device}/board_id")
            if board is not None:
                detail["board_id"] = board.strip()
            fw = await self._read_file(f"{INFINIBAND_CLASS_DIR}/{device}/fw_ver")
            if fw is not None:
                detail["fw_ver"] = fw.strip()
            break
        return detail

    async def _ssh_peer_aliases(self) -> list[str]:
        path = self._ssh_config_path
        if not path:
            try:
                path = str(Path.home() / ".ssh" / "config")
            except (OSError, RuntimeError):
                LOGGER.warning(
                    "home directory unresolved; skipping ssh peer aliases", exc_info=True
                )
                return []
        text = await self._read_file(path)
        return parse_ssh_peer_aliases(text) if text else []

    async def _cluster_packages(self) -> list[str]:
        text = await self._read_file(DPKG_STATUS_PATH)
        if not text:
            return []
        installed = parse_dpkg_installed(text)
        return sorted(name for name in CLUSTER_PACKAGES if name in installed)

    async def _orchestrator_procs(self) -> list[str]:
        comms = await self._proc_scan()
        return sorted(set(comms) & set(ORCHESTRATOR_PROCS))

    async def _arp_peers(self, cluster_ifaces: Sequence[str]) -> list[str]:
        """ARP neighbours on the cluster (``enp*``) interfaces — proc-only."""
        if not cluster_ifaces:
            return []
        text = await self._read_file(PROC_NET_ARP)
        if not text:
            return []
        iface_set = set(cluster_ifaces)
        peers = {ip for ip, device in parse_arp_entries(text) if device in iface_set}
        return sorted(peers)

    async def _probe_peers(self, peers: Sequence[str]) -> dict[str, str | None]:
        """Opt-in SSH probe (autodiscover trick): ``{ip: gpu name | None}``."""
        results: dict[str, str | None] = {}
        for ip in peers:
            results[ip] = await self._probe_peer(ip)
        return results


def empty_cluster_assessment() -> dict[str, Any]:
    """Safe neutral assessment used when detection cannot complete."""
    return {"score": 0, "signals": {}, "peers": [], "eligible": False}


async def detect(*, ssh_probe: bool = False) -> dict[str, Any]:
    """One-shot detection with the real readers (no shared cache)."""
    return await ClusterDetector(ssh_probe=ssh_probe).detect()


__all__ = [
    "CLUSTER_PACKAGES",
    "FAMILY_DGX_SPARK",
    "GROUP_THRESHOLD",
    "NETPLAN_MARKER_PATHS",
    "ORCHESTRATOR_PROCS",
    "REVALUATE_INTERVAL",
    "SIGNAL_WEIGHTS",
    "WEIGHT_MEDIUM",
    "WEIGHT_STRONG",
    "WEIGHT_WEAK",
    "ClusterDetector",
    "ClusterDetectorProtocol",
    "detect",
    "empty_cluster_assessment",
    "parse_arp_entries",
    "parse_dpkg_installed",
    "parse_ssh_peer_aliases",
    "probe_peer_gpu",
    "scan_proc_comms",
]
