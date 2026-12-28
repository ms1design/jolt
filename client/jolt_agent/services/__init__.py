# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Inference-server detection: loopback probe engine + ``/api/v1/services``.

The engine (:mod:`jolt_agent.services.probe`) scans the loopback interface
only, fingerprints candidate ports per the contract matrix, enumerates
models through per-server adapters, caches the last scan, and exposes change
events via an async hook (the SSE/notice pipe owns delivery).
"""
