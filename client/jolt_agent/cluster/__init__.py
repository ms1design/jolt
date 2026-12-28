# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""DGX Spark cluster membership detection — package surface.

Re-exports the family constant the detection gates on so consumers
(:class:`jolt_agent.identity.IdentityResolver`) need one import.
"""

from __future__ import annotations

from jolt_agent.cluster.detect import (
    FAMILY_DGX_SPARK,
    ClusterDetector,
    ClusterDetectorProtocol,
)

__all__ = [
    "FAMILY_DGX_SPARK",
    "ClusterDetector",
    "ClusterDetectorProtocol",
]
