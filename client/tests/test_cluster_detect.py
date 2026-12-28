# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Cluster detection tests — table-driven (normative
signal table: strong/medium/weak weights + group threshold), self-contained
fake seams (the ``test_provider_spark.py`` pattern).

No Spark hardware in CI: every reading comes from injected fakes and
recorded-style fixtures; real-device replacement points are marked
``TODO(hw)`` (the real 2xSpark sweep is real-device acceptance).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from jolt_agent.cluster.detect import (
    DPKG_STATUS_PATH,
    GROUP_THRESHOLD,
    INFINIBAND_CLASS_DIR,
    NET_CLASS_DIR,
    NETPLAN_MARKER_PATHS,
    PROC_NET_ARP,
    QSFP_SPEED,
    REVALUATE_INTERVAL,
    SIGNAL_WEIGHTS,
    WEIGHT_STRONG,
    ClusterDetector,
    detect,
    parse_arp_entries,
    parse_dpkg_installed,
    parse_ssh_peer_aliases,
    resolve_path,
)
from jolt_agent.identity import IdentityResolver
from jolt_agent.providers import ProviderRegistry, StubProvider

FilesMap = Mapping[str, str]
DirsMap = Mapping[str, list[str]]

# The ssh_config path injected into every fake detector (never the real home).
TEST_SSH_CONFIG_PATH = "/home/tester/.ssh/config"

# --------------------------------------------------------------------------
# Fixtures (recorded-style — TODO(hw): replace with real cluster captures)
# --------------------------------------------------------------------------

# TODO(hw): record /proc/net/arp on a real 2xSpark QSFP cluster. Includes an
# incomplete (0x0) row, a 0.0.0.0 placeholder, a duplicate IP across ifaces
# and a non-cluster (eth0) neighbour.
ARP_TABLE = """IP address       HW type     Flags   HW address      Mask     Device
10.10.0.2         0x1         0x2     b0:23:45:11:22:33     *        enp65s0
10.10.0.3         0x1         0x2     b0:23:45:44:55:66     *        enp65s0
10.10.0.9         0x1         0x0     00:00:00:00:00:00     *        enp65s0
10.10.0.4         0x1         0x2     b0:23:45:77:88:99     *        enp66s0
10.10.0.2         0x1         0x2     b0:23:45:11:22:33     *        enp66s0
0.0.0.0           0x1         0x2     00:00:00:00:00:00     *        enp65s0
192.168.1.50      0x1         0x2     aa:aa:aa:aa:aa:aa     *        eth0
"""

# A solo Spark: the QSFP neighbour entry is incomplete, nobody is there.
ARP_SOLO = """IP address       HW type     Flags   HW address      Mask     Device
10.10.0.9         0x1         0x0     00:00:00:00:00:00     *        enp65s0
"""

# TODO(hw): record the Sync Cluster Assistant-written ~/.ssh/config.
SSH_CONFIG = """# Sync writes peer aliases here.
Host spark-node1
    HostName 10.10.0.2

Host spark-node2 spark-node1
    User nvidia

Host spark-*
    ProxyJump gateway

Host workstation
    HostName 192.168.1.9
"""

# TODO(hw): record `dpkg -l`-equivalent status on a Sync-built node.
DPKG_STATUS = """Package: bash
Status: install ok installed
Architecture: arm64

Package: lldpd
Status: install ok installed
Architecture: arm64

Package: nvidia-spark-avahi-conf
Status: install ok installed
Architecture: arm64
"""

# Removed-but-config-files and purged stanzas carry no install evidence.
DPKG_STATUS_WITH_REMOVED = """Package: lldpd
Status: deinstall ok config-files
Architecture: arm64

Package: nvidia-spark-avahi-conf
Status: purge ok not-installed
Architecture: arm64

Package: bash
Status: install ok installed
Architecture: arm64
"""

SPARK_IDENTITY: dict[str, Any] = {
    "family": "dgx-spark",
    "hardware": {"Module": "", "Model": "DGX Spark"},
}
JETSON_IDENTITY: dict[str, Any] = {"hardware": {"Module": "Jetson Orin Nano Developer Kit"}}
CLUSTER_PAYLOAD: dict[str, Any] = {
    "score": 6,
    "signals": {"qsfp_200g_link": ["enp65s0"], "infiniband_present": ["mlx5_0"]},
    "peers": ["10.10.0.2"],
    "eligible": True,
}


