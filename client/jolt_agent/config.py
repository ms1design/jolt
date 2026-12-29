# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Runtime configuration for jolt-agent: bind address, port, interval clamps."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8720
DEFAULT_INTERVAL = 2.0

# Agent interval band. The 1 s floor is the integration policy floor
# (HA options 2 s default / 1 s min); jtop itself can go down to 0.5 s.
MIN_INTERVAL = 1.0
MAX_INTERVAL = 60.0


def default_state_dir() -> Path:
    """Return the default per-user state directory."""
    return Path("~/.local/share/jolt-agent").expanduser()


def clamp_interval(value: float) -> float:
    """Clamp a requested telemetry interval into the jtop-supported band."""
    return max(MIN_INTERVAL, min(MAX_INTERVAL, float(value)))


@dataclass(frozen=True)
class AgentConfig:
    """Immutable agent configuration.

    ``interval`` is clamped into [``MIN_INTERVAL``, ``MAX_INTERVAL``] on
    construction, so every consumer sees a valid band value.
    """

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    interval: float = DEFAULT_INTERVAL
    state_dir: Path = field(default_factory=default_state_dir)
    include_processes: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "interval", clamp_interval(self.interval))
