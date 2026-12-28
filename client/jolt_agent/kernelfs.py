# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Text parsers for kernel files shared by providers and controls."""

from __future__ import annotations


def parse_meminfo(text: str) -> dict[str, int]:
    """``/proc/meminfo`` → ``{key: value in kB}`` (first numeric token)."""
    result: dict[str, int] = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        tokens = rest.split()
        if not tokens:
            continue
        try:
            result[key.strip()] = int(tokens[0])
        except ValueError:
            continue
    return result


def parse_mem_sleep_states(text: str) -> list[str]:
    """All offered sleep states: ``[s2idle] deep`` → ``["s2idle", "deep"]``."""
    return [token.strip("[]") for token in text.split() if token.strip("[]")]


__all__ = ["parse_mem_sleep_states", "parse_meminfo"]