# --------------------------------------------------------------------------
# Fake seams (test_provider_spark.py pattern)
# --------------------------------------------------------------------------


class FakeClock:
    """Injectable monotonic clock for deterministic TTL-cache tests."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> None:
        self.now += delta


def make_detector(
    files: FilesMap | None = None,
    dirs: DirsMap | None = None,
    existing: Sequence[str] = (),
    procs: Sequence[str] = (),
    probes: Mapping[str, str | None] | None = None,
    realpaths: Mapping[str, str] | None = None,
    *,
    clock: FakeClock | None = None,
    ssh_probe: bool = False,
    ssh_config_path: str | None = TEST_SSH_CONFIG_PATH,
) -> tuple[ClusterDetector, list[str], FakeClock]:
    """Wire a ClusterDetector with fake IO seams; returns detector + call log."""
    file_map: FilesMap = files if files is not None else {}
    dir_map: DirsMap = dirs if dirs is not None else {}
    existing_set = set(existing)
    proc_list = list(procs)
    probe_map: Mapping[str, str | None] = probes if probes is not None else {}
    realpath_map: Mapping[str, str] = realpaths if realpaths is not None else {}

    async def fake_realpath(path: str) -> str | None:
        calls.append(f"realpath:{path}")
        return realpath_map.get(path)

    clock = clock or FakeClock()
    calls: list[str] = []

    async def fake_read(path: str) -> str | None:
        calls.append(f"read:{path}")
        return file_map.get(path)

    async def fake_list(path: str) -> list[str] | None:
        calls.append(f"list:{path}")
        return dir_map.get(path)

    async def fake_exists(path: str) -> bool:
        calls.append(f"stat:{path}")
        return path in existing_set

    async def fake_scan() -> list[str]:
        calls.append("scan:/proc")
        return proc_list

    async def fake_probe(ip: str) -> str | None:
        calls.append(f"probe:{ip}")
        return probe_map.get(ip)

    detector = ClusterDetector(
        file_reader=fake_read,
        dir_lister=fake_list,
        path_checker=fake_exists,
        path_realizer=fake_realpath,
        proc_scanner=fake_scan,
        peer_prober=fake_probe,
        monotonic=clock,
        ssh_config_path=ssh_config_path,
        ssh_probe=ssh_probe,
    )
    return detector, calls, clock


def evidence_for(
    active: frozenset[str],
) -> tuple[dict[str, str], dict[str, list[str]], list[str], list[str]]:
    """Fake-seam fixtures for the given signal set."""
    files: dict[str, str] = {}
    dirs: dict[str, list[str]] = {}
    existing: list[str] = []
    procs: list[str] = []
    if "qsfp_200g_link" in active:
        dirs[NET_CLASS_DIR] = ["enp65s0", "eth0", "lo"]
        files[f"{NET_CLASS_DIR}/enp65s0/speed"] = f"{QSFP_SPEED}\n"
        files[f"{NET_CLASS_DIR}/enp65s0/operstate"] = "up\n"
        if "infiniband_present" in active:
            files[f"{INFINIBAND_CLASS_DIR}/mlx5_0/board_id"] = "NVD0000000087\n"
            files[f"{INFINIBAND_CLASS_DIR}/mlx5_0/fw_ver"] = "28.45.4028\n"
    if "infiniband_present" in active:
        dirs[INFINIBAND_CLASS_DIR] = ["mlx5_0"]
        dirs[f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports"] = ["1"]
        files[f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports/1/phys_state"] = "5: LinkUp\n"
        files[f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports/1/state"] = "4: ACTIVE\n"
    if "netplan_sync_marker" in active:
        existing.append(NETPLAN_MARKER_PATHS[0])
    if "ssh_peer_aliases" in active:
        files[TEST_SSH_CONFIG_PATH] = SSH_CONFIG
    if "cluster_packages" in active:
        files[DPKG_STATUS_PATH] = DPKG_STATUS
    if "orchestrator_procs" in active:
        procs.extend(["slurmd", "kubelet"])
    return files, dirs, existing, procs


class StubClusterDetector:
    """Sentinel detector for the identity-hook tests (protocol-shaped)."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.calls = 0

    async def detect(self) -> dict[str, Any]:
        self.calls += 1
        return self._payload


# --------------------------------------------------------------------------
# Pure parsers (recorded-style fixtures)
# --------------------------------------------------------------------------


