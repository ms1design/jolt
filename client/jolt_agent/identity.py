# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Device identity resolution chain, cached with a change rev.

Ordered chain: jtop board dict -> device-tree model (Jetson L4T) -> DGX OS
fallbacks (DMI product name, ``/etc/dgx-release``, ``nvidia-smi`` GPU name).
An empty ``Module`` is *not* an error — it means "unknown P-Number", and the
chain simply falls through.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import socket
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from jolt_agent import __version__
from jolt_agent.cluster import ClusterDetector, ClusterDetectorProtocol
from jolt_agent.cluster.detect import empty_cluster_assessment
from jolt_agent.device_id import ResolvedDeviceId, keyed_machine_id_hash, read_machine_id
from jolt_agent.providers import ProviderRegistry
from jolt_agent.providers.spark_provider import FAMILY_DGX_SPARK
from jolt_agent.sysio import read_text_file
from jolt_agent.sysio import run_command as _run_command

DEVICE_TREE_PATHS: tuple[str, ...] = (
    "/proc/device-tree/model",
    "/sys/firmware/devicetree/base/model",
)
DMI_PRODUCT_NAME_PATH = "/sys/devices/virtual/dmi/id/product_name"
DGX_RELEASE_PATH = "/etc/dgx-release"

COMMAND_TIMEOUT = 5.0

LOGGER = logging.getLogger("jolt_agent.identity")

FileReader = Callable[[str], Awaitable[str | None]]
CommandRunner = Callable[[Sequence[str]], Awaitable[str | None]]
#: The shared device-id chain, injected by the app wiring so the
#: API identity and the mDNS announcement resolve through ONE chain.
#: Synchronous by design — :class:`IdentityResolver` offloads it.
DeviceIdResolver = Callable[[], ResolvedDeviceId]


async def run_command(command: Sequence[str]) -> str | None:
    """Identity command seam: shared runner pinned to the identity budget."""
    return await _run_command(command, timeout=COMMAND_TIMEOUT, check_returncode=False)


def _device_id(identity: dict[str, Any], *, fingerprint: str) -> str:
    """Hash of the stable identity strings plus a host fingerprint.

    The basis always carries ``fingerprint`` (hostname + keyed machine-id
    digest), so two serial-less boards of the same model — exactly the
    degraded-boot state — never collapse onto one id.
    """
    parts = [str(identity.get(key) or "") for key in ("module", "model", "gpu_name")]
    parts.append(fingerprint)
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _host_fingerprint() -> str:
    """Hostname + keyed machine-id digest — the collision-proof hash basis.

    The raw machine-id is never published (its man page marks it
    confidential); only its keyed digest joins the basis (device_id chain).
    """
    machine_id = read_machine_id()
    digest = keyed_machine_id_hash(machine_id) if machine_id else ""
    return f"{_safe_hostname() or ''}|{digest}"


def _safe_hostname() -> str | None:
    try:
        return socket.gethostname() or None
    except OSError:
        return None


def fallback_identity(*, device_id: str | None = None) -> dict[str, Any]:
    """Minimal serving identity used when full resolution cannot complete.

    Never raises: the device id falls back to a host-derived digest when no
    resolver value is supplied, so ping/identity keep answering during
    startup degradation.
    """
    hostname = _safe_hostname()
    if device_id is None:
        basis = f"{hostname or 'jolt'}|fallback"
        device_id = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
    return {
        "agent": __version__,
        "agent_semver": __version__,
        "module": None,
        "model": None,
        "hostname": hostname,
        "p_number": None,
        "serial": None,
        "soc": None,
        "l4t": None,
        "jetpack": None,
        "sources": [],
        "device_id": device_id,
    }


