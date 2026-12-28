# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Golden schema validation against the shared ``schema/agent-v1.json``.

Acceptance: every identity fixture validates against the SAME
schema file the integration tests reuse — contract drift impossible.

Coverage:

- each ``fixtures/identity/*.json`` (one matrix row) validates
  against ``schema/agent-v1.json``;
- the live ``/api/v1/identity`` and ``/api/v1/status`` payloads validate too;
- resolver round-trip: each fixture payload is exactly reproducible by the
   identity chain from its own fields (golden == live behaviour);
- version-negotiation field ``agent_semver`` present on the identity payload
 ; ``meta.agent`` on status carries the same semver;
- negative control: malformed payloads are rejected (schema is not vacuous).

Fixtures are synthesized (TODO(hw): real-device swap-in, same schema) from
the shapes embedded in test_provider_jtop.py / test_provider_spark.py.

``jsonschema`` is pinned in the pyproject dev extras (>=4.21, landed with
the coverage config); the skip-guard below remains as a belt-and-braces
fallback for bare environments.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from conftest import AppClient, api_get

from jolt_agent import __version__
from jolt_agent.identity import (
    DGX_RELEASE_PATH,
    DMI_PRODUCT_NAME_PATH,
    IdentityResolver,
)
from jolt_agent.providers import ProviderRegistry, StubProvider

try:
    import jsonschema  # type: ignore  # dev-extra; untyped without types-jsonschema
except ModuleNotFoundError:  # pragma: no cover - environment without the extra
    jsonschema = None

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "schema" / "agent-v1.json"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "identity"

needs_jsonschema = pytest.mark.skipif(
    jsonschema is None,
    reason=(
        'jsonschema missing — add "jsonschema>=4.21" to client/pyproject.toml '
        "[project.optional-dependencies].dev"
    ),
)

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


def _load_schema() -> dict[str, Any]:
    """Parse the shared contract schema."""
    schema: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return schema


def _validate(schema: dict[str, Any], instance: object) -> None:
    """Validate ``instance`` against ``schema`` (draft 2020-12) or raise."""
    assert jsonschema is not None  # every caller carries the skip-guard
    jsonschema.Draft202012Validator(schema).validate(instance)


def _fixture_paths() -> list[Path]:
    """All identity fixtures, sorted (parametrization order)."""
    return sorted(FIXTURES_DIR.glob("*.json"))


def _derive_chain_inputs(
    payload: dict[str, Any],
) -> tuple[str, dict[str, Any], dict[str, str], str | None]:
    """Rebuild resolver inputs from a golden payload (round-trip guard).

    Returns ``(provider name, provider identity dict, fake file map, fake
    nvidia-smi output)`` such that the contract chain reproduces the
    fixture exactly. The provider name is the answering provider
    (``sources`` records the real answerer — the DGX Spark row answers
    via ``spark``, jtop is not importable on DGX OS).
    """
    family = (payload.get("capabilities") or {}).get("family")
    provider_name = "spark" if family == "dgx-spark" else "jtop"
    hardware: dict[str, Any] = {
        "Module": payload.get("module") or "",
        "Model": payload.get("model") or "",
        "P-Number": payload.get("p_number") or "",
        "Serial Number": payload.get("serial"),
        "SoC": payload.get("soc"),
        "L4T": payload.get("l4t"),
        "Jetpack": payload.get("jetpack"),
    }
    board: dict[str, Any] = {"hardware": hardware}
    if family == "dgx-spark":
        board["family"] = family
    files: dict[str, str] = {}
    dgx_release = payload.get("dgx_release")
    if isinstance(dgx_release, str):
        files[DGX_RELEASE_PATH] = dgx_release + "\n"
    model = payload.get("model")
    if isinstance(model, str) and model:
        files[DMI_PRODUCT_NAME_PATH] = model
    gpu_name = payload.get("gpu_name")
    return provider_name, board, files, gpu_name if isinstance(gpu_name, str) else None


# --------------------------------------------------------------------------
# Schema self-check + fixture goldens
# --------------------------------------------------------------------------


@needs_jsonschema
def test_schema_is_valid_draft_2020_12() -> None:
    """The shared schema file itself must be a valid draft 2020-12 schema."""
    assert jsonschema is not None
    jsonschema.Draft202012Validator.check_schema(_load_schema())


@pytest.mark.parametrize("fixture_path", _fixture_paths(), ids=lambda path: path.name)
@needs_jsonschema
def test_identity_fixture_validates_against_schema(fixture_path: Path) -> None:
    """Every board fixture validates against schema/agent-v1.json."""
    payload: Any = json.loads(fixture_path.read_text(encoding="utf-8"))
    _validate(_load_schema(), payload)


def test_identity_fixtures_cover_the_matrix_rows() -> None:
    """One fixture matrix row (7), distinct product identities."""
    payloads = [json.loads(path.read_text(encoding="utf-8")) for path in _fixture_paths()]
    assert len(payloads) == 7
    assert len({payload["p_number"] or payload["gpu_name"] for payload in payloads}) == 7
    # the DGX Spark row exercises the empty-Module fallback chain
    spark = next(p for p in payloads if (p.get("capabilities") or {}).get("family") == "dgx-spark")
    assert spark["module"] is None
    assert {"dmi", "dgx_release", "nvidia_smi"} <= set(spark["sources"])


# --------------------------------------------------------------------------
# Round-trip: goldens reproduce through the real identity chain
# --------------------------------------------------------------------------


@pytest.mark.parametrize("fixture_path", _fixture_paths(), ids=lambda path: path.name)
async def test_fixture_roundtrips_through_identity_chain(fixture_path: Path) -> None:
    """The identity chain must reproduce each golden payload field-for-field.

    ``rev``/``capabilities`` are the app layer's additions (endpoint adds
    them on top of the cached resolver identity) and are compared separately
    in the live-endpoint tests below.
    """
    payload: dict[str, Any] = json.loads(fixture_path.read_text(encoding="utf-8"))
    provider_name, board, files, gpu_name = _derive_chain_inputs(payload)

    async def fake_read(path: str) -> str | None:
        return files.get(path)

    async def fake_command(command: Sequence[str]) -> str | None:
        return gpu_name if command and command[0] == "nvidia-smi" else None

    registry = ProviderRegistry([StubProvider(provider_name, board)])
    resolver = IdentityResolver(registry, file_reader=fake_read, command_runner=fake_command)
    resolved = await resolver.resolve()
    # ``cluster`` rides along for the dgx-spark family only and is
    # machine-dependent (real sysfs/proc reads), so it cannot be golden —
    # assert the gating contract, then drop it (shape covered by
    # test_cluster_detect.py).
    family = (payload.get("capabilities") or {}).get("family")
    assert ("cluster" in resolved) == (family == "dgx-spark")
    resolved.pop("cluster", None)
    # ``hostname`` is machine-dependent by contract (the test host's name) —
    # assert presence, then drop it on both sides (shape via test_identity).
    assert isinstance(resolved.get("hostname"), str) and resolved["hostname"]
    resolved.pop("hostname", None)
    expected = {key: value for key, value in payload.items() if key not in ("rev", "capabilities")}
    expected.pop("hostname", None)
    assert resolved == expected


# --------------------------------------------------------------------------
# Live endpoints validate against the same schema
# --------------------------------------------------------------------------


@needs_jsonschema
async def test_live_identity_payload_validates(
    client: AppClient, auth_headers: dict[str, str]
) -> None:
    response = await api_get(client, "/api/v1/identity", headers=auth_headers)
    assert response.status == 200
    _validate(_load_schema(), await response.json())


@needs_jsonschema
async def test_live_status_payload_validates(
    client: AppClient, auth_headers: dict[str, str]
) -> None:
    response = await api_get(client, "/api/v1/status", headers=auth_headers)
    assert response.status == 200
    _validate(_load_schema(), await response.json())


@needs_jsonschema
def test_schema_rejects_malformed_payloads() -> None:
    """Negative control: the schema must not be vacuous."""
    assert jsonschema is not None
    schema = _load_schema()
    validator = jsonschema.Draft202012Validator(schema)
    # status payload without the errors map
    with pytest.raises(jsonschema.ValidationError):
        validator.validate({"meta": {"agent": "0.1.0"}, "sections": {}})
    # errors entry missing the problem+json required keys
    status = {
        "meta": {
            "agent": "0.1.0",
            "device_id": "dev",
            "uptime": 0.0,
            "interval": 1.0,
            "capabilities": {"providers": [], "controls": [], "nvpmodel_models": []},
        },
        "sections": {"cpu": None},
        "errors": {"cpu": {"code": "provider_down"}},
    }
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(status)
    # identity payload without device_id / agent_semver
    with pytest.raises(jsonschema.ValidationError):
        validator.validate({"sources": [], "rev": 1})
    # Subtle constraints exercised — bad semver and rev floor
    bad_semver = {"agent": "not-semver", "sources": [], "rev": 1, "device_id": "d"}
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(bad_semver)
    zero_rev = {"agent": "0.1.0", "sources": [], "rev": 0, "device_id": "d"}
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(zero_rev)


# --------------------------------------------------------------------------
# Version negotiation fields(identity.agent_semver)
# --------------------------------------------------------------------------


async def test_resolver_identity_carries_agent_semver() -> None:
    """The resolved identity must expose ``agent_semver`` (named test).

    This test exposed the real gap: the resolver emitted ``agent`` only,
    while  /  negotiate on ``identity.agent_semver``.
    Fixed with the one-line identity.py addition.
    """
    board: dict[str, Any] = {
        "hardware": {"Module": "M", "Model": "p3767-0005", "P-Number": "p3767-0005"}
    }
    resolver = IdentityResolver(ProviderRegistry([StubProvider("jtop", board)]))
    identity = await resolver.resolve()
    assert identity["agent_semver"] == __version__
    assert SEMVER_RE.match(str(identity["agent_semver"]))


@needs_jsonschema
async def test_live_identity_payload_has_semver_and_status_meta_agent(
    client: AppClient, auth_headers: dict[str, str]
) -> None:
    """identity.agent_semver + status meta.agent are the negotiation fields."""
    identity_response = await api_get(client, "/api/v1/identity", headers=auth_headers)
    identity_payload: dict[str, Any] = await identity_response.json()
    assert identity_payload["agent_semver"] == __version__
    assert identity_payload["agent"] == __version__

    status_response = await api_get(client, "/api/v1/status", headers=auth_headers)
    status_payload: dict[str, Any] = await status_response.json()
    meta = status_payload["meta"]
    assert meta["agent"] == __version__
    assert SEMVER_RE.match(str(meta["agent"]))
    assert meta["capabilities"] == identity_payload["capabilities"]
