# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Provider registry with per-section failure isolation, plus stub providers.

``default_registry()`` wires the chain at runtime: the
full-fidelity ``JTopyProvider`` when the device-only ``jtop`` library
is importable, else the DGX ``SparkProvider`` when its module is
present, else minimal valid stubs so the whole API surface (ping/identity/
status) works end to end on build/CI machines.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from jolt_agent.providers.base import SECTIONS, Provider, ProviderError
from jolt_agent.providers.board_info import hardware_identity_fields
from jolt_agent.providers.jtop_provider import JTopyProvider, jtop_available

LOGGER = logging.getLogger("jolt_agent.providers")

STUB_IDENTITY: dict[str, Any] = {
    "hardware": {
        "Module": "Jetson Orin Nano Developer Kit",
        "Model": "p3767-0005",
        "P-Number": "p3767-0005",
        "BoardIDs": ["350-13767-3000 A00"],
        "Serial Number": "STUB-SERIAL",
        "SoC": "tegra234",
        "L4T": "R36 (release)",
        "Jetpack": "6.2",
        "CUDA Arch BIN": "8.7;11.4",
    }
}

STUB_SNAPSHOT: dict[str, Any] = {
    "stats": {"state": "stub"},
    "cpu": {"total": {"user": 0.0}},
    "gpu": {"load": 0},
    "memory": {"used": 0.0},
    "temperature": {},
    "power": {},
    "fan": {},
    "health": {},
    "engines": {},
    "disk": {},
    # canonical flat board shape — same mapping as real providers
    "board": hardware_identity_fields(STUB_IDENTITY["hardware"]),
}


class StubProvider:
    """Minimal valid provider used until real implementations land."""

    def __init__(self, provider_name: str, identity: dict[str, Any] | None = None) -> None:
        self._name = provider_name
        self._identity = identity if identity is not None else STUB_IDENTITY

    @property
    def name(self) -> str:
        return self._name

    async def identity(self) -> dict[str, Any] | None:
        return self._identity

    async def snapshot(self, sections: Sequence[str]) -> dict[str, Any]:
        return {name: STUB_SNAPSHOT[name] for name in sections if name in STUB_SNAPSHOT}

    async def capabilities(self) -> dict[str, Any]:
        return {"providers": [self._name], "controls": [], "nvpmodel_models": []}


