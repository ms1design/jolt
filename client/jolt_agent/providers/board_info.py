# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Canonical ``board`` section assembly shared by every provider.

The integration's diagnostics sensors read ONE canonical, flat mapping —
each provider contributes what it actually knows:

- the **static layer** (stdlib: hostname, IP, kernel, distro, arch, memory/
  swap totals) — computed once, cached; every field guarded, never raises;
- the **provider layer** — the jtop nested ``board`` dict (``hardware`` /
  ``platform`` / ``libraries``) or the Spark identity ``hardware`` dict,
  mapped key-for-key onto the canonical names.

Every canonical field is None-able and *sourced, never fabricated*: a field
missing in every layer is simply absent from the payload.
"""

from __future__ import annotations

import platform
import socket
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from jolt_agent.kernelfs import parse_meminfo

OS_RELEASE_PATH = "/etc/os-release"
PROC_MEMINFO_PATH = "/proc/meminfo"

# jtop ``board.platform`` keys → canonical names.
_PLATFORM_MAP: dict[str, str] = {
    "Machine": "machine",
    "System": "system",
    "Distribution": "distribution",
    "Release": "release",
}

# jtop ``board.libraries`` keys → canonical names (the five versions the
# diagnostics list asks for; Vulkan/OpenCV-Cuda stay out).
_LIBRARIES_MAP: dict[str, str] = {
    "CUDA": "cuda",
    "cuDNN": "cudnn",
    "TensorRT": "tensorrt",
    "VPI": "vpi",
    "OpenCV": "opencv",
}

# jtop-style ``hardware`` dict keys → canonical names (jtop board hardware
# AND the Spark identity hardware share this vocabulary).
_HARDWARE_MAP: dict[str, str] = {
    "Module": "module",
    "Model": "model",
    "699-level Part Number": "part_number",
    "P-Number": "p_number",
    "Serial Number": "serial_number",
    "BoardIDs": "board_ids",
    "SoC": "soc",
    "CUDA Arch BIN": "cuda_arch_bin",
    "L4T": "l4t",
    "Jetpack": "jetpack",
}

# The static layer is machine-invariant for the life of the process (kernel,
# distro, arch, hostname, totals) — computed once per agent run. The IP is
# deliberately NOT cached: DHCP renewal / interface changes must show up on
# the next board snapshot, and a startup ``None`` route must not stick.
_static_cache: dict[str, Any] | None = None


def parse_os_release(text: str) -> str | None:
    """``/etc/os-release`` → distribution string: ``PRETTY_NAME``, else
    ``NAME VERSION``; None when neither is present."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        value = value.strip().strip('"').strip("'")
        fields[key.strip()] = value
    pretty = fields.get("PRETTY_NAME")
    if pretty:
        return pretty
    name, version = fields.get("NAME"), fields.get("VERSION")
    joined = " ".join(part for part in (name, version) if part)
    return joined or None


def parse_meminfo_totals(text: str) -> tuple[float | None, float | None]:
    """``/proc/meminfo`` → ``(memory_total_mib, swap_total_mib)``, 0-swap → 0.0."""
    totals_kib = parse_meminfo(text)
    return (
        _kib_to_mib(totals_kib.get("MemTotal")),
        _kib_to_mib(totals_kib.get("SwapTotal")),
    )


def _kib_to_mib(value: int | None) -> float | None:
    return None if value is None else round(value / 1024.0, 1)