def test_parse_arp_entries_complete_rows_only() -> None:
    assert parse_arp_entries(ARP_TABLE) == [
        ("10.10.0.2", "enp65s0"),
        ("10.10.0.3", "enp65s0"),
        ("10.10.0.4", "enp66s0"),
        ("10.10.0.2", "enp66s0"),
        ("192.168.1.50", "eth0"),
    ]  # header, 0x0-incomplete and 0.0.0.0 rows dropped


def test_parse_ssh_peer_aliases_sync_pattern() -> None:
    assert parse_ssh_peer_aliases(SSH_CONFIG) == ["spark-node1", "spark-node2", "spark-*"]


def test_parse_dpkg_installed_packages() -> None:
    assert parse_dpkg_installed(DPKG_STATUS) == {"bash", "lldpd", "nvidia-spark-avahi-conf"}


def test_parse_dpkg_installed_excludes_deinstalled_config_files() -> None:
    assert parse_dpkg_installed(DPKG_STATUS_WITH_REMOVED) == {"bash"}


async def test_resolve_path_symlink_loop_never_raises(tmp_path: Path) -> None:
    first = tmp_path / "loop_a"
    second = tmp_path / "loop_b"
    first.symlink_to(second)
    second.symlink_to(first)
    resolved = await resolve_path(str(first))
    assert resolved is None or isinstance(resolved, str)


async def test_resolve_path_runtime_error_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def raise_loop(self: Path, strict: bool = False) -> Path:
        raise RuntimeError(f"Symlink loop: {self} (strict={strict})")

    monkeypatch.setattr(Path, "resolve", raise_loop)
    assert await resolve_path("/sys/class/net/enp65s0/device") is None


async def test_resolve_path_resolves_symlink_target(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("x")
    link = tmp_path / "link"
    link.symlink_to(target)
    assert await resolve_path(str(link)) == str(target.resolve())


async def test_cluster_packages_ignores_deinstalled_packages() -> None:
    detector, _, _ = make_detector(files={DPKG_STATUS_PATH: DPKG_STATUS_WITH_REMOVED})
    result = await detector.detect()
    assert "cluster_packages" not in result["signals"]
    assert result["score"] == 0


# --------------------------------------------------------------------------
# Table-driven combos (weights, group threshold)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("active", "expected_score", "expected_eligible"),
    [
        # Every strong signal ALONE stays below the group threshold — the
        #  false-positive gate (solo Spark, QSFP up, no peers).
        (frozenset({"qsfp_200g_link"}), 3, False),
        (frozenset({"infiniband_present"}), 3, False),
        (frozenset({"netplan_sync_marker"}), 3, False),
        # Medium / weak signals alone never reach the threshold.
        (frozenset({"ssh_peer_aliases"}), 2, False),
        (frozenset({"cluster_packages"}), 1, False),
        (frozenset({"orchestrator_procs"}), 1, False),
        # Boundary: strong + medium == GROUP_THRESHOLD → eligible.
        (frozenset({"qsfp_200g_link", "ssh_peer_aliases"}), 5, True),
        # One below the boundary: medium + weak + weak.
        (frozenset({"ssh_peer_aliases", "cluster_packages", "orchestrator_procs"}), 4, False),
        # Two independent strong signals clear it (the IB device here is not
        # paired to the QSFP netdev; a paired one is covered by the solo test).
        (frozenset({"qsfp_200g_link", "infiniband_present"}), 6, True),
        # Everything at once (max score).
        (frozenset(SIGNAL_WEIGHTS), 13, True),
        # Missing everything → honest empty assessment.
        (frozenset(), 0, False),
    ],
)
async def test_signal_combinations_score_and_threshold(
    active: frozenset[str], expected_score: int, expected_eligible: bool
) -> None:
    files, dirs, existing, procs = evidence_for(active)
    detector, _, _ = make_detector(files=files, dirs=dirs, existing=existing, procs=procs)
    result = await detector.detect()
    assert result["score"] == expected_score
    assert result["eligible"] is expected_eligible
    assert result["eligible"] is (expected_score >= GROUP_THRESHOLD)
    # qsfp_links rides WITH qsfp_200g_link (per-link detail of the same
    # signal) — the expected keys are the active set plus the rider.
    expected_signals = set(active) | ({"qsfp_links"} if "qsfp_200g_link" in active else set())
    assert set(result["signals"]) == expected_signals
    assert result["peers"] == []


