# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""The house problem+json error envelope shared by every HTTP route."""

from __future__ import annotations

import json

from aiohttp import web

PROBLEM_CONTENT_TYPE = "application/problem+json"


def problem_response(
    status: int, code: str, message: str, *, retryable: bool = False
) -> web.Response:
    """Build a problem+json error response (``{code, message, retryable}``)."""
    body = {"code": code, "message": message, "retryable": retryable}
    return web.Response(
        status=status,
        content_type=PROBLEM_CONTENT_TYPE,
        text=json.dumps(body),
    )


__all__ = ["PROBLEM_CONTENT_TYPE", "problem_response"]