def local_ip() -> str | None:
    """Primary outgoing IPv4 of this host (UDP-connect trick, no packet sent).

    None when no route exists — an absent IP is never an error.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.0", 9))  # TEST-NET-1: routing decision only
        address: str = probe.getsockname()[0]
        return address or None
    except OSError:
        return None
    finally:
        probe.close()


def static_board_fields() -> dict[str, Any]:
    """The cached stdlib layer; every field guarded (never raises).

    Hostname/kernel/distro/totals are cached for the process lifetime; the
    primary IP is recomputed on every call so DHCP/interface changes are
    reflected on the next board snapshot instead of pinning a stale address.
    """
    global _static_cache
    if _static_cache is None:
        fields: dict[str, Any] = {
            "hostname": platform.node() or None,
            "system": platform.system() or None,
            "machine": platform.machine() or None,
            "release": platform.release() or None,
            "distribution": _guarded(_read_distribution),
        }
        memory_total, swap_total = _guarded_meminfo()
        fields["memory_total_mib"] = memory_total
        fields["swap_total_mib"] = swap_total
        _static_cache = fields
    fields = dict(_static_cache)
    fields["ip"] = _guarded(local_ip)
    return fields


def reset_static_cache() -> None:
    """Test seam: drop the cached static layer (not part of ``__all__``)."""
    global _static_cache
    _static_cache = None


def _guarded(call: Callable[[], Any]) -> object:
    try:
        return call()
    except Exception:
        return None


def _read_distribution() -> str | None:
    try:
        text = Path(OS_RELEASE_PATH).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return parse_os_release(text)


def _guarded_meminfo() -> tuple[float | None, float | None]:
    try:
        text = Path(PROC_MEMINFO_PATH).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, None
    return parse_meminfo_totals(text)


def _jetpack_fallback(l4t: str, table: Mapping[str, str] | None = None) -> str:
    """Jetpack derived from jtop's own table when the exact L4T misses.

    jtop's ``NVIDIA_JETPACK`` maps EXACT L4T strings; a patch-level OTA
    revision the table lacks (e.g. device ``39.2.1`` vs tabled ``39.2.0``)
    yields an empty string, and the whole entity would vanish. The nearest
    same-major.minor entry is the honest answer — the GA line the device
    ships from — and stays sourced entirely from jtop's own data.
    """
    if table is None:
        try:
            from jtop.core.jetson_variables import NVIDIA_JETPACK  # type: ignore

            table = NVIDIA_JETPACK
        except ImportError:  # pragma: no cover - jtop is a runtime dep
            return ""
    table = {str(k): str(v) for k, v in table.items()} if table else {}
    if not l4t or l4t in table:
        return table.get(l4t, "")
    minor_prefix = ".".join(l4t.split(".")[:2]) + "."
    candidates = {k: v for k, v in table.items() if k.startswith(minor_prefix)}
    if not candidates:
        major_prefix = l4t.split(".")[0] + "."
        candidates = {k: v for k, v in table.items() if k.startswith(major_prefix)}
    if not candidates:
        return ""
    return table[max(candidates)]


def jtop_board_fields(board: Mapping[str, Any]) -> dict[str, Any]:
    """Canonical fields from the nested jtop ``board`` dict (any layer absent)."""
    layers = [
        _mapped(board.get("platform"), _PLATFORM_MAP),
        _mapped(board.get("libraries"), _LIBRARIES_MAP),
        _mapped(board.get("hardware"), _HARDWARE_MAP),
    ]
    fields = merge_board(*layers)
    if not fields.get("jetpack") and fields.get("l4t"):
        fields["jetpack"] = _jetpack_fallback(str(fields["l4t"]))
    return fields


def hardware_identity_fields(hardware: Mapping[str, Any]) -> dict[str, Any]:
    """Canonical fields from a jtop-style ``hardware`` identity dict."""
    return merge_board(_mapped(hardware, _HARDWARE_MAP))


def _mapped(source: object, mapping: Mapping[str, str]) -> dict[str, Any]:
    if not isinstance(source, Mapping):
        return {}
    result: dict[str, Any] = {}
    for source_key, canonical in mapping.items():
        if source_key in source:
            result[canonical] = source[source_key]
    return result


def merge_board(*layers: Mapping[str, Any]) -> dict[str, Any]:
    """Merge canonical layers (later wins); None/empty values are dropped."""
    merged: dict[str, Any] = {}
    for layer in layers:
        for key, value in layer.items():
            if value is None or value == "" or value == []:
                continue
            merged[key] = value
    return merged


def collect_board(*provider_layers: Mapping[str, Any]) -> dict[str, Any]:
    """Full canonical board section: static stdlib layer + provider layers."""
    return merge_board(static_board_fields(), *provider_layers)


__all__ = [
    "collect_board",
    "hardware_identity_fields",
    "jtop_board_fields",
    "local_ip",
    "merge_board",
    "parse_meminfo_totals",
    "parse_os_release",
    "static_board_fields",
]