async def test_signal_details_are_the_evidence() -> None:
    files, dirs, existing, procs = evidence_for(frozenset(SIGNAL_WEIGHTS))
    # The PCI match pairs mlx5_0 with the QSFP netdev (one physical link, so
    # it is suppressed from infiniband_present); mlx5_1 is a second, unpaired
    # active IB device that still proves the infiniband_present signal.
    files = {
        **files,
        f"{INFINIBAND_CLASS_DIR}/mlx5_1/ports/1/phys_state": "5: LinkUp\n",
        f"{INFINIBAND_CLASS_DIR}/mlx5_1/ports/1/state": "4: ACTIVE\n",
    }
    dirs = {
        **dirs,
        INFINIBAND_CLASS_DIR: ["mlx5_0", "mlx5_1"],
        f"{INFINIBAND_CLASS_DIR}/mlx5_1/ports": ["1"],
    }
    reals = {
        f"{NET_CLASS_DIR}/enp65s0/device": "/sys/devices/pci0/0000:01:00.0",
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/device": "/sys/devices/pci0/0000:01:00.0",
    }
    detector, _, _ = make_detector(
        files=files, dirs=dirs, existing=existing, procs=procs, realpaths=reals
    )
    result = await detector.detect()
    # qsfp_links: the per-link detail rider on qsfp_200g_link — the fixture
    # wires operstate+speed and the matched IB identity; the paired mlx5_0 is
    # not double-counted, mlx5_1 is the independent active IB device.
    assert result["signals"] == {
        "qsfp_200g_link": ["enp65s0"],
        "qsfp_links": [
            {
                "interface": "enp65s0",
                "operstate": "up",
                "speed_mbps": 200000,
                "ib_device": "mlx5_0",
                "board_id": "NVD0000000087",
                "fw_ver": "28.45.4028",
            }
        ],
        "infiniband_present": ["mlx5_1"],
        "netplan_sync_marker": NETPLAN_MARKER_PATHS[0],
        "ssh_peer_aliases": ["spark-node1", "spark-node2", "spark-*"],
        "cluster_packages": ["lldpd", "nvidia-spark-avahi-conf"],
        "orchestrator_procs": ["kubelet", "slurmd"],
    }


async def test_solo_spark_qsfp_up_no_peers_below_group_threshold() -> None:
    """Realistic false-positive gate: solo Spark with the QSFP 200G link up
    (operstate up), its paired mlx5 RDMA port LinkUp/ACTIVE, ARP neighbour
    incomplete, no peers — stays below the group threshold because the
    paired IB device is the same physical link and is not counted twice."""
    files = {
        f"{NET_CLASS_DIR}/enp65s0/speed": f"{QSFP_SPEED}\n",
        f"{NET_CLASS_DIR}/enp65s0/operstate": "up\n",
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports/1/phys_state": "5: LinkUp\n",
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports/1/state": "4: ACTIVE\n",
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/board_id": "NVD0000000087\n",
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/fw_ver": "28.45.4028\n",
        PROC_NET_ARP: ARP_SOLO,
    }
    dirs = {
        NET_CLASS_DIR: ["enp65s0", "eth0", "lo"],
        INFINIBAND_CLASS_DIR: ["mlx5_0"],
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports": ["1"],
    }
    reals = {
        f"{NET_CLASS_DIR}/enp65s0/device": "/sys/devices/pci0/0000:01:00.0",
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/device": "/sys/devices/pci0/0000:01:00.0",
    }
    detector, _, _ = make_detector(files=files, dirs=dirs, realpaths=reals)
    result = await detector.detect()
    assert result["score"] < GROUP_THRESHOLD
    assert result["eligible"] is False
    assert result["peers"] == []
    assert "infiniband_present" not in result["signals"]
    assert result["signals"] == {
        "qsfp_200g_link": ["enp65s0"],
        "qsfp_links": [
            {
                "interface": "enp65s0",
                "operstate": "up",
                "speed_mbps": 200000,
                "ib_device": "mlx5_0",
                "board_id": "NVD0000000087",
                "fw_ver": "28.45.4028",
            }
        ],
    }


