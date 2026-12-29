# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""jolt-agent: on-device monitoring agent for Jetson / DGX Spark hosts.

Single source of truth for the package version; consumed by the build
config (hatch), the CLI, and the ``/identity`` endpoint.
"""

from __future__ import annotations

__version__ = "0.1.13"
