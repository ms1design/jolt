# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Provider-registry fallback order (jtop → spark → stub).

The *import-based* wiring order (``default_registry()``: jtop when the
device-only library imports, else spark, else stubs) is already pinned by
``test_provider_jtop.py`` (``test_default_registry_*``) — referenced here,
not duplicated. What those tests do NOT cover is the runtime chain
behaviour this module pins:

- first *ready* provider wins a section (priority);
- an unready jtop (service down) lets the next provider take over with an
  empty ``errors`` map — a degraded jtop must not surface as a failed
  payload while a working provider sits behind it;
- a stub at the tail of the chain covers sections no real provider can
  fill (``engines`` on DGX Spark), keeping the payload null-free.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from test_provider_jtop import (
    RECORDED_CPU,
    RECORDED_GPU,
    FakeJtop,
    FakeJtopError,
)
from test_provider_jtop import make_provider as make_jtop_provider
from test_provider_spark import (
    SPARK_COMMANDS,
    SPARK_DIRS,
    SPARK_FILES,
)
from test_provider_spark import make_provider as make_spark_provider

from jolt_agent.providers import ProviderRegistry, StubProvider
from jolt_agent.providers.base import SECTIONS
from jolt_agent.providers.jtop_provider import JTopyProvider


class _BatchCountingProvider(StubProvider):
    """Stub recording every snapshot() call's requested section list."""

    def __init__(self) -> None:
        super().__init__("batch-counting")
        self.calls: list[list[str]] = []

    async def snapshot(self, sections: Sequence[str]) -> dict[str, Any]:
        self.calls.append(list(sections))
        return await super().snapshot(sections)


async def test_registry_batches_generic_provider_once_per_tick() -> None:
    """A generic provider is asked once per registry snapshot (not once per
    section); its missing sections fall through to later providers."""
    provider = _BatchCountingProvider()
    registry = ProviderRegistry([provider])
    data, errors = await registry.snapshot(["cpu", "gpu", "memory"])
    assert errors == {}
    assert set(data) == {"cpu", "gpu", "memory"}
    assert provider.calls == [["cpu", "gpu", "memory"]]


async def test_chain_priority_first_ready_provider_wins() -> None:
    """With both providers ready, the earlier chain entry serves the section
    (jtop fidelity wins over the spark fallback shape)."""
    jtop_provider, _ = make_jtop_provider(cpu=RECORDED_CPU, gpu=RECORDED_GPU)
    spark_provider, _ = make_spark_provider(commands=dict(SPARK_COMMANDS))
    registry = ProviderRegistry([jtop_provider, spark_provider])
    data, errors = await registry.snapshot(["cpu", "gpu"])
    assert errors == {}
    assert "cores" in data["cpu"]  # jtop shape — not spark's cpu_0/cpu_1 shape
    assert "GPU" in data["gpu"]


async def test_unready_jtop_spark_takes_over() -> None:
    """jtop importable but its service down → spark (second in chain) fills
    the sections; the per-provider failure is swallowed and ``errors`` stays
    empty because the chain recovered."""
    dead_client = FakeJtop(cpu=RECORDED_CPU)
    dead_client.start_error = FakeJtopError("The jtop.service is not active.")
    spark_provider, _ = make_spark_provider(files=dict(SPARK_FILES), commands=dict(SPARK_COMMANDS))
    registry = ProviderRegistry([JTopyProvider(dead_client), spark_provider])
    data, errors = await registry.snapshot(["cpu", "gpu"])
    assert errors == {}
    assert set(data["cpu"]) >= {"total", "cpu_0"}  # spark shape took over
    assert data["gpu"]["name"] == "NVIDIA GB10"


async def test_three_provider_chain_stub_covers_what_real_providers_cannot() -> None:
    """Full jtop → spark → stub chain: unready jtop is skipped, spark fills
    what DGX OS can serve, and the stub tail covers ``engines`` (no DGX OS
    source) so no section comes back null."""
    dead_client = FakeJtop()
    dead_client.start_error = FakeJtopError("socket missing")
    spark_provider, _ = make_spark_provider(
        files=dict(SPARK_FILES), dirs=dict(SPARK_DIRS), commands=dict(SPARK_COMMANDS)
    )
    registry = ProviderRegistry(
        [JTopyProvider(dead_client), spark_provider, StubProvider("stub-spark")]
    )
    assert registry.providers == ("jtop", "spark", "stub-spark")
    data, errors = await registry.snapshot(list(SECTIONS))
    assert errors == {}
    assert set(data["cpu"]) >= {"total", "cpu_0"}  # spark filled it
    assert data["engines"] == {}  # stub tail: present (empty), not null
    # The board section is the canonical flat mapping — the spark
    # identity hardware lands on its canonical key.
    assert data["board"]["model"] == "NVIDIA DGX Spark"  # spark identity (DMI)
    assert all(value is not None for value in data.values())  # null-free payload


class _MalformedSnapshotProvider(StubProvider):
    """Provider returning a non-dict snapshot (violates the protocol)."""

    async def snapshot(self, _sections: Sequence[str]) -> dict[str, Any]:
        return None  # type: ignore[return-value]


class _MalformedDetailedProvider(StubProvider):
    """Provider returning a malformed snapshot_detailed pair."""

    async def snapshot_detailed(
        self, _sections: Sequence[str]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        return None, None  # type: ignore[return-value]


class _BadDetailedErrorsProvider(StubProvider):
    """snapshot_detailed with a non-dict error value for one section."""

    async def snapshot_detailed(
        self, _sections: Sequence[str]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        return {}, {"cpu": "not-a-problem"}


async def test_registry_never_raises_on_malformed_snapshot_return() -> None:
    registry = ProviderRegistry([_MalformedSnapshotProvider("bad")])
    data, errors = await registry.snapshot(["cpu", "gpu"])
    assert data == {"cpu": None, "gpu": None}
    assert set(errors) == {"cpu", "gpu"}
    assert all(err["code"] == "internal_error" for err in errors.values())


async def test_registry_never_raises_on_malformed_detailed_return() -> None:
    registry = ProviderRegistry([_MalformedDetailedProvider("bad")])
    data, errors = await registry.snapshot(["cpu"])
    assert data == {"cpu": None}
    assert errors["cpu"]["code"] == "internal_error"


async def test_registry_sanitizes_non_dict_detailed_error() -> None:
    registry = ProviderRegistry([_BadDetailedErrorsProvider("bad")])
    data, errors = await registry.snapshot(["cpu"])
    assert data == {"cpu": None}
    assert errors["cpu"] == {
        "code": "internal_error",
        "message": "provider failure",
        "retryable": True,
    }


async def test_registry_single_section_fallback_handles_malformed_return() -> None:
    class _RaisesThenMalformed(StubProvider):
        async def snapshot(self, sections: Sequence[str]) -> dict[str, Any]:
            if len(sections) > 1:
                raise RuntimeError("batch read failed")
            return None  # type: ignore[return-value]

    registry = ProviderRegistry([_RaisesThenMalformed("bad")])
    data, errors = await registry.snapshot(["cpu", "gpu"])
    assert data == {"cpu": None, "gpu": None}
    assert set(errors) == {"cpu", "gpu"}