async def test_infiniband_netdev_pairing_fires_when_port_state_unreadable() -> None:
    """Pairing fallback: an up netdev paired to the IB device (real Linux
    sysfs ``<ibdev>/device/net/<iface>`` layout) counts as active even when
    the IB port state files are absent/unreadable."""
    files = {f"{NET_CLASS_DIR}/enp65s0/operstate": "up\n"}
    dirs = {
        NET_CLASS_DIR: ["enp65s0", "eth0"],
        INFINIBAND_CLASS_DIR: ["mlx5_0"],
    }
    existing = [f"{INFINIBAND_CLASS_DIR}/mlx5_0/device/net/enp65s0"]
    detector, _, _ = make_detector(files=files, dirs=dirs, existing=existing)
    result = await detector.detect()
    assert result["signals"]["infiniband_present"] == ["mlx5_0"]
    assert result["score"] == WEIGHT_STRONG


@pytest.mark.parametrize(
    "phys_state",
    [
        "6: LinkErrorRecovery\n",
        "7: Phy Test\n",
        "4: Training\n",
        "3: Disabled\n",
        "1: No state change\n",
    ],
)
async def test_infiniband_transient_or_error_phys_state_not_active(
    phys_state: str,
) -> None:
    """Only up/active states count (LinkErrorRecovery/Phy Test are not)."""
    files = {
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports/1/phys_state": phys_state,
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports/1/state": "1: DOWN\n",
    }
    dirs = {
        INFINIBAND_CLASS_DIR: ["mlx5_0"],
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports": ["1"],
    }
    detector, _, _ = make_detector(files=files, dirs=dirs)
    result = await detector.detect()
    assert "infiniband_present" not in result["signals"]
    assert result["score"] == 0


async def test_infiniband_link_layer_alone_is_not_active() -> None:
    """The link_layer field (Ethernet/InfiniBand) is not a state signal."""
    files = {
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports/1/link_layer": "InfiniBand\n",
    }
    dirs = {
        INFINIBAND_CLASS_DIR: ["mlx5_0"],
        f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports": ["1"],
    }
    detector, _, _ = make_detector(files=files, dirs=dirs)
    result = await detector.detect()
    assert "infiniband_present" not in result["signals"]
    assert result["score"] == 0


async def test_infiniband_dir_without_active_port_is_not_cluster_evidence() -> None:
    detector, _, _ = make_detector(
        dirs={INFINIBAND_CLASS_DIR: ["mlx5_0"]},
    )
    result = await detector.detect()
    assert "infiniband_present" not in result["signals"]
    assert result["score"] == 0


async def test_infiniband_active_port_fires_signal() -> None:
    detector, _, _ = make_detector(
        files={
            f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports/1/phys_state": "5: LinkUp\n",
            f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports/1/state": "4: ACTIVE\n",
        },
        dirs={
            INFINIBAND_CLASS_DIR: ["mlx5_0"],
            f"{INFINIBAND_CLASS_DIR}/mlx5_0/ports": ["1"],
        },
    )
    result = await detector.detect()
    assert result["signals"]["infiniband_present"] == ["mlx5_0"]
    assert result["score"] == WEIGHT_STRONG


async def test_ssh_peer_aliases_survive_home_resolution_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _no_home(_cls: type[Path]) -> Path:
        raise RuntimeError("no home directory")

    monkeypatch.setattr(Path, "home", classmethod(_no_home))
    detector, _, _ = make_detector(ssh_config_path=None)
    result = await detector.detect()
    assert result["signals"] == {}
    assert result["eligible"] is False


# --------------------------------------------------------------------------
# Peer discovery (ARP, proc-only)
# --------------------------------------------------------------------------


async def test_peers_from_arp_on_cluster_ifaces_only() -> None:
    detector, _, _ = make_detector(
        files={
            f"{NET_CLASS_DIR}/enp65s0/speed": f"{QSFP_SPEED}\n",
            PROC_NET_ARP: ARP_TABLE,
        },
        dirs={NET_CLASS_DIR: ["enp65s0", "enp66s0", "eth0"]},
    )
    result = await detector.detect()
    # Complete enp* entries only; duplicate IPs deduped; sorted.
    assert result["peers"] == ["10.10.0.2", "10.10.0.3", "10.10.0.4"]


async def test_no_cluster_ifaces_no_peers() -> None:
    detector, _, _ = make_detector(
        files={PROC_NET_ARP: ARP_TABLE},
        dirs={NET_CLASS_DIR: ["eth0", "lo"]},
    )
    result = await detector.detect()
    assert result["peers"] == []
    assert result["signals"] == {}
    assert result["score"] == 0


