# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Board-info unit tests: canonical mapping + pure parsers.

The static stdlib layer reads the REAL host (cached, guarded) — assertions
here target the pure functions and the deterministic provider-layer
mappings only; host-dependent keys are only checked for never-raising.
"""

from __future__ import annotations

import pytest

from jolt_agent.providers import board_info
from jolt_agent.providers.board_info import (
    collect_board,
    hardware_identity_fields,
    jtop_board_fields,
    local_ip,
    merge_board,
    parse_meminfo_totals,
    parse_os_release,
    static_board_fields,
)

OS_RELEASE_UBUNTU = """NAME="Ubuntu"
VERSION="24.04 LTS (Noble Numbat)"
ID=ubuntu
PRETTY_NAME="Ubuntu 24.04.4 LTS"
"""

MEMINFO = """MemTotal:       131334928 kB
MemFree:          2048000 kB
SwapTotal:        4194304 kB
SwapFree:         4194304 kB
"""

JTOP_BOARD = {
    "hardware": {
        "Model": "NVIDIA Jetson AGX Thor Developer Kit",
        "699-level Part Number": "699-13834-0008-400 G.5",
        "P-Number": "p3834-0008",
        "Module": "NVIDIA Jetson AGX Thor  (Developer kit)",
        "SoC": "tegra264",
        "CUDA Arch BIN": "11.0",
        "Serial Number": "1423025073362",
        "BoardIDs": ["350-13834-3000 A01"],
        "L4T": "38.4.0",
        "Jetpack": "7.2",
    },
    "platform": {
        "Machine": "aarch64",
        "System": "Linux",
        "Distribution": "Ubuntu 24.04 Noble Numbat",
        "Release": "6.8.12-tegra",
    },
    "libraries": {
        "CUDA": "13.0.48",
        "OpenCV": "4.8.0",
        "cuDNN": "9.12.0",
        "TensorRT": "10.13.3.9",
        "VPI": "4.0.5.0",
    },
}


def test_parse_os_release_pretty_name() -> None:
    assert parse_os_release(OS_RELEASE_UBUNTU) == "Ubuntu 24.04.4 LTS"


def test_parse_os_release_falls_back_to_name_version() -> None:
    text = 'NAME="Custom"\nVERSION="1.0"\n'
    assert parse_os_release(text) == "Custom 1.0"
    assert parse_os_release("ID=custom\n") is None


def test_parse_meminfo_totals_mib() -> None:
    memory_mib, swap_mib = parse_meminfo_totals(MEMINFO)
    assert memory_mib == 128256.8
    assert swap_mib == 4096.0
    assert parse_meminfo_totals("garbage") == (None, None)


def test_local_ip_never_raises() -> None:
    # Sandbox networks vary; the contract is only "str | None, never raises".
    assert local_ip() is None or isinstance(local_ip(), str)


def test_static_board_fields_never_raise_and_are_cached() -> None:
    first = static_board_fields()
    assert static_board_fields() == first  # cached layer
    assert "hostname" in first  # this test host has one


def test_static_board_fields_recomputes_ip_after_dhcp_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board_info.reset_static_cache()
    try:
        addresses = iter(["192.168.1.10", "192.168.1.20"])
        monkeypatch.setattr(board_info, "local_ip", lambda: next(addresses))
        first = static_board_fields()
        second = static_board_fields()
        assert first["ip"] == "192.168.1.10"
        assert second["ip"] == "192.168.1.20"
        assert second["hostname"] == first["hostname"]  # static fields stay cached
    finally:
        board_info.reset_static_cache()


def test_static_board_fields_ip_none_at_startup_not_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board_info.reset_static_cache()
    try:
        monkeypatch.setattr(board_info, "local_ip", lambda: None)
        first = static_board_fields()
        assert first["ip"] is None
        monkeypatch.setattr(board_info, "local_ip", lambda: "10.0.0.5")
        second = static_board_fields()
        assert second["ip"] == "10.0.0.5"
    finally:
        board_info.reset_static_cache()


def test_jtop_board_fields_maps_every_layer() -> None:
    fields = jtop_board_fields(JTOP_BOARD)
    assert fields["part_number"] == "699-13834-0008-400 G.5"
    assert fields["p_number"] == "p3834-0008"
    assert fields["module"] == "NVIDIA Jetson AGX Thor  (Developer kit)"
    assert fields["soc"] == "tegra264"
    assert fields["cuda_arch_bin"] == "11.0"
    assert fields["l4t"] == "38.4.0"
    assert fields["jetpack"] == "7.2"
    assert fields["board_ids"] == ["350-13834-3000 A01"]
    assert fields["machine"] == "aarch64"
    assert fields["distribution"] == "Ubuntu 24.04 Noble Numbat"
    assert fields["release"] == "6.8.12-tegra"
    assert fields["cuda"] == "13.0.48"
    assert fields["cudnn"] == "9.12.0"
    assert fields["tensorrt"] == "10.13.3.9"
    assert fields["vpi"] == "4.0.5.0"
    assert fields["opencv"] == "4.8.0"
    # Vulkan/OpenCV-Cuda are deliberately not canonical diagnostics fields
    assert "vulkan" not in fields


def test_jtop_board_fields_tolerates_missing_layers() -> None:
    assert jtop_board_fields({}) == {}
    assert jtop_board_fields({"hardware": {"SoC": "tegra234"}}) == {"soc": "tegra234"}


def test_hardware_identity_fields_maps_jtop_style_keys() -> None:
    fields = hardware_identity_fields(
        {"Module": "", "Model": "DGX Spark", "P-Number": "", "SoC": "GB10", "L4T": None}
    )
    assert fields == {"model": "DGX Spark", "soc": "GB10"}  # empty/None dropped


def test_merge_board_later_layer_wins_and_empty_drops() -> None:
    merged = merge_board(
        {"release": "stdlib-release", "ip": None, "module": ""},
        {"release": "jtop-release", "board_ids": []},
    )
    assert merged == {"release": "jtop-release"}


def test_collect_board_overlays_provider_on_static() -> None:
    board = collect_board({"hostname": "override"})
    assert board["hostname"] == "override"  # provider layer wins
    static = static_board_fields()
    for key in ("system", "machine", "release"):
        if key in static:
            assert board[key] == static[key]


def test_jetpack_fallback_derives_from_table_on_miss() -> None:
    """jtop's exact-match Jetpack table misses patch OTA revisions (the
    Orin ships L4T 39.2.1; jtop 7.2 tables 39.2.0) — the empty value is
    derived from the table's nearest same-major.minor entry instead of
    dropping the entity. Exact hits pass through; unknown families and a
    missing table stay empty."""
    table = {"39.2.0": "7.2 GA", "39.0.0": "7.2 EA", "38.4.0": "7.2"}
    derive = board_info._jetpack_fallback
    assert derive("39.2.1", table) == "7.2 GA"  # patch OTA → nearest minor
    assert derive("39.2.0", table) == "7.2 GA"  # exact hit untouched
    assert derive("39.9.9", table) == "7.2 GA"  # same major, max patch
    assert derive("99.0.1", table) == ""  # unknown family


def test_jtop_board_fields_jetpack_branch() -> None:
    """The fields-level branch: empty jetpack + known l4t → derived value;
    an explicit jetpack is never overwritten."""
    from unittest.mock import patch

    board = {
        "hardware": {"L4T": "39.2.1", "Jetpack": ""},
        "platform": {},
        "libraries": {},
    }
    with patch.object(board_info, "_jetpack_fallback", return_value="7.2 GA"):
        fields = board_info.jtop_board_fields(board)
    assert fields["jetpack"] == "7.2 GA"

    explicit = {
        "hardware": {"L4T": "38.4.0", "Jetpack": "7.2"},
        "platform": {},
        "libraries": {},
    }
    assert board_info.jtop_board_fields(explicit)["jetpack"] == "7.2"
