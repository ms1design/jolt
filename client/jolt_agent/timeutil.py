# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Shared wall-clock formatting for persisted state and telemetry stamps."""

from __future__ import annotations

from datetime import datetime, timezone


def now_iso() -> str:
    """Current UTC timestamp at whole-second precision."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


__all__ = ["now_iso"]