async def test_netplan_marker_prefers_etc_then_run() -> None:
    detector, _, _ = make_detector(existing=list(NETPLAN_MARKER_PATHS))
    result = await detector.detect()
    assert result["signals"]["netplan_sync_marker"] == NETPLAN_MARKER_PATHS[0]

    detector, _, _ = make_detector(existing=[NETPLAN_MARKER_PATHS[1]])
    result = await detector.detect()
    assert result["signals"]["netplan_sync_marker"] == NETPLAN_MARKER_PATHS[1]
    assert result["score"] == WEIGHT_STRONG
    assert result["eligible"] is False


# --------------------------------------------------------------------------
# Optional SSH probe (opt-in, default off)
# --------------------------------------------------------------------------


def _peer_fixture() -> tuple[dict[str, str], dict[str, list[str]]]:
    return (
        {
            f"{NET_CLASS_DIR}/enp65s0/speed": f"{QSFP_SPEED}\n",
            PROC_NET_ARP: ARP_TABLE,
        },
        {NET_CLASS_DIR: ["enp65s0", "enp66s0", "eth0"]},
    )


async def test_ssh_probe_off_by_default() -> None:
    files, dirs = _peer_fixture()
    detector, calls, _ = make_detector(files=files, dirs=dirs, probes={"10.10.0.2": "NVIDIA GB10"})
    result = await detector.detect()
    assert result["peers"] == ["10.10.0.2", "10.10.0.3", "10.10.0.4"]
    assert "ssh_probe" not in result["signals"]
    assert not any(call.startswith("probe:") for call in calls)


async def test_ssh_probe_opt_in_records_gpu_names_unweighted() -> None:
    files, dirs = _peer_fixture()
    detector, calls, _ = make_detector(
        files=files,
        dirs=dirs,
        ssh_probe=True,
        probes={"10.10.0.2": "NVIDIA GB10", "10.10.0.3": "NVIDIA GB10", "10.10.0.4": None},
    )
    result = await detector.detect()
    assert result["signals"]["ssh_probe"] == {
        "10.10.0.2": "NVIDIA GB10",
        "10.10.0.3": "NVIDIA GB10",
        "10.10.0.4": None,
    }
    assert result["score"] == WEIGHT_STRONG  # informational, never weighted
    assert len([call for call in calls if call.startswith("probe:")]) == 3


# --------------------------------------------------------------------------
# TTL cache (caller-driven re-evaluation, 5 min)
# --------------------------------------------------------------------------


async def test_detector_re_evaluates_only_after_interval() -> None:
    clock = FakeClock()
    detector, calls, clock = make_detector(
        files={f"{NET_CLASS_DIR}/enp65s0/speed": f"{QSFP_SPEED}\n"},
        dirs={NET_CLASS_DIR: ["enp65s0"]},
        clock=clock,
    )
    first = await detector.detect()
    count_after_first = len(calls)
    assert count_after_first > 0

    second = await detector.detect()
    assert second == first
    assert len(calls) == count_after_first  # served from cache

    clock.advance(REVALUATE_INTERVAL)
    third = await detector.detect()
    assert third == first
    assert len(calls) > count_after_first  # re-evaluated after the TTL


# --------------------------------------------------------------------------
# Module-level convenience + identity hook (family gating)
# --------------------------------------------------------------------------


async def test_module_level_detect_returns_shape_on_this_host() -> None:
    """Real readers, machine-independent invariants (CI is never a Spark)."""
    result = await detect()
    assert set(result) == {"score", "signals", "peers", "eligible"}
    assert isinstance(result["score"], int)
    assert result["eligible"] is (result["score"] >= GROUP_THRESHOLD)
    assert set(result["signals"]) <= set(SIGNAL_WEIGHTS) | {"ssh_probe"}


async def test_identity_merges_cluster_for_spark_family() -> None:
    stub = StubClusterDetector(CLUSTER_PAYLOAD)
    registry = ProviderRegistry([StubProvider("spark", SPARK_IDENTITY)])
    identity = await IdentityResolver(registry, cluster_detector=stub).get()
    assert identity["cluster"] == CLUSTER_PAYLOAD
    assert stub.calls == 1


async def test_identity_omits_cluster_key_for_non_spark() -> None:
    stub = StubClusterDetector(CLUSTER_PAYLOAD)
    registry = ProviderRegistry([StubProvider("jetson", JETSON_IDENTITY)])
    identity = await IdentityResolver(registry, cluster_detector=stub).get()
    assert "cluster" not in identity  # no cluster key noise on Jetsons
    assert stub.calls == 0