class ProviderRegistry:
    """Owns the ordered provider chain; one bad provider never 500s a request.

    ``snapshot()`` walks the chain per section: the first provider
    that fills a section wins; only if *no* provider fills it does the section
    come back ``null`` with an ``errors`` entry.
    """

    def __init__(self, providers: Sequence[Provider]) -> None:
        self._providers: list[Provider] = list(providers)
        self._capabilities: dict[str, Any] = {
            "providers": [],
            "controls": [],
            "nvpmodel_models": [],
        }
        self._capabilities_rev = 0

    @property
    def providers(self) -> tuple[str, ...]:
        """Names of the registered providers, in priority order."""
        return tuple(provider.name for provider in self._providers)

    @property
    def chain(self) -> tuple[Provider, ...]:
        """The provider objects, in priority order (wiring seam)."""
        return tuple(self._providers)

    @property
    def capabilities(self) -> dict[str, Any]:
        """Capabilities aggregated by the last ``probe()`` run."""
        return self._capabilities

    @property
    def capabilities_rev(self) -> int:
        """Revision counter bumped when a probe changes the capabilities."""
        return self._capabilities_rev

    async def probe(self) -> dict[str, Any]:
        """Run the startup capability probe across all providers.

        The three aggregate keys (providers/controls/nvpmodel_models) are
        merged across the chain; provider-specific extra keys (e.g. the
        jtop provider's ``gpu_available``/``family``/``jetson_clocks``)
        pass through with first-provider-wins priority. Stub-only registries
        keep serving exactly the three aggregate keys.
        """
        caps: dict[str, Any] = {"providers": [], "controls": [], "nvpmodel_models": []}
        for provider in self._providers:
            try:
                result = await provider.capabilities()
            except Exception:
                LOGGER.warning("capability probe failed for %s", provider.name, exc_info=True)
                continue
            caps["providers"].append(provider.name)
            caps["controls"].extend(result.get("controls", []))
            caps["nvpmodel_models"].extend(result.get("nvpmodel_models", []))
            for key, value in result.items():
                if key not in caps:
                    caps[key] = value
        if caps != self._capabilities:
            self._capabilities_rev += 1
        self._capabilities = caps
        return caps

    async def identity_named(self) -> tuple[str, dict[str, Any]] | None:
        """Return ``(provider name, identity)`` of the first non-empty answer.

        Provenance honesty: ``identity.sources``
        must name the provider that actually answered — on DGX OS that is
        ``spark``, never the hardcoded ``jtop``.
        """
        for provider in self._providers:
            try:
                result = await provider.identity()
            except Exception:
                LOGGER.warning("identity probe failed for %s", provider.name, exc_info=True)
                continue
            if result:
                return provider.name, result
        return None

    async def identity(self) -> dict[str, Any] | None:
        """Return the first non-empty provider identity, or None."""
        named = await self.identity_named()
        return named[1] if named is not None else None

    async def snapshot(self, sections: Sequence[str]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Build a snapshot with per-section failure isolation.

        Returns ``(sections, errors)``: a section no provider could fill is
        ``None`` and, when a provider explicitly failed, carries an ``errors``
        entry. This method never raises for a misbehaving provider.

        Providers are asked once per tick (not once per section): a provider
        may expose ``snapshot_detailed(sections)`` returning ``(data,
        section_errors)`` for a single batched device read; a generic
        provider gets one batched ``snapshot(sections)`` call and, only when
        that raises, falls back to per-section calls to isolate the failure.
        """
        data: dict[str, Any] = dict.fromkeys(sections)
        errors: dict[str, Any] = {}
        pending = list(data)
        failures: dict[str, dict[str, Any]] = {}

        async def _single_section(
            provider: Provider, section: str
        ) -> tuple[bool, Any, dict[str, Any] | None]:
            try:
                part = await provider.snapshot([section])
            except ProviderError as exc:
                return False, None, exc.as_problem()
            except Exception:
                LOGGER.warning(
                    "provider %s failed on section %s", provider.name, section, exc_info=True
                )
                return (
                    False,
                    None,
                    {
                        "code": "internal_error",
                        "message": "provider failure",
                        "retryable": True,
                    },
                )
            if not isinstance(part, dict):
                LOGGER.warning(
                    "provider %s returned a malformed snapshot for section %s",
                    provider.name,
                    section,
                )
                return (
                    False,
                    None,
                    {
                        "code": "internal_error",
                        "message": "provider failure",
                        "retryable": True,
                    },
                )
            if section in part:
                return True, part[section], None
            return False, None, None

        for provider in self._providers:
            if not pending:
                break
            detailed = getattr(provider, "snapshot_detailed", None)
            if callable(detailed):
                try:
                    part, part_errors = await detailed(pending)
                except ProviderError as exc:
                    failure = exc.as_problem()
                    for section in pending:
                        failures[section] = failure
                    continue
                except Exception:
                    LOGGER.warning(
                        "provider %s failed on sections %s",
                        provider.name,
                        ",".join(pending),
                        exc_info=True,
                    )
                    failure = {
                        "code": "internal_error",
                        "message": "provider failure",
                        "retryable": True,
                    }
                    for section in pending:
                        failures[section] = failure
                    continue
                if not isinstance(part, dict) or not isinstance(part_errors, dict):
                    LOGGER.warning(
                        "provider %s returned a malformed detailed snapshot",
                        provider.name,
                    )
                    failure = {
                        "code": "internal_error",
                        "message": "provider failure",
                        "retryable": True,
                    }
                    for section in pending:
                        failures[section] = failure
                    continue
                for section, value in part.items():
                    if section in pending:
                        data[section] = value
                        pending.remove(section)
                        failures.pop(section, None)
                for section, failure in part_errors.items():
                    if section in pending:
                        failures[section] = (
                            failure
                            if isinstance(failure, dict)
                            else {
                                "code": "internal_error",
                                "message": "provider failure",
                                "retryable": True,
                            }
                        )
                continue
            # Generic provider: one batched call first; only a raised
            # ProviderError/exception falls back to per-section isolation.
            try:
                part = await provider.snapshot(list(pending))
            except Exception:
                for section in list(pending):
                    found, value, section_failure = await _single_section(provider, section)
                    if found:
                        data[section] = value
                        pending.remove(section)
                        failures.pop(section, None)
                    elif section_failure is not None:
                        failures[section] = section_failure
            else:
                if not isinstance(part, dict):
                    LOGGER.warning(
                        "provider %s returned a malformed snapshot for sections %s",
                        provider.name,
                        ",".join(pending),
                    )
                    failure = {
                        "code": "internal_error",
                        "message": "provider failure",
                        "retryable": True,
                    }
                    for section in pending:
                        failures[section] = failure
                    continue
                for section, value in part.items():
                    if section in pending:
                        data[section] = value
                        pending.remove(section)
                        failures.pop(section, None)

        for section in pending:
            final_failure = failures.get(section)
            if final_failure is not None:
                errors[section] = final_failure
        return data, errors


def _build_jtop_provider(
    interval: float | None = None, *, include_processes: bool = False
) -> JTopyProvider | None:
    """``JTopyProvider`` when the ``jtop`` library imports; else None.

    ``jtop`` is a device-only dependency — build/CI machines never have it,
    and a broken device install must degrade to the fallback chain, never
    crash the agent at startup. ``interval`` is the configured sampling
    cadence (the jtop client construction interval) when known;
    ``include_processes`` exposes the legacy ``cpu.processes`` table.
    """
    try:
        if not jtop_available():
            return None
        return JTopyProvider(
            interval=interval if interval is not None else 2.0,
            include_processes=include_processes,
        )
    except Exception:
        LOGGER.warning("jtop provider unavailable", exc_info=True)
        return None


def _build_spark_provider() -> Provider | None:
    """``SparkProvider`` when its module is importable; else None.

    Loaded via importlib on purpose: the module can be absent (non-device
    hosts) and a plain ``from ... import`` would then
    be both a hard runtime error and a mypy failure.
    """
    try:
        module = importlib.import_module("jolt_agent.providers.spark_provider")
        spark_provider: Provider = module.SparkProvider()
        return spark_provider
    except ImportError:
        LOGGER.debug("spark provider module absent", exc_info=True)
        return None
    except Exception:
        LOGGER.warning("spark provider import failed", exc_info=True)
        return None


def _dgx_spark_host() -> bool:
    """True on DGX Spark-class hosts (cheap sync probes, registry-build time).

    Mirrors ``SparkProvider.detect_family``'s signals without the async
    machinery: the release file's DGX_NAME or a DMI product_name naming
    DGX/GB10. DGX OS always carries both; a non-Docker Jetson never does.
    """
    import re

    for path, pattern in (
        ("/etc/dgx-release", r"^DGX_NAME"),
        ("/sys/devices/virtual/dmi/id/product_name", r"dgx|gb10"),
    ):
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if re.search(pattern, text, re.IGNORECASE | re.MULTILINE):
            return True
    return False


def default_registry(
    interval: float | None = None, *, include_processes: bool = False
) -> ProviderRegistry:
    """Registry wired at runtime, host-shaped.

    Jetson: ``jtop -> spark -> stubs`` (unchanged). DGX Spark hosts flip the
    two live providers: jtop's GPU/power/engine sections are GB10-incomplete
    and its family detection keys on Jetson P-Numbers only, while the spark
    chain is the DGX-native source (nvidia-smi/psutil, ``dgx-spark`` family,
    the real control surface). ``interval`` is the configured stream/sampling
    interval passed to the jtop client when one is created; ``include_processes``
    opts into the legacy ``cpu.processes`` table (off by default).
    """
    dgx = _dgx_spark_host()
    spark_provider = None if not dgx else _build_spark_provider()
    jtop_provider = (
        None
        if dgx and spark_provider is not None
        else _build_jtop_provider(interval, include_processes=include_processes)
    )
    providers: list[Provider] = []
    if jtop_provider is not None:
        providers.append(jtop_provider)
    if spark_provider is not None:
        providers.append(spark_provider)
    elif not providers:
        # DGX detection missed but no jtop either: last-resort spark attempt
        fallback_spark = _build_spark_provider()
        if fallback_spark is not None:
            providers.append(fallback_spark)
    if not providers:
        providers = [StubProvider("stub-jtop"), StubProvider("stub-spark")]
    return ProviderRegistry(providers)


__all__ = [
    "SECTIONS",
    "JTopyProvider",
    "ProviderError",
    "ProviderRegistry",
    "StubProvider",
    "default_registry",
]