class IdentityResolver:
    """Aggregates provider identity per the contract chain, cached with a rev.

    ``get()`` resolves once and serves from cache; ``refresh()`` re-runs the
    chain and bumps ``rev`` only when the resolved identity changed (the
    integration re-reads ``/identity`` on a rev change). ``device_id``
    delegates to the injected chain when one is wired (one
    identity across mDNS and the API), else falls back to
    serial-or-fingerprinted-hash.
    """

    def __init__(
        self,
        registry: ProviderRegistry,
        *,
        file_reader: FileReader | None = None,
        command_runner: CommandRunner | None = None,
        cluster_detector: ClusterDetectorProtocol | None = None,
        device_id_resolver: DeviceIdResolver | None = None,
    ) -> None:
        self._registry = registry
        self._read_file: FileReader = file_reader or read_text_file
        self._run_command: CommandRunner = command_runner or run_command
        self._cluster: ClusterDetectorProtocol = cluster_detector or ClusterDetector()
        self._device_id_resolver: DeviceIdResolver | None = device_id_resolver
        self._cached: dict[str, Any] | None = None
        self._rev = 0

    @property
    def rev(self) -> int:
        """Revision counter; bumps whenever a refresh changes the identity."""
        return self._rev

    async def get(self) -> dict[str, Any]:
        """Return the cached identity, resolving it on first call."""
        if self._cached is None:
            return await self.refresh()
        return dict(self._cached)

    async def refresh(self) -> dict[str, Any]:
        """Re-resolve the chain; bump ``rev`` only when the result changes.

        Resolution errors never escape: with no cached identity a logged
        fallback is served (startup/ping keep working), and an existing
        cached identity is retained through a transient failure.
        """
        try:
            resolved = await self.resolve()
        except Exception:
            LOGGER.warning("identity resolution failed", exc_info=True)
            if self._cached is not None:
                return dict(self._cached)
            self._cached = await self._fallback_identity()
            self._rev = 1
            LOGGER.info(
                "fallback identity served",
                extra={"rev": self._rev, "sources": self._cached["sources"]},
            )
            return dict(self._cached)
        if self._cached is None:
            self._rev = 1
        elif resolved != self._cached:
            self._rev += 1
        self._cached = resolved
        LOGGER.info("identity resolved", extra={"rev": self._rev, "sources": resolved["sources"]})
        return dict(self._cached)

    async def _fallback_identity(self) -> dict[str, Any]:
        """Fallback identity with the shared device-id chain when available."""
        result = fallback_identity()
        try:
            result["device_id"] = await self._resolve_device_id(result)
        except Exception:
            LOGGER.warning("fallback device-id resolution failed", exc_info=True)
        return result

    async def resolve(self) -> dict[str, Any]:
        """Run the full identity chain once (no caching)."""
        sources: list[str] = []
        hardware: dict[str, Any] = {}
        identity: dict[str, Any] | None = None
        named = await self._registry.identity_named()
        if named is not None:
            provider_name, identity = named
            hardware = identity.get("hardware") or {}
            # Provenance: the provider that actually answered, never a
            # hardcoded label (DGX Spark answers via ``spark``).
            sources.append(provider_name)

        module = str(hardware.get("Module") or "").strip()
        result: dict[str, Any] = {
            "agent": __version__,
            "agent_semver": __version__,  # version negotiation()
            "module": module or None,
            "model": hardware.get("Model") or hardware.get("P-Number"),
            # The host's identity on the LAN: same-board fleets (two
            # identical AGX Orins) must not collapse to one display name —
            # the integration prefers this over the module string for the
            # device-registry name, keeping entity-id slugs collision-free.
            "hostname": _safe_hostname(),
            "p_number": hardware.get("P-Number"),
            "serial": hardware.get("Serial Number"),
            "soc": hardware.get("SoC"),
            "l4t": hardware.get("L4T"),
            "jetpack": hardware.get("Jetpack"),
            "sources": sources,
        }
        # Consolidation round item 6: the manufacturer is a runtime identity
        # field, never a hardcoded brand on the integration side. jtop does
        # not serve one today (no ``Manufacturer`` key in its hardware
        # vocabulary), so the key stays absent — the integration omits the
        # registry line instead of inventing one.
        manufacturer = hardware.get("Manufacturer")
        if manufacturer:
            result["manufacturer"] = manufacturer

        if not module:
            # Fallback A: device-tree model string (Jetson L4T). When it
            # answers, it replaces the bare P-Number as the display model.
            devtree_model: str | None = None
            for path in DEVICE_TREE_PATHS:
                devtree_model = await self._read_file(path)
                if devtree_model:
                    break
            if devtree_model:
                result["model"] = devtree_model
                sources.append("device_tree")

        if not module and "device_tree" not in sources:
            # Fallback B: DGX OS / GB10 (only when device tree did not answer).
            # Same chain semantics: a DGX-OS product name replaces the raw
            # P-Number as the display model.
            product = await self._read_file(DMI_PRODUCT_NAME_PATH)
            dgx_release = await self._read_file(DGX_RELEASE_PATH)
            if product:
                # Human-readable display model: prefer the release file's
                # DGX_PRETTY_NAME, else de-underscore the raw DMI token
                # ("NVIDIA_DGX_Spark" -> "NVIDIA DGX Spark").
                pretty = ""
                if dgx_release:
                    for line in dgx_release.splitlines():
                        if line.startswith("DGX_PRETTY_NAME="):
                            pretty = line.split("=", 1)[1].strip().strip('"')
                            break
                result["model"] = pretty or re.sub(r"[_-]+", " ", product).strip()
                sources.append("dmi")
            if dgx_release:
                result["dgx_release"] = dgx_release.splitlines()[0]
                sources.append("dgx_release")
            gpu_name = await self._run_command(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"]
            )
            if gpu_name:
                result["gpu_name"] = gpu_name
                sources.append("nvidia_smi")

        if (identity or {}).get("family") == FAMILY_DGX_SPARK:
            try:
                result["cluster"] = await self._cluster.detect()
            except Exception:
                LOGGER.warning("cluster detection failed; reporting ineligible", exc_info=True)
                result["cluster"] = empty_cluster_assessment()

        # GPU memory total. Jetson memory is UNIFIED — the same pool backs
        # CPU and GPU — so MemTotal is the VRAM size to the GiB; it lands
        # in the device model (``<product> <vram>``) via the integration.
        meminfo = await self._read_file("/proc/meminfo")
        if meminfo:
            for line in meminfo.splitlines():
                if line.startswith("MemTotal:"):
                    try:
                        kib = float(line.split()[1])
                    except (ValueError, IndexError):
                        break
                    result["memory_total_gib"] = round(kib / 1024**2, 1)
                    break

        result["device_id"] = await self._resolve_device_id(result)
        return result

    async def _resolve_device_id(self, identity: dict[str, Any]) -> str:
        """The unified device id.

        With an injected chain (``resolve_device_id`` over the shared state
        dir — the same one the mDNS announcement uses) its value wins, so
        mDNS ``unique_id`` and the API ``device_id`` agree by construction.
        Unwired (tests, upgrade self-check): serial when known, else a hash
        whose basis carries the hostname + keyed machine-id digest — the
        all-empty ``sha256("||")`` collapse is gone.
        """
        if self._device_id_resolver is not None:
            resolved = await asyncio.to_thread(self._device_id_resolver)
            return resolved.value
        serial = identity.get("serial")
        if serial:
            return str(serial)
        fingerprint = await asyncio.to_thread(_host_fingerprint)
        return _device_id(identity, fingerprint=fingerprint)
