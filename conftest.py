"""Pytest configuration for the Jetson integration tests.

The repo root must be importable so HA's loader can discover the
``custom_components`` (namespace) package, and the HA custom-component plugin
must be registered from the root conftest.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading of custom_components/jolt in every test."""


@pytest.fixture(autouse=True, scope="session")
def prime_aiohttp_resolver_thread() -> None:
    """Create one throwaway aiohttp session before any test runs.

    aiodns/pycares spawns a permanent ``_run_safe_shutdown_loop`` daemon thread
    on the first ``ClientSession`` creation in this environment. The plugin's
    ``verify_cleanup`` fixture would then flag it as a lingering thread on
    whichever test happens to create the first session. Spinning one up here
    (session scope, before any test snapshot) keeps that check meaningful.
    """
    import aiohttp

    async def _spin_up() -> None:
        async with aiohttp.ClientSession():
            pass

    asyncio.run(_spin_up())
