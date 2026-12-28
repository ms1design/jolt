# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""CI wrapper for ``client/tests/test_install.sh``.

The installer checks are plain bash (bats-less); this wrapper runs them from
``pytest client`` so the CI loop covers them. The script's own
output is the assertion detail — here we only gate on its exit code.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

_INSTALL_SH = Path(__file__).resolve().parent / "test_install.sh"


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
def test_install_script_checks() -> None:
    """Run the installer dry-run matrix; fail with the script's own report."""
    result = subprocess.run(
        ["bash", str(_INSTALL_SH)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
