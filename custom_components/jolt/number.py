"""Number platform for the Jetson integration.

``number.<dev>_gpu_scaling_3d`` Ⓓ — the GPU 3D-scaling knob, offered ONLY
when the agent's snapshot serves a non-null ``3d_scaling`` value in the
``stats`` section (no report ⇒ no entity —
the knob never appears as a control-less ornament). Diagnostic category,
percentage unit (the code's type is a 0–100 float), disabled by default
like the other Ⓓ rows.

The capability gate is setup-time; the telemetry gate is late-bound when
the entry has no snapshot yet (fresh SSE setup forwards platforms before
the first frame): the platform subscribes and adds the entity on the first
snapshot that reports ``3d_scaling``. The setup-time ghost purge is
deferred the same way (``sensor_sync.py::_purge_scaling_ghost`` skips the
purge without a snapshot and whenever the ``stats`` section is null/absent),
so a customized registry row survives a degraded start and is adopted when
``3d_scaling`` later arrives instead of being deleted on guesswork.

The entity posts ``{"value": <int>}`` to ``POST /api/v1/control/gpu_scaling_3d``
through the generic control surface; agents without that control family
answer a clean 404, which lands in the standard error surface (``last_action``
+ repair issue). No pending state is held — the 202 ack is the confirmation;
the served ``3d_scaling`` value (when the agent reports one) is the state.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.number import NumberEntity
from homeassistant.const import PERCENTAGE, EntityCategory

from . import JetsonRuntimeData
from .control import (
    JetsonControlEntity,
    async_purge_control_entities,
    control_family_enabled,
    get_control_panel,
    resolve_capabilities,
)
from .platform import PlatformContext, after_snapshot, device_platform

# Entity updates read the entry coordinator's cache — no per-entity I/O,
# so the platform never throttles (Silver parallel-updates).
PARALLEL_UPDATES = 0

# The jtop ``set_scaling_3D`` gate: only boards whose jtop provider found a
# GPU offer this entity (row "GPU clocks / railgate Ⓓ").
GPU_SCALING_CONTROL = "gpu_scaling_3d"

#: The stats-section key the entity is gated on.
SCALING_STAT_KEY = "3d_scaling"


class GpuScaling3dNumber(JetsonControlEntity, NumberEntity):
    """GPU 3D scaling 0–100 Ⓓ, gated on a served ``3d_scaling`` value."""

    _attr_entity_registry_enabled_default = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "gpu_scaling_3d"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_min_value = 0.0
    _attr_native_max_value = 100.0
    _attr_native_step = 1.0

    @property
    def native_value(self) -> float | None:
        """The served ``3d_scaling`` percent; unknown when absent/non-numeric."""
        data = self.coordinator.data
        stats = data.sections.get("stats") if data is not None else None
        value = (stats or {}).get(SCALING_STAT_KEY)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return float(value)

    async def async_set_native_value(self, value: float) -> None:
        """POST ``{"value": <int>}``; failures land in the error surface."""
        await self._async_fire(GPU_SCALING_CONTROL, {"value": int(value)})


def _gpu_scaling_offered(capabilities: Mapping[str, Any]) -> bool:
    return capabilities.get("gpu_available") is True


def _scaling_reported(runtime: JetsonRuntimeData) -> bool:
    """True when the current snapshot serves a non-null ``3d_scaling``."""
    data = runtime.coordinator.data
    stats = data.sections.get("stats") if data is not None else None
    if not isinstance(stats, Mapping):
        return False
    return stats.get(SCALING_STAT_KEY) is not None


def _add_scaling_entity(ctx: PlatformContext) -> None:
    ctx.add_entities(
        [
            GpuScaling3dNumber(
                ctx.coordinator,
                panel=get_control_panel(ctx.hass, ctx.entry),
                **ctx.entity_kwargs(suffix="gpu_scaling_3d"),
            )
        ]
    )


async def _build(ctx: PlatformContext) -> None:
    """Build the Ⓓ GPU-scaling number (capability + telemetry gated)."""
    if not control_family_enabled(ctx.entry.options, GPU_SCALING_CONTROL):
        async_purge_control_entities(
            ctx.hass,
            ctx.entry,
            ctx.device_id,
            "number",
            suffixes=("gpu_scaling_3d",),
        )
        return
    if not _gpu_scaling_offered(resolve_capabilities(ctx.runtime)):
        return
    after_snapshot(
        ctx,
        lambda: _scaling_reported(ctx.runtime),
        lambda: _add_scaling_entity(ctx),
    )


async_setup_entry = device_platform("number", _build)
