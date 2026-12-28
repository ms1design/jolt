# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Identity chain: merge order, empty-Module fallthrough, caching.

Device-id provenance: ``sources`` names the answering
provider; ``device_id`` delegates to the shared chain when
wired, else serial-or-fingerprinted-hash.
"""

from __future__ import annotations

import functools
import hashlib
import socket
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from jolt_agent import identity as identity_module
from jolt_agent.device_id import ResolvedDeviceId, resolve_device_id
from jolt_agent.identity import (
    DGX_RELEASE_PATH,
    DMI_PRODUCT_NAME_PATH,
    IdentityResolver,
    read_text_file,
)
from jolt_agent.providers import ProviderRegistry, StubProvider

JTOP_BOARD: dict[str, Any] = {
    "hardware": {
        "Module": "Jetson Orin Nano Developer Kit",
        "Model": "p3767-0005",
        "P-Number": "p3767-0005",
        "Serial Number": "1426025000001",
        "SoC": "tegra234",
        "L4T": "R36 (release)",
        "Jetpack": "6.2",
    }
}

EMPTY_MODULE_BOARD: dict[str, Any] = {
    "hardware": {"Module": "", "Model": "", "P-Number": "p3834-0008"}
}

SPARK_IDENTITY: dict[str, Any] = {
    "family": "dgx-spark",
    "hardware": {"Module": "", "Model": "DGX Spark"},
}


def make_resolver(
    board: dict[str, Any] | None,
    files: dict[str, str] | None = None,
    commands: dict[str, str] | None = None,
    provider_name: str = "jtop",
) -> tuple[IdentityResolver, list[str]]:
    """Wire a resolver with fake file/command backends; returns call log."""
    calls: list[str] = []
    files = files or {}
    commands = commands or {}

    async def fake_read(path: str) -> str | None:
        calls.append(f"read:{path}")
        return files.get(path)

    async def fake_command(command: Sequence[str]) -> str | None:
        calls.append("cmd:" + " ".join(command))
        return commands.get(command[0])

    registry = ProviderRegistry([StubProvider(provider_name, board if board is not None else {})])
    return IdentityResolver(registry, file_reader=fake_read, command_runner=fake_command), calls


async def test_jtop_board_wins_and_skips_fallbacks() -> None:
    resolver, calls = make_resolver(JTOP_BOARD)
    identity = await resolver.get()
    assert identity["module"] == "Jetson Orin Nano Developer Kit"
    assert identity["serial"] == "1426025000001"
    assert identity["device_id"] == "1426025000001"
    assert identity["sources"] == ["jtop"]
    # known board -> no fallback MODEL reads; the meminfo probe (GPU vram)
    # is unconditional
    assert calls == ["read:/proc/meminfo"]


async def test_meminfo_yields_vram_gib() -> None:
    """CR4: the memory_total_gib value itself -- /proc/meminfo kB -> GiB
    (1 decimal); malformed lines degrade, absent file -> key absent."""
    resolver, _ = make_resolver(
        JTOP_BOARD,
        files={"/proc/meminfo": "MemTotal:       131072321 kB\nSwapTotal:     x kB\n"},
    )
    identity = await resolver.get()
    assert identity["memory_total_gib"] == round(131072321 / 1024**2, 1)

    resolver, _ = make_resolver(JTOP_BOARD, files={"/proc/meminfo": "garbage\n"})
    assert "memory_total_gib" not in await resolver.get()

    resolver, _ = make_resolver(JTOP_BOARD)
    assert "memory_total_gib" not in await resolver.get()


async def test_manufacturer_passthrough_when_jtop_serves_it() -> None:
    """Consolidation item 6: jtop ``Manufacturer`` → identity field; never invented."""
    board = {"hardware": {**JTOP_BOARD["hardware"], "Manufacturer": "NVIDIA"}}
    resolver, _ = make_resolver(board)
    identity = await resolver.get()
    assert identity["manufacturer"] == "NVIDIA"

    # jtop serves no manufacturer today — the key stays absent, not fabricated.
    resolver, _ = make_resolver(JTOP_BOARD)
    identity = await resolver.get()
    assert "manufacturer" not in identity


async def test_empty_module_falls_through_to_device_tree() -> None:
    resolver, calls = make_resolver(
        EMPTY_MODULE_BOARD,
        files={"/proc/device-tree/model": "NVIDIA T4000"},
    )
    identity = await resolver.get()
    assert identity["module"] is None  # empty Module never becomes an error
    assert identity["model"] == "NVIDIA T4000"
    assert "device_tree" in identity["sources"]
    # device tree answered -> DGX fallbacks not attempted
    assert not any(
        path in call for call in calls for path in (DMI_PRODUCT_NAME_PATH, DGX_RELEASE_PATH)
    )


async def test_read_text_file_strips_device_tree_nul(tmp_path: Path) -> None:
    path = tmp_path / "model"
    path.write_bytes(b"NVIDIA Orin Nano Developer Kit\x00\n")
    assert await read_text_file(str(path)) == "NVIDIA Orin Nano Developer Kit"
    assert await read_text_file(str(tmp_path / "missing")) is None


async def test_dgx_chain_when_device_tree_absent() -> None:
    resolver, _ = make_resolver(
        EMPTY_MODULE_BOARD,
        files={
            DMI_PRODUCT_NAME_PATH: "DGX Spark",
            DGX_RELEASE_PATH: "DGX OS 7.1.1\nmore",
        },
        commands={"nvidia-smi": "GB10"},
        provider_name="spark",
    )
    identity = await resolver.get()
    assert identity["model"] == "DGX Spark"
    assert identity["dgx_release"] == "DGX OS 7.1.1"
    assert identity["gpu_name"] == "GB10"
    # The sources label names the provider that answered —
    # on DGX OS that is "spark", never a hardcoded "jtop".
    assert set(identity["sources"]) == {"spark", "dmi", "dgx_release", "nvidia_smi"}


async def test_fully_unknown_board_still_valid() -> None:
    resolver, _ = make_resolver(None)
    identity = await resolver.get()
    assert identity["module"] is None
    assert len(identity["device_id"]) == 16  # hash fallback
    int(identity["device_id"], 16)  # hex


async def test_cache_resolves_once_and_rev_bumps_on_change() -> None:
    board = dict(JTOP_BOARD)
    registry = ProviderRegistry([StubProvider("stub", board)])
    resolver = IdentityResolver(registry)
    first = await resolver.get()
    second = await resolver.get()
    assert first == second
    assert resolver.rev == 1

    board["hardware"]["Module"] = "Renamed Board"
    third = await resolver.refresh()
    assert third["module"] == "Renamed Board"
    assert resolver.rev == 2


# --------------------------------------------------------------------------
# Device-id unification: one chain, collision-proof fallback
# --------------------------------------------------------------------------


async def test_device_id_delegates_to_injected_chain() -> None:
    """With a chain wired, ``device_id`` is the chain's value — not the hash."""
    board: dict[str, Any] = {"hardware": {"Module": "M", "Serial Number": "JTOP-SERIAL"}}
    registry = ProviderRegistry([StubProvider("jtop", board)])
    resolver = IdentityResolver(
        registry,
        device_id_resolver=lambda: ResolvedDeviceId(value="CHAIN-ID", source="persisted"),
    )
    identity = await resolver.resolve()
    assert identity["serial"] == "JTOP-SERIAL"  # the serial is still reported
    assert identity["device_id"] == "CHAIN-ID"  # but the id comes from the chain


