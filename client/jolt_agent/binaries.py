# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Absolute paths for privileged host binaries the agent invokes.

Debian/JetPack/DGX OS usrmerge layouts place these in ``/usr/bin``.
Invoking absolute paths avoids PATH-dependent privilege selection and matches
the path-exact sudoers/polkit assets. Non-privileged lookups (``nvidia-smi``
telemetry, ``ssh``, ``killall``, ``avahi-daemon`` probes) stay PATH-resolved
on purpose so the agent works across distro layouts.
"""

from __future__ import annotations

SUDO_BIN = "/usr/bin/sudo"
SYSTEMCTL_BIN = "/usr/bin/systemctl"
PKCHECK_BIN = "/usr/bin/pkcheck"
PYTHON_BIN = "/usr/bin/python3"

__all__ = ["PKCHECK_BIN", "PYTHON_BIN", "SUDO_BIN", "SYSTEMCTL_BIN"]
