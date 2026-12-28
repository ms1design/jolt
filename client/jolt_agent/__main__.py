# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Command-line entry point for jolt-agent.

Supports ``python -m jolt_agent`` and the ``jolt-agent`` console
script (``jolt_agent.__main__:main``). The real surface lives in
:mod:`jolt_agent.cli`: ``serve`` runs the agent, ``token``
manages the bearer token. A bare invocation defaults to ``serve`` so the
systemd ``ExecStart=jolt-agent`` unit works.
"""

from __future__ import annotations

import sys

from jolt_agent.cli import main as main

if __name__ == "__main__":
    sys.exit(main())
