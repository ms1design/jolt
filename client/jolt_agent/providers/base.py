# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Provider interface and error taxonomy.

Real implementations: ``JTopyProvider`` and the DGX Spark provider.
Everything above this module works against the ``Provider`` protocol.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable

# Canonical snapshot sections (bullet 3). Unknown names are served
# as ``null`` without an error entry.
SECTIONS: tuple[str, ...] = (
    "stats",
    "cpu",
    "gpu",
    "memory",
    "temperature",
    "power",
    "fan",
    "health",
    "engines",
    "disk",
    "board",
)

# The default wire set: every canonical section except the engines block
# (rarely consumed; the integration's options default omits it too). A
# request without ``?sections=`` gets this narrowed set; an explicit
# ``?sections=engines`` still serves it.
DEFAULT_SECTIONS: tuple[str, ...] = tuple(name for name in SECTIONS if name != "engines")


@runtime_checkable
class Provider(Protocol):
    """Async read interface implemented by every hardware provider."""

    @property
    def name(self) -> str:
        """Short unique provider id (e.g. ``jtop``, ``spark``)."""

    async def identity(self) -> dict[str, Any] | None:
        """Return the provider-specific board identity dict, or None."""

    async def snapshot(self, sections: Sequence[str]) -> dict[str, Any]:
        """Return ``{section: data}`` for the sections this provider can fill."""

    async def capabilities(self) -> dict[str, Any]:
        """Return ``{providers, controls, nvpmodel_models}`` this provider exposes."""


class ProviderError(Exception):
    """A provider failed while serving a section.

    Maps 1:1 to a problem+json entry in the status ``errors`` map
    (``{code, message, retryable}``).
    """

    def __init__(
        self, message: str, *, code: str = "provider_error", retryable: bool = True
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable

    def as_problem(self) -> dict[str, Any]:
        """Return the problem+json body for this error."""
        return {"code": self.code, "message": str(self), "retryable": self.retryable}
