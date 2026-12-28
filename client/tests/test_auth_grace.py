# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Auth flip: rotation grace is live in the running middleware.

The auth middleware re-resolves tokens per request (``load_tokens`` +
``tokens_match_any``), so a rotation performed out-of-process
(``jolt-agent token --rotate``) takes effect immediately: the new token
works at once, the old one survives inside the grace window.
"""

from __future__ import annotations

import time

import pytest
from aiohttp.test_utils import TestClient, TestServer
from conftest import write_token_file

from jolt_agent.app import create_app
from jolt_agent.auth import GRACE_SECONDS
from jolt_agent.cli import rotate_token
from jolt_agent.config import AgentConfig
from jolt_agent.providers import ProviderRegistry

PING = "/api/v1/ping"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_rotation_grace_old_token_works_within_window(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    """Rotate under a running app: old token still accepted, new one live."""
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry)
    async with TestClient(TestServer(app)) as client:
        old, new = rotate_token(config.state_dir)
        assert old == token

        resp_old = await client.session.get(client.make_url(PING), headers=_bearer(old))
        assert resp_old.status == 200
        resp_new = await client.session.get(client.make_url(PING), headers=_bearer(new))
        assert resp_new.status == 200

        # Backdate the rotation stamp past the grace window: the old token
        # is now rejected, the new one keeps working.
        stamp = time.time() - GRACE_SECONDS - 1
        (config.state_dir / "token.rotating").write_text(f"{stamp:.3f}\n")
        resp_expired = await client.session.get(client.make_url(PING), headers=_bearer(old))
        assert resp_expired.status == 401
        assert not (config.state_dir / "token.prev").exists()  # pruned self-clean
        resp_new2 = await client.session.get(client.make_url(PING), headers=_bearer(new))
        assert resp_new2.status == 200


async def test_injected_tokens_provider_gates(
    config: AgentConfig, token: str, registry: ProviderRegistry
) -> None:
    """The provider seam decides acceptance — wrong/injected tokens 401."""
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry, tokens_provider=lambda: ["injected-token"])
    async with TestClient(TestServer(app)) as client:
        granted = await client.session.get(client.make_url(PING), headers=_bearer("injected-token"))
        assert granted.status == 200
        denied = await client.session.get(client.make_url(PING), headers=_bearer(token))
        assert denied.status == 401
        anonymous = await client.session.get(client.make_url(PING))
        assert anonymous.status == 401


async def test_grace_window_boundary_uses_stamp(
    token: str, registry: ProviderRegistry, config: AgentConfig
) -> None:
    """Within the window the previous token is accepted even after expiry math
    flips: stamp inside ⇒ 200, stamp outside ⇒ 401 (no app restart needed)."""
    write_token_file(config.state_dir, token)
    old, new = rotate_token(config.state_dir)
    app = create_app(config, registry=registry)
    async with TestClient(TestServer(app)) as client:
        # Stamp now inside the window.
        (config.state_dir / "token.rotating").write_text(f"{time.time():.3f}\n")
        resp = await client.session.get(client.make_url(PING), headers=_bearer(old))
        assert resp.status == 200
        # Stamp just outside the window.
        (config.state_dir / "token.rotating").write_text(
            f"{time.time() - GRACE_SECONDS - 0.5:.3f}\n"
        )
        resp_out = await client.session.get(client.make_url(PING), headers=_bearer(old))
        assert resp_out.status == 401
        assert new != old


@pytest.mark.parametrize("corrupt", [b"\xff\xfe\x00not-ascii", b"bad\x01control"])
async def test_corrupt_prev_during_grace_still_authenticates_primary(
    config: AgentConfig, token: str, registry: ProviderRegistry, corrupt: bytes
) -> None:
    """A corrupt token.prev must never 500 requests while grace is open."""
    write_token_file(config.state_dir, token)
    (config.state_dir / "token.prev").write_bytes(corrupt)
    (config.state_dir / "token.rotating").write_text(f"{time.time():.3f}\n", encoding="ascii")
    app = create_app(config, registry=registry)
    async with TestClient(TestServer(app)) as client:
        resp = await client.session.get(client.make_url(PING), headers=_bearer(token))
        assert resp.status == 200