async def test_device_id_parity_with_mdns_chain(tmp_path: Path) -> None:
    """API ``device_id`` == mDNS chain value by construction.

    Even when jtop reports a serial, the id follows the shared
    ``resolve_device_id`` chain — the same one the mDNS announcement (and
    therefore the integration ``unique_id``) resolves through.
    """
    (tmp_path / "device-id").write_text("PERSISTED-ID\n", encoding="ascii")
    board: dict[str, Any] = {"hardware": {"Module": "M", "Serial Number": "JTOP-SERIAL"}}
    registry = ProviderRegistry([StubProvider("jtop", board)])
    resolver = IdentityResolver(
        registry,
        device_id_resolver=functools.partial(
            resolve_device_id, tmp_path, serial_reader=lambda: None
        ),
    )
    identity = await resolver.get()
    chain = resolve_device_id(tmp_path, serial_reader=lambda: None)
    assert chain.source == "persisted"
    assert identity["device_id"] == chain.value == "PERSISTED-ID"


async def test_fully_unknown_board_hash_includes_host_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Serial-less boards of one model must not collapse onto one id.

    The hash basis carries the hostname + keyed machine-id digest, so two
    hosts resolving to the same (module, model, gpu_name) still diverge —
    and the old ``sha256("||")`` collapse is gone.
    """
    monkeypatch.setattr(identity_module, "_host_fingerprint", lambda: "host-a|digest-a")
    resolver_a, _ = make_resolver(None)
    id_a = str((await resolver_a.get())["device_id"])

    monkeypatch.setattr(identity_module, "_host_fingerprint", lambda: "host-b|digest-b")
    resolver_b, _ = make_resolver(None)
    id_b = str((await resolver_b.get())["device_id"])

    assert id_a != id_b
    assert id_a != hashlib.sha256(b"||").hexdigest()[:16]  # the old collapse


# --------------------------------------------------------------------------
# Startup exception isolation (logged fallback)
# --------------------------------------------------------------------------


class _RaisingResolveResolver(IdentityResolver):
    async def resolve(self) -> dict[str, Any]:
        raise RuntimeError("simulated resolve failure")


async def test_refresh_falls_back_when_resolve_raises() -> None:
    registry = ProviderRegistry([StubProvider("stub")])
    resolver = _RaisingResolveResolver(registry)
    identity = await resolver.refresh()
    assert identity["agent"]
    assert identity["sources"] == []
    assert identity["device_id"]
    assert resolver.rev == 1
    assert await resolver.get() == identity


async def test_resolve_uses_safe_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing ``gethostname`` degrades the hostname field, never resolve."""

    def _raise() -> str:
        raise OSError("no hostname")

    monkeypatch.setattr(socket, "gethostname", _raise)
    resolver, _ = make_resolver(JTOP_BOARD)
    identity = await resolver.resolve()
    assert identity["hostname"] is None
    assert identity["serial"] == "1426025000001"


class _RaisingClusterDetector:
    async def detect(self) -> dict[str, Any]:
        raise RuntimeError("simulated cluster failure")


async def test_resolve_survives_cluster_detection_failure() -> None:
    registry = ProviderRegistry([StubProvider("spark", SPARK_IDENTITY)])
    resolver = IdentityResolver(registry, cluster_detector=_RaisingClusterDetector())
    identity = await resolver.get()
    assert identity["cluster"] == {
        "score": 0,
        "signals": {},
        "peers": [],
        "eligible": False,
    }
