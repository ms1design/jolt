"""Manifest + translations validation (marketplace checklist)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = REPO_ROOT / "custom_components" / "jolt"


@pytest.fixture(scope="module")
def manifest() -> dict[str, object]:
    with (INTEGRATION_DIR / "manifest.json").open(encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture(scope="module")
def translations() -> dict[str, object]:
    with (INTEGRATION_DIR / "translations" / "en.json").open(
        encoding="utf-8"
    ) as handle:
        return json.load(handle)


@pytest.fixture(scope="module")
def strings() -> dict[str, object]:
    with (INTEGRATION_DIR / "strings.json").open(encoding="utf-8") as handle:
        return json.load(handle)


def test_manifest_marketplace_checklist(manifest: dict[str, object]) -> None:
    """Every binding key is present with the agreed value."""
    assert manifest["domain"] == "jolt"
    # version parity with the agent package — the release gate's invariant,
    # not a hardcoded value that churns on every bump
    agent_version = re.search(
        r'^__version__ = "([^"]+)"',
        (REPO_ROOT / "client" / "jolt_agent" / "__init__.py").read_text(),
        re.M,
    ).group(1)
    assert manifest["version"] == agent_version
    assert manifest["integration_type"] == "device"
    assert manifest["iot_class"] == "local_polling"
    assert manifest["config_flow"] is True
    assert manifest["requirements"] == []
    assert manifest["dependencies"] == ["frontend", "http"]
    assert manifest["categories"] == ["computers_network.monitoring"]
    assert manifest["connectivity"] == ["network"]
    assert manifest["zeroconf"] == ["_jolt._tcp.local."]
    # hassfest's sort_manifest hard-error: domain, name, then alphabetical.
    keys = list(manifest)
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])
    for key in ("documentation", "issue_tracker"):
        assert str(manifest[key]).startswith("https://github.com/")
    codeowners = manifest["codeowners"]
    assert isinstance(codeowners, list) and codeowners
    assert all(str(owner).startswith("@") for owner in codeowners)


def test_translations_mirror_strings(
    strings: dict[str, object], translations: dict[str, object]
) -> None:
    """en.json is a complete mirror of strings.json (repo AGENTS.md rule)."""
    assert translations == strings


def test_translations_cover_flow_strings(
    translations: dict[str, object],
) -> None:
    """Every string the config flow can surface has an en.json entry."""
    config = translations["config"]
    assert isinstance(config, dict)
    step_user = config["step"]["user"]
    for key in ("title", "description", "data", "data_description"):
        assert key in step_user
    for field in ("host", "port", "token"):
        assert field in step_user["data"]
    for error in ("cannot_connect", "invalid_auth"):
        assert error in config["error"]
    assert "already_configured" in config["abort"]
