# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Smoke tests: version single-sourcing and the ``--version`` CLI path."""

import re
import subprocess
import sys

from jolt_agent import __version__


def test_version_is_semver() -> None:
    """The single-sourced version must be a plain semver string."""
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__) is not None


def test_cli_prints_version() -> None:
    """``python -m jolt_agent --version`` prints exactly the version."""
    result = subprocess.run(
        [sys.executable, "-m", "jolt_agent", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == __version__
