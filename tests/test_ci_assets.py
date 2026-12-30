"""CI-asset contract tests: release workflow structure, release-manifest
digest parity vs the agent, version-check exit codes, shell syntax, and the
deploy-ha red-path rollback — all offline (no network, no ssh, no devices).

Runs in the HA suite venv (venv-ha); the agent-side ``code_digest`` is
imported from ``client/`` directly (stdlib + aiohttp only on the import path).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CLIENT_DIR = REPO_ROOT / "client"
if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

from jolt_agent.upgrade import code_digest as agent_code_digest  # noqa: E402

from ci.build_manifest import (  # noqa: E402
    build_channel_aggregate,
    build_manifest,
    code_digest,
    pack_release_tarball,
    write_release_manifest,
)
from custom_components.jolt.release_manifest import parse_manifest  # noqa: E402

CHECK_VERSION = REPO_ROOT / "scripts" / "check-version.sh"
CHECK_TRANSLATIONS = REPO_ROOT / "scripts" / "check-translations.py"
STRINGS_JSON = REPO_ROOT / "custom_components" / "jolt" / "strings.json"
EN_JSON = REPO_ROOT / "custom_components" / "jolt" / "translations" / "en.json"
HA_DEPLOY = REPO_ROOT / "ci" / "ha-deploy.sh"
HA_ROLLBACK = REPO_ROOT / "ci" / "ha-rollback.sh"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_fixture_tree(root: Path) -> Path:
    """A small release tree: nested dirs, several files, a stale manifest."""
    (root / "wheelhouse").mkdir(parents=True)
    (root / "wheelhouse" / "a.whl").write_bytes(b"wheel-a")
    (root / "extra" / "deep").mkdir(parents=True)
    (root / "extra" / "deep" / "b.txt").write_text("payload\n")
    (root / "README.md").write_text("release payload\n")
    (root / "manifest.json").write_text(json.dumps({"stale": True}))
    return root


def _run(script: Path, args: list[str], **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script), *args],
        capture_output=True,
        text=True,
        env={**os.environ, **env},
        check=False,
    )


# ---------------------------------------------------------------------------
# 1. THE contract: packer digest is byte-identical to the agent's
# ---------------------------------------------------------------------------


def test_code_digest_matches_agent_byte_identically(tmp_path: Path) -> None:
    tree = _make_fixture_tree(tmp_path / "tree")
    assert code_digest(tree) == agent_code_digest(tree)


def test_code_digest_is_manifest_independent(tmp_path: Path) -> None:
    """manifest.json is excluded from the digest — writing it changes nothing."""
    tree = _make_fixture_tree(tmp_path / "tree")
    before = code_digest(tree)
    (tree / "manifest.json").write_text(json.dumps({"version": "1.2.3"}))
    assert code_digest(tree) == before


def test_code_digest_detects_content_changes(tmp_path: Path) -> None:
    tree = _make_fixture_tree(tmp_path / "tree")
    before = code_digest(tree)
    (tree / "wheelhouse" / "a.whl").write_bytes(b"wheel-b")
    assert code_digest(tree) != before


def test_code_digest_includes_nested_manifest(tmp_path: Path) -> None:
    """Only the root manifest.json is excluded; nested manifests are covered."""
    tree = _make_fixture_tree(tmp_path / "tree")
    nested = tree / "extra" / "manifest.json"
    nested.write_text(json.dumps({"nested": 1}))
    before = code_digest(tree)
    assert before == agent_code_digest(tree)
    nested.write_text(json.dumps({"nested": 2}))
    after = code_digest(tree)
    assert after != before
    assert after == agent_code_digest(tree)


def test_build_manifest_fields_and_agent_gate(tmp_path: Path) -> None:
    """Channel sha256 == tarball hash; embedded sha256 == code digest."""
    tree = _make_fixture_tree(tmp_path / "tree")
    embedded = write_release_manifest(tree, version="1.2.3")
    tarball = tmp_path / "dist" / "jolt-agent-1.2.3.tar.gz"
    tarball_sha256 = pack_release_tarball(tree, tarball)
    assert tarball_sha256 == hashlib.sha256(tarball.read_bytes()).hexdigest()
    assert embedded["sha256"] == agent_code_digest(tree)

    manifest = build_manifest(
        version="1.2.3",
        url="https://example/x.tar.gz",
        tarball_sha256=tarball_sha256,
        channel="stable",
    )
    assert manifest["version"] == "1.2.3"
    assert manifest["url"] == "https://example/x.tar.gz"
    assert manifest["channel"] == "stable"
    # The default floor is DERIVED from the release version
    # (major.minor.0) — the old 2026.11.0 constant poisoned every downgrade.
    assert manifest["min_integration"] == "1.2.0"
    assert manifest["sha256"] == tarball_sha256
    # The embedded manifest satisfies the agent's unpack-time verification.
    recorded = json.loads((tree / "manifest.json").read_text())
    assert recorded["version"] == "1.2.3"
    assert recorded["sha256"] == agent_code_digest(tree)


def test_pack_release_tarball_includes_exact_tree(tmp_path: Path) -> None:
    tree = _make_fixture_tree(tmp_path / "tree")
    (tree / "unit").mkdir()
    (tree / "unit" / "jolt-agent.service.in").write_text("[Unit]\n")
    (tree / "data" / "polkit").mkdir(parents=True)
    (tree / "data" / "polkit" / "50-jolt-agent.rules").write_text("rule\n")
    write_release_manifest(tree, version="1.2.3")
    tarball = tmp_path / "agent.tar.gz"
    pack_release_tarball(tree, tarball)
    with tarfile.open(tarball, "r:gz") as archive:
        names = {member.name for member in archive.getmembers() if member.isfile()}
    assert names == {
        "manifest.json",
        "wheelhouse/a.whl",
        "extra/deep/b.txt",
        "README.md",
        "unit/jolt-agent.service.in",
        "data/polkit/50-jolt-agent.rules",
    }


def test_build_manifest_min_integration_default_and_override(tmp_path: Path) -> None:
    """The derived default never refuses (floor == the target's own
    minor boundary); an explicit --min-integration wins verbatim."""
    derived = build_manifest(
        version="0.2.0", url="https://example/x.tar.gz", tarball_sha256="a" * 64
    )
    assert derived["min_integration"] == "0.2.0"
    explicit = build_manifest(
        version="0.2.0",
        url="https://example/x.tar.gz",
        tarball_sha256="a" * 64,
        min_integration="1.0.0",
    )
    assert explicit["min_integration"] == "1.0.0"


def test_build_manifest_notes_fields_are_optional(tmp_path: Path) -> None:
    """I-2: notes/notes_url ride only when provided — the HA parser maps
    them to release_summary/release_url optionally."""
    plain = build_manifest(
        version="1.2.3", url="https://example/x.tar.gz", tarball_sha256="a" * 64
    )
    assert "notes" not in plain
    assert "notes_url" not in plain
    noted = build_manifest(
        version="1.2.3",
        url="https://example/x.tar.gz",
        tarball_sha256="a" * 64,
        notes="Bugfix release",
        notes_url="https://example/releases/tag/v1.2.3",
    )
    assert noted["notes"] == "Bugfix release"
    assert noted["notes_url"] == "https://example/releases/tag/v1.2.3"


def test_build_manifest_rejects_non_semver_version(tmp_path: Path) -> None:
    """I-3: deriving the floor requires MAJOR.MINOR.PATCH — a garbage
    version is a build error, not a silently poisoned manifest."""
    with pytest.raises(ValueError, match="MAJOR.MINOR.PATCH"):
        build_manifest(
            version="v1.2", url="https://example/x.tar.gz", tarball_sha256="a" * 64
        )


def test_channel_aggregate_dual_key_channel_index(tmp_path: Path) -> None:
    """I-1: the packer emits the channel-keyed agent-manifest.json the
    default URL expects — ``{"stable": {...}, "beta": {...}}`` entries,
    per-channel merges keep the other channel, and the REAL HA parser
    accepts the doc per channel."""
    aggregate = tmp_path / "dist" / "agent-manifest.json"

    stable = build_manifest(
        version="1.2.3",
        url="https://example/x-1.2.3.tar.gz",
        tarball_sha256="a" * 64,
    )
    build_channel_aggregate(aggregate, stable)
    doc = json.loads(aggregate.read_text())
    assert set(doc) == {"stable"}
    assert doc["stable"]["version"] == "1.2.3"

    beta = build_manifest(
        version="1.3.0-beta.1",
        url="https://example/x-1.3.0.tar.gz",
        tarball_sha256="b" * 64,
        channel="beta",
    )
    build_channel_aggregate(aggregate, beta)
    doc = json.loads(aggregate.read_text())
    assert set(doc) == {"stable", "beta"}

    # A newer stable release replaces ONLY its own channel key.
    newer = build_manifest(
        version="1.2.4",
        url="https://example/x-1.2.4.tar.gz",
        tarball_sha256="c" * 64,
    )
    build_channel_aggregate(aggregate, newer)
    doc = json.loads(aggregate.read_text())
    assert doc["stable"]["version"] == "1.2.4"
    assert doc["beta"]["version"] == "1.3.0-beta.1"

    # The dual-key doc parses through the production parser, per channel:
    # stable never sees the beta key; beta gets beta first (newest) with
    # the stable entry as fallback.
    stable_entries = parse_manifest(doc, channel="stable")
    assert [entry.version for entry in stable_entries] == ["1.2.4"]
    beta_entries = parse_manifest(doc, channel="beta")
    assert [entry.version for entry in beta_entries] == ["1.3.0-beta.1", "1.2.4"]


def test_channel_aggregate_unreadable_doc_starts_fresh(tmp_path: Path) -> None:
    """A corrupt/foreign aggregate file is replaced, never crashes the job."""
    aggregate = tmp_path / "agent-manifest.json"
    aggregate.write_text("{not json at all", encoding="utf-8")
    entry = {"version": "1.0.0", "channel": "stable", "sha256": "0" * 64}
    doc = build_channel_aggregate(aggregate, entry)
    assert doc == {"stable": entry}
    assert json.loads(aggregate.read_text()) == doc


def test_build_manifest_cli_writes_and_prints(tmp_path: Path) -> None:
    tree = _make_fixture_tree(tmp_path / "tree")
    out = tmp_path / "dist" / "release-manifest.json"
    tarball = tmp_path / "dist" / "jolt-agent-1.2.3.tar.gz"
    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ci" / "build_manifest.py"),
            "--release-dir",
            str(tree),
            "--version",
            "1.2.3",
            "--url",
            "https://example/x.tar.gz",
            "--pack",
            str(tarball),
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    printed = json.loads(result.stdout)
    on_disk = json.loads(out.read_text())
    in_tree = json.loads((tree / "manifest.json").read_text())
    assert printed == on_disk
    assert printed["sha256"] == hashlib.sha256(tarball.read_bytes()).hexdigest()
    assert in_tree == {"version": "1.2.3", "sha256": agent_code_digest(tree)}
    # Bad input: missing release dir → exit 2.
    missing = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ci" / "build_manifest.py"),
            "--release-dir",
            str(tmp_path / "nope"),
            "--version",
            "1.2.3",
            "--url",
            "https://example/x",
            "--pack",
            str(tmp_path / "x.tar.gz"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode == 2


def test_build_manifest_cli_notes_and_aggregate(tmp_path: Path) -> None:
    """I-1/I-2 CLI: ``--notes-file``/``--notes-url`` ride the manifest and
    ``--aggregate`` merges the release into the channel-keyed doc — the
    stable entry IS the per-release manifest; a beta merge keeps it."""
    tree = _make_fixture_tree(tmp_path / "tree")
    notes_file = tmp_path / "NOTES.md"
    notes_file.write_text(
        "  Bugfix release notes\n\n- fixed things\n", encoding="utf-8"
    )
    aggregate = tmp_path / "dist" / "agent-manifest.json"
    common = [
        sys.executable,
        str(REPO_ROOT / "ci" / "build_manifest.py"),
        "--release-dir",
        str(tree),
        "--url",
        "https://example/releases/jolt-agent-1.2.3.tar.gz",
        "--notes-file",
        str(notes_file),
        "--notes-url",
        "https://example/releases/tag/v1.2.3",
        "--aggregate",
        str(aggregate),
        "--pack",
        str(tmp_path / "dist" / "agent.tar.gz"),
    ]
    result = subprocess.run(
        [*common, "--version", "1.2.3"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    printed = json.loads(result.stdout)
    assert printed["notes"] == "Bugfix release notes\n\n- fixed things"
    assert printed["notes_url"] == "https://example/releases/tag/v1.2.3"
    assert printed["min_integration"] == "1.2.0"  # derived (I-3)
    doc = json.loads(aggregate.read_text())
    assert doc == {"stable": printed}

    # A beta release joins the doc; the stable key survives the merge.
    result = subprocess.run(
        [*common, "--version", "1.3.0-beta.1", "--channel", "beta"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    doc = json.loads(aggregate.read_text())
    assert set(doc) == {"stable", "beta"}
    assert doc["stable"]["version"] == "1.2.3"
    assert doc["beta"]["version"] == "1.3.0-beta.1"

    # Bad input stays exit-2: notes conflict, unreadable file, non-semver.
    conflict = subprocess.run(
        [*common, "--version", "1.2.3", "--notes", "inline"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert conflict.returncode == 2
    unreadable = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ci" / "build_manifest.py"),
            "--release-dir",
            str(tree),
            "--version",
            "1.2.3",
            "--url",
            "https://example/x",
            "--pack",
            str(tmp_path / "dist" / "unreadable.tar.gz"),
            "--notes-file",
            str(tmp_path / "nope.md"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert unreadable.returncode == 2
    garbage = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "ci" / "build_manifest.py"),
            "--release-dir",
            str(tree),
            "--version",
            "v1.2",
            "--url",
            "https://example/x",
            "--pack",
            str(tmp_path / "dist" / "garbage.tar.gz"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert garbage.returncode == 2


# ---------------------------------------------------------------------------
# 2. check-version.sh exit codes
# ---------------------------------------------------------------------------


def _version_files(tmp_path: Path, client: str, manifest: str) -> dict[str, str]:
    client_init = tmp_path / "__init__.py"
    client_init.write_text(f'__version__ = "{client}"\n')
    manifest_json = tmp_path / "manifest.json"
    manifest_json.write_text(
        json.dumps({"domain": "jolt", "version": manifest}, indent=2) + "\n"
    )
    frontend_package = tmp_path / "package.json"
    frontend_package.write_text(
        json.dumps({"name": "jolt-ha-card", "version": manifest}, indent=2) + "\n"
    )
    return {
        "CLIENT_INIT": str(client_init),
        "MANIFEST_JSON": str(manifest_json),
        "FRONTEND_PACKAGE": str(frontend_package),
    }


def _no_git_env(tmp_path: Path) -> dict[str, str]:
    """A stub `git` that always fails → the script falls back to cross-check."""
    stub = tmp_path / "stub-bin"
    stub.mkdir(exist_ok=True)
    git = stub / "git"
    git.write_text("#!/bin/sh\nexit 1\n")
    git.chmod(git.stat().st_mode | stat.S_IXUSR)
    return {"PATH": f"{stub}:{os.environ['PATH']}"}


def test_check_version_matching_tag(tmp_path: Path) -> None:
    result = _run(
        CHECK_VERSION, ["v1.2.3"], **_version_files(tmp_path, "1.2.3", "1.2.3")
    )
    assert result.returncode == 0, result.stderr


def test_check_version_tag_mismatch(tmp_path: Path) -> None:
    result = _run(
        CHECK_VERSION, ["v1.2.4"], **_version_files(tmp_path, "1.2.3", "1.2.3")
    )
    assert result.returncode == 1


def test_check_version_tag_mismatch_agent_only(tmp_path: Path) -> None:
    result = _run(
        CHECK_VERSION, ["v1.2.3"], **_version_files(tmp_path, "9.9.9", "1.2.3")
    )
    assert result.returncode == 1


def test_check_version_no_tag_cross_check_ok(tmp_path: Path) -> None:
    env = {**_version_files(tmp_path, "1.2.3", "1.2.3"), **_no_git_env(tmp_path)}
    result = _run(CHECK_VERSION, [], **env)
    assert result.returncode == 0, result.stderr


def test_check_version_no_tag_drift(tmp_path: Path) -> None:
    env = {**_version_files(tmp_path, "1.2.3", "1.2.4"), **_no_git_env(tmp_path)}
    result = _run(CHECK_VERSION, [], **env)
    assert result.returncode == 1


def test_check_version_unreadable_input(tmp_path: Path) -> None:
    result = _run(
        CHECK_VERSION,
        ["v1.2.3"],
        CLIENT_INIT=str(tmp_path / "missing.py"),
        MANIFEST_JSON=str(tmp_path / "also-missing.json"),
    )
    assert result.returncode == 2


def test_check_version_real_repo_consistent() -> None:
    """The repo's own agent/manifest versions agree (sanity, offline)."""
    result = _run(CHECK_VERSION, [])
    assert result.returncode == 0, result.stderr


def _run_check_translations(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECK_TRANSLATIONS), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_check_translations_real_repo_identical() -> None:
    """translations/en.json mirrors strings.json byte-for-byte (CI gate)."""
    result = _run_check_translations()
    assert result.returncode == 0, result.stderr


def test_check_translations_detect_drift(tmp_path: Path) -> None:
    """A mutated mirror trips exit 1 with the actionable DRIFT banner."""
    strings_copy = tmp_path / "strings.json"
    en_copy = tmp_path / "en.json"
    source = STRINGS_JSON.read_text(encoding="utf-8")
    strings_copy.write_text(source, encoding="utf-8")
    en_copy.write_text(source + "\n", encoding="utf-8")  # trailing-newline drift
    result = _run_check_translations(str(strings_copy), str(en_copy))
    assert result.returncode == 1
    assert "DRIFT" in result.stderr
    assert str(strings_copy) in result.stderr  # unified diff header present


# ---------------------------------------------------------------------------
# 3b. GitHub release workflows
# ---------------------------------------------------------------------------


GH_WORKFLOWS = REPO_ROOT / ".github" / "workflows"


def test_github_publish_pypi_workflow() -> None:
    """The PyPI lane, pinned: tag-gated build,
    then an OIDC trusted-publishing upload — no stored token (the
    ``PYPI_API_TOKEN`` era is gone), the ``pypi`` environment is what the
    PyPI pending-publisher entry matches, and the idempotent simple-index
    filter survives the rework."""
    raw = (GH_WORKFLOWS / "publish-pypi.yml").read_text()
    wf = yaml.safe_load(raw)
    triggers = wf.get("on") or wf.get(True)  # pyyaml: bare ``on:`` -> bool key
    assert triggers["push"]["tags"] == ["v*"]
    assert "workflow_dispatch" in triggers
    build, publish = wf["jobs"]["build"], wf["jobs"]["publish"]
    commands = "\n".join(step.get("run", "") for step in build["steps"])
    for fragment in (
        "scripts/check-version.sh",  # the shared release gate
        "python -m build --sdist --wheel",
        "python -m twine check",
    ):
        assert fragment in commands, fragment
    # trust, not tokens: the publish job carries the OIDC grant and names
    # the environment the PyPI pending publisher matches on
    assert publish["environment"]["name"] == "pypi"
    assert publish["permissions"]["id-token"] == "write"
    assert "pypa/gh-action-pypi-publish@release/v1" in raw
    assert "packages-dir: stage/" in raw
    assert "secrets." not in raw  # the token path is gone entirely
    # idempotency against the public simple index survives the rework
    for fragment in ("pypi.org/simple/jolt-agent/", "count=$staged"):
        assert fragment in raw, fragment


def test_github_release_ships_agent_channel() -> None:
    """The GitHub release is the WHOLE distribution: the HACS zip, the agent
    wheel + sdist (pinned copies), the wheelhouse release tarball with its
    checksummed manifest (the integrity gate ``jolt_agent.upgrade`` verifies), the
    channel aggregate, the dashboard card, the installer — checksummed, and
    idempotent under a re-pushed tag."""
    raw = (GH_WORKFLOWS / "release.yml").read_text()
    wf = yaml.safe_load(raw)
    assert wf["permissions"]["contents"] == "write"
    assert set(wf["jobs"]) == {"wheelhouse", "release"}
    wheelhouse = wf["jobs"]["wheelhouse"]
    matrix = wheelhouse["strategy"]["matrix"]["include"]
    assert matrix == [
        {"python-version": "3.10", "abi": "cp310"},
        {"python-version": "3.12", "abi": "cp312"},
    ]
    wheel_steps = wheelhouse["steps"]
    setup = [
        step for step in wheel_steps if step.get("uses") == "actions/setup-python@v7"
    ]
    assert (
        setup and setup[0]["with"]["python-version"] == "${{ matrix.python-version }}"
    )
    wheel_run = "\n".join(step.get("run", "") for step in wheel_steps)
    # The wheelhouse MUST resolve under the real target interpreter. Running
    # pip on the 3.14 runner with --python-version evaluated environment
    # markers against 3.14 and dropped typing_extensions / async-timeout.
    for fragment in (
        'python -m pip download --dest "$dir" --only-binary=:all:',
        "--platform manylinux2014_aarch64 --implementation cp",
        "--abi \"${{ matrix.abi }}\" 'aiohttp>=3.12,<4' 'jetson-stats==7.3.0'",
        "python -m pip install --dry-run --ignore-installed --no-index",
        '--platform manylinux2014_aarch64 --target "$target"',
        "'aiohttp>=3.12,<4' 'jetson-stats==7.3.0'",
    ):
        assert fragment in wheel_run, fragment
    assert any(step.get("uses") == "actions/upload-artifact@v7" for step in wheel_steps)
    release = wf["jobs"]["release"]
    assert release["needs"] == "wheelhouse"
    assert any(
        step.get("uses") == "actions/download-artifact@v8"
        and step.get("with", {}).get("pattern") == "wheelhouse-py*"
        and step.get("with", {}).get("merge-multiple") is True
        for step in release["steps"]
    )
    run = "\n".join(
        step.get("run", "") for job in wf["jobs"].values() for step in job["steps"]
    )
    for fragment in (
        "bash scripts/check-version.sh",  # the version gate
        "python -m build --sdist --wheel",  # pinned wheel + sdist
        # sdist name-drift guard: the release tarball is the HYPHEN form
        'test -f "dist/jolt_agent-${VER}.tar.gz"',
        # offline seed: device-targeted aarch64 wheels, not host-native
        'cp "dist/jolt_agent-${VER}-py3-none-any.whl" dist/wheelhouse/',
        # installer assets in the ball — released install.sh is a lone file
        "cp -a client/unit client/data release-tree/",
        "python ci/build_manifest.py",  # embedded code digest + channel hash
        "--notes",  # release_summary text rides the channel manifest
        "--aggregate dist/agent-manifest.json",  # channel doc
        '--pack "dist/jolt-agent-${VER}.tar.gz"',  # exact tree -> tarball hash
        "git diff --exit-code -- custom_components/jolt/www/jolt-ha-card.js",
        # the aggregate is seeded from the latest release so the OTHER
        # channel's entry survives (a beta window must not blind stable)
        "gh release download latest --pattern 'agent-manifest.json' --dir dist",
        "jolt-agent-${VER}.tar.gz",  # the agent release tarball
        "jolt-ha-card.js",  # dashboard card
        "cp client/install.sh dist/",  # installer pinned to its release
        # bare names (no ./ prefix) — the installer greps "<hash>  <name>$"
        "-printf '%P\\0'",
        "sha256sum > SHA256SUMS",
        # plain files only — gh asset upload takes files, not dirs
        "find dist -maxdepth 1 -type f",
        'gh release upload "$GITHUB_REF_NAME" --clobber',  # re-tag safe
    ):
        assert fragment in run, fragment
    # asset URLs resolve against THIS repository, env-derived, not hardcoded
    assert "PROJECT_URL" in wf.get("env", {})
    assert "releases/download/${TAG}" in run
    assert "secrets." not in raw


def test_changed_areas_classifier() -> None:
    """Path-scoped CI jobs: changed paths map to the right areas."""
    script = REPO_ROOT / "scripts" / "changed-areas.sh"

    def classify(paths: str) -> dict[str, str]:
        result = subprocess.run(
            ["bash", str(script)],
            input=paths,
            capture_output=True,
            text=True,
            check=True,
        )
        return dict(line.split("=", 1) for line in result.stdout.splitlines())

    cases = {
        "client/jolt_agent/app.py": {
            "integration": "false",
            "agent": "true",
            "frontend": "false",
            "marketplace": "false",
            "lint": "true",
        },
        "frontend/src/index.ts": {
            "integration": "false",
            "agent": "false",
            "frontend": "true",
            "marketplace": "false",
            "lint": "false",
        },
        "custom_components/jolt/manifest.json": {
            "integration": "true",
            "agent": "false",
            "frontend": "false",
            "marketplace": "true",
            "lint": "true",
        },
        "custom_components/jolt/www/jolt-ha-card.js": {
            "integration": "true",
            "agent": "false",
            "frontend": "true",
            "marketplace": "true",
            "lint": "true",
        },
        "frontend/package.json": {
            "integration": "true",
            "agent": "false",
            "frontend": "true",
            "marketplace": "false",
            "lint": "false",
        },
        "README.md": {
            "integration": "true",
            "agent": "false",
            "frontend": "false",
            "marketplace": "true",
            "lint": "false",
        },
        "docs/architecture.md": {
            "integration": "false",
            "agent": "false",
            "frontend": "false",
            "marketplace": "false",
            "lint": "false",
        },
    }
    for path, expected in cases.items():
        assert classify(path) == expected, path

    ci_wf = yaml.safe_load((GH_WORKFLOWS / "ci.yml").read_text())
    validate_wf = yaml.safe_load((GH_WORKFLOWS / "validate.yml").read_text())
    for name, wf, jobs in (
        ("ci.yml", ci_wf, ("ruff", "python", "python-agent", "frontend")),
        ("validate.yml", validate_wf, ("hassfest", "hacs")),
    ):
        assert "changes" in wf["jobs"]
        raw = (GH_WORKFLOWS / name).read_text()
        assert "types: [opened, synchronize, reopened, ready_for_review]" in raw
        for job, cfg in wf["jobs"].items():
            # Draft PRs skip every job; ready_for_review re-triggers.
            assert cfg["if"] == "github.event.pull_request.draft != true", job
        for job in jobs:
            cfg = wf["jobs"][job]
            assert cfg["needs"] == "changes"
            # Path skipping is step-level, so required matrix checks still
            # report success; the only job-level `if` is the draft guard.
            assert any(
                str(step.get("if", "")).startswith("needs.changes.outputs.")
                for step in cfg["steps"]
            )


def test_sha256sums_format_matches_installer_grep(tmp_path) -> None:
    """The CR round-trip: the workflow's SHA256SUMS generation and the
    installer's verification grep must agree on the line format — bare
    relative names (no ``./`` prefix), ``<hash>␣␣<name>``. This is the
    real-run path a fresh install dies on when the two drift."""
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in ("jolt-agent-0.1.2.tar.gz", "jolt-ha-card.js"):
        (dist / name).write_bytes(b"payload")
    gen = (
        "cd {d} && find . -type f ! -name SHA256SUMS -printf '%P\\0' "
        "| sort -z | xargs -0 sha256sum > SHA256SUMS"
    ).format(d=dist)
    generation = subprocess.run(
        ["bash", "-ec", gen], capture_output=True, text=True, check=False
    )
    if "unknown primary or operator" in generation.stderr:
        pytest.skip("GNU find -printf not available (macOS BSD find)")
    assert generation.returncode == 0, generation.stderr
    lines = (dist / "SHA256SUMS").read_text().splitlines()
    assert lines and all(not line.split()[1].startswith("./") for line in lines)
    for name in ("jolt-agent-0.1.2.tar.gz", "jolt-ha-card.js"):
        check = f"cd {dist} && grep ' {name}$' SHA256SUMS | sha256sum -c -"
        result = subprocess.run(["bash", "-ec", check], check=False)
        assert result.returncode == 0, name


def test_markdown_images_are_single_theme_safe_variants() -> None:
    """Legacy HACS' bundled markdown renderer does not allow <picture>/<source>
    and escapes both tags as text; GitHub's #gh-*-mode-only fragments are also
    ignored by the Marketplace. Use single dark UI captures everywhere and a
    single static, theme-safe SVG logo (light glyphs with a dark rim) so every
    renderer shows exactly one image and iOS WebKit never relies on
    ``prefers-color-scheme`` inside an ``<img>`` SVG."""
    docs = [REPO_ROOT / "README.md", *sorted((REPO_ROOT / "docs").glob("*.md"))]
    image_src = re.compile(r'<img[^>]+src="([^"]+)"')
    for path in docs:
        text = path.read_text(encoding="utf-8")
        assert "gh-light-mode-only" not in text, path
        assert "gh-dark-mode-only" not in text, path
        assert "<picture>" not in text, path
        assert 'srcset="' not in text, path
        for src in image_src.findall(text):
            if src.startswith(("http://", "https://")):
                continue
            assert (path.parent / src).resolve().is_file(), (path, src)
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "jolt_logo_adaptive.svg" in readme
    assert "left-center-circles-bars-dark.png" in readme
    assert "left-center-circles-bars-light.png" not in readme
    adaptive = (
        REPO_ROOT / "frontend" / "src" / "assets" / "logo" / "jolt_logo_adaptive.svg"
    ).read_text(encoding="utf-8")
    assert "prefers-color-scheme" not in adaptive
    assert 'id="outline"' in adaptive and 'id="foreground"' in adaptive
    assert "#111111" in adaptive and "#ffffff" in adaptive and "#ffeb0a" in adaptive


def test_github_validate_marketplace_ready() -> None:
    """The catalog PR gate, pinned: the hacs job runs with NO ignored checks
    (the ``hacs/default`` template rejects 'any disabled checks' — the
    in-tree ``brand/`` images must satisfy it) and ``hacs.json`` declares the
    HA floor the Marketplace enforces per release."""
    wf = yaml.safe_load((GH_WORKFLOWS / "validate.yml").read_text())
    hacs = next(
        step
        for job in wf["jobs"].values()
        for step in job["steps"]
        if step.get("name") == "HACS validation"
    )
    with_ = hacs.get("with") or {}
    assert "ignore" not in with_, "catalog PR requires a no-ignore green run"
    assert with_.get("category") == "integration"
    hacs_json = json.loads((REPO_ROOT / "hacs.json").read_text())
    assert hacs_json["name"] == "Jolt"
    assert hacs_json["homeassistant"] == "2026.12.0"
    # Integration-shaped only: no plugin manifest key, no ignored key.
    assert set(hacs_json) == {"name", "homeassistant"}
    # Locally built card bundle is embedded in the integration folder
    # (BYO-frontend) and served by the integration, not a separate plugin.
    card = REPO_ROOT / "custom_components" / "jolt" / "www" / "jolt-ha-card.js"
    assert card.stat().st_size > 1000
    readme = (REPO_ROOT / "README.md").read_text()
    assert readme.count("<!-- ha-marketplace:exclude-start -->") == readme.count(
        "<!-- ha-marketplace:exclude-end -->"
    )
    assert "<!-- ha-marketplace:exclude-start -->" in readme
    assert "category=plugin" not in readme
    assert "hacs/action@main" in (GH_WORKFLOWS / "validate.yml").read_text()
    ci_raw = (GH_WORKFLOWS / "ci.yml").read_text()
    assert (
        "git diff --exit-code -- custom_components/jolt/www/jolt-ha-card.js" in ci_raw
    )


def test_brand_images_have_no_redundant_fallbacks() -> None:
    """Hassfest warns when a brand image duplicates a fallback it would use
    anyway, and the hacs/default catalog check fails on brand warnings."""
    brand = REPO_ROOT / "custom_components" / "jolt" / "brand"
    allowed = {
        "icon.png",
        "logo.png",
        "icon@2x.png",
        "logo@2x.png",
        "dark_icon.png",
        "dark_logo.png",
        "dark_icon@2x.png",
        "dark_logo@2x.png",
    }
    fallbacks = {
        "logo.png": ["icon.png"],
        "icon@2x.png": ["icon.png"],
        "logo@2x.png": ["logo.png", "icon.png"],
        "dark_icon.png": ["icon.png"],
        "dark_logo.png": ["dark_icon.png", "logo.png", "icon.png"],
        "dark_icon@2x.png": ["icon@2x.png", "icon.png"],
        "dark_logo@2x.png": ["dark_icon@2x.png", "logo@2x.png", "logo.png", "icon.png"],
    }

    def served(images: dict[str, Path], image: str) -> Path | None:
        return next(
            (
                images[name]
                for name in (image, *fallbacks.get(image, ()))
                if name in images
            ),
            None,
        )

    images = {path.name: path for path in brand.iterdir() if path.is_file()}
    assert set(images) <= allowed
    for image in sorted(images.keys() & allowed):
        fallback = next(
            (name for name in fallbacks.get(image, ()) if name in images), None
        )
        if (
            fallback is None
            or images[fallback].read_bytes() != images[image].read_bytes()
        ):
            continue
        if image.replace(".png", "@2x.png") in images:
            continue
        remaining = {name: path for name, path in images.items() if name != image}
        assert all(
            (before := served(images, other)) is None
            or (after := served(remaining, other)) is None
            or before.read_bytes() == after.read_bytes()
            for other in sorted(allowed)
        ), f"redundant brand image duplicate: {image}"


def test_repo_publication_readiness() -> None:
    """The community layer a Marketplace review (and any user) sees: one
    identity everywhere — ``ms1design/jolt`` in manifest/const/README badges,
    the author identity on the package — plus the community files
    (security policy, conduct, issue forms, PR template) that make the repo
    look maintained rather than dumped."""
    manifest = json.loads(
        (REPO_ROOT / "custom_components" / "jolt" / "manifest.json").read_text()
    )
    assert manifest["codeowners"] == ["@ms1design"]
    for key in ("documentation", "issue_tracker"):
        assert "github.com/ms1design/jolt" in manifest[key], key
    const = (REPO_ROOT / "custom_components" / "jolt" / "const.py").read_text()
    # the default manifest source is the permanent latest-release pointer
    assert (
        "github.com/ms1design/jolt/releases/latest/download/agent-manifest.json"
        in const
    )
    pyproject = (REPO_ROOT / "client" / "pyproject.toml").read_text()
    assert '"Mieszko Syty"' in pyproject
    assert "mieszko@ms1design.pl" in pyproject
    # aarch64 Linux devices get the jtop client as a runtime dependency (the
    # release wheelhouse seeds the same wheel for offline self-upgrade)
    assert "jetson-stats>=7.2,<8; sys_platform == 'linux'" in pyproject
    # the agent ships under AGPL-3.0-or-later: the license TEXT must ride
    # the distribution (GPL §4) and the PyPI page must stand alone
    client_dir = REPO_ROOT / "client"
    assert (client_dir / "LICENSE").stat().st_size > 10_000  # full AGPL text
    for key in ("license-files", "readme", "[project.urls]", "keywords"):
        assert key in pyproject, key
    assert "AGPLv3+" in pyproject  # the classifier
    assert "github.com/ms1design/jolt" in pyproject

    for rel in (
        "SECURITY.md",
        ".github/CODE_OF_CONDUCT.md",
        ".github/PULL_REQUEST_TEMPLATE.md",
    ):
        assert (REPO_ROOT / rel).stat().st_size > 100, rel
    forms = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    for name in ("bug.yaml", "feature_request.yaml", "config.yml"):
        assert yaml.safe_load((forms / name).read_text()), name

    readme = (REPO_ROOT / "README.md").read_text()
    for fragment in (
        # live badges wired to the real slug
        "img.shields.io/github/v/release/ms1design/jolt",
        "actions/workflows/ci.yml/badge.svg",
        "actions/workflows/validate.yml/badge.svg",
        "img.shields.io/pypi/v/jolt-agent",
        # honest dual-license, not the MIT-only shorthand
        "license-MIT%20%C2%B7%20AGPL--3.0-blue",
    ):
        assert fragment in readme, fragment
    assert "mieszko@ms1design.pl" in (REPO_ROOT / "SECURITY.md").read_text()

    # bundled lit (BSD-3-Clause) needs its full notice in every shipped copy
    notice = (REPO_ROOT / "NOTICE").read_text()
    assert "lit" in notice and "BSD-3-Clause" in notice
    bundle = (
        REPO_ROOT / "custom_components" / "jolt" / "www" / "jolt-ha-card.js"
    ).read_text(errors="ignore")
    assert "Copyright (c) 2017 Google LLC. All rights reserved." in bundle
    assert "Redistribution and use in source and binary forms" in bundle
    assert (
        "THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS" in bundle
    )

    # citation metadata rides the release lane: version parity is enforced
    # here, the identity is ms1design's, the license reflects the split
    citation = yaml.safe_load((REPO_ROOT / "CITATION.cff").read_text())
    assert citation["title"].startswith("Jolt")
    assert citation["version"] == manifest["version"]
    # the card package rides the same release parity (no runtime consumer,
    # exactly why it would rot unattended)
    frontend_pkg = json.loads((REPO_ROOT / "frontend" / "package.json").read_text())
    assert frontend_pkg["version"] == manifest["version"]
    assert any(
        author.get("email") == "mieszko@ms1design.pl" for author in citation["authors"]
    )
    assert citation["repository-code"] == "https://github.com/ms1design/jolt"
    assert citation["license"] == "MIT AND AGPL-3.0-or-later"

    # ownership + dependency automation
    assert "@ms1design" in (REPO_ROOT / ".github" / "CODEOWNERS").read_text()
    dependabot = yaml.safe_load((REPO_ROOT / ".github" / "dependabot.yml").read_text())
    ecosystems = {
        update["package-ecosystem"]: update["directory"]
        for update in dependabot["updates"]
    }
    assert ecosystems["github-actions"] == "/"
    assert ecosystems["pip"] == "/client"  # the agent package only —
    # the HA test pin (requirements-dev.txt) moves deliberately, not by bot
    assert ecosystems["npm"] in ("/frontend", "/e2e")


# ---------------------------------------------------------------------------
# 3c. shell syntax
# ---------------------------------------------------------------------------


def test_shell_scripts_pass_bash_n() -> None:
    scripts = sorted((REPO_ROOT / "ci").glob("*.sh")) + sorted(
        (REPO_ROOT / "scripts").glob("*.sh")
    )
    assert scripts, "no shell scripts found"
    for script in scripts:
        result = subprocess.run(
            ["bash", "-n", str(script)], capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, f"{script}: {result.stderr}"


# ---------------------------------------------------------------------------
# 5. deploy-ha dry-run: green path + red-path auto-rollback (synthetic only)
# ---------------------------------------------------------------------------


def _rig(tmp_path: Path) -> dict[str, Path]:
    config = tmp_path / "ha-config"
    cc = config / "custom_components" / "jolt"
    cc.mkdir(parents=True)
    (cc / "__init__.py").write_text("# old release\n")
    (tmp_path / "jolt.tar.gz").write_bytes(b"")  # dry-run needs no real tar
    payload = tmp_path / "jolt"
    payload.mkdir()
    (payload / "__init__.py").write_text("# new release\n")
    return {"config": config, "cc": cc, "tarball": tmp_path / "jolt.tar.gz"}


def test_ha_deploy_dry_run_green(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    result = _run(
        HA_DEPLOY,
        [
            "--dry-run",
            "--door",
            "container",
            "--config-dir",
            str(rig["config"]),
            "--tarball",
            str(rig["tarball"]),
        ],
    )
    assert result.returncode == 0, result.stderr
    assert (rig["cc"] / "__init__.py").read_text() == "# new release\n"
    assert (rig["config"] / ".jolt-last-known-good").is_file()


@pytest.mark.parametrize("stage", ["check", "restart", "poll", "smoke"])
def test_ha_deploy_dry_run_red_path_restores_backup(tmp_path: Path, stage: str) -> None:
    rig = _rig(tmp_path)
    result = _run(
        HA_DEPLOY,
        [
            "--dry-run",
            "--door",
            "haos222",
            "--config-dir",
            str(rig["config"]),
            "--tarball",
            str(rig["tarball"]),
            # poll/smoke stages only engage when a REST endpoint is set.
            "--rest-url",
            "http://127.0.0.1:8123",
            "--rest-token",
            "dummy-token",
            "--fail-at",
            stage,
        ],
    )
    assert result.returncode == 1, result.stdout
    # Auto-rollback: jolt restored from .bak (mv semantics — .bak consumed),
    # no green marker written.
    assert (rig["cc"] / "__init__.py").read_text() == "# old release\n"
    assert not (rig["cc"].parent / "jolt.bak").exists()
    assert not (rig["config"] / ".jolt-last-known-good").exists()


def test_ha_rollback_restores_backup(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    cc = rig["cc"].parent
    import shutil

    shutil.copytree(rig["cc"], cc / "jolt.bak")
    (rig["cc"] / "__init__.py").write_text("# broken release\n")
    result = _run(
        HA_ROLLBACK,
        ["--dry-run", "--door", "container", "--config-dir", str(rig["config"])],
    )
    assert result.returncode == 0, result.stderr
    assert (rig["cc"] / "__init__.py").read_text() == "# old release\n"
    assert not (cc / "jolt.bak").exists()


# ---------------------------------------------------------------------------
# 6. verify / deploy-agent / ha-check rigs (the smoke logic
# and the door seams get executed, stubbed only)
# ---------------------------------------------------------------------------


HA_VERIFY = REPO_ROOT / "ci" / "ha-verify.sh"
HA_CHECK = REPO_ROOT / "ci" / "ha-check.sh"
DEPLOY_AGENT = REPO_ROOT / "ci" / "deploy-agent.sh"


def _stub_bin(tmp_path: Path, name: str, body: str) -> dict[str, str]:
    """A PATH shim: ``{name}`` runs ``body``; returns the PATH override."""
    stub = tmp_path / "stub-bin"
    stub.mkdir(exist_ok=True)
    exe = stub / name
    exe.write_text(f"#!/bin/sh\n{body}\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return {"PATH": f"{stub}:{os.environ['PATH']}"}


def test_ha_verify_green_with_stubbed_curl(tmp_path: Path) -> None:
    """The poll+smoke sequence executes against a stubbed curl (no network).

    The stub finds the URL among its arguments POSIX-ly (no ``${@: -1}``
    bashism — ``/bin/sh`` may be dash).
    """
    stub_body = """
url=""
for a in "$@"; do
    case "$a" in *://*) url="$a" ;; esac
done
case "$url" in
    */api/states/*) echo '{"last_updated": "2026-12-13T00:00:00+00:00"}' ;;
    */api/config/config_entries/entry*) echo '[{"entry_id": "abc"}]' ;;
    *) exit 0 ;;
esac
"""
    env = _stub_bin(tmp_path, "curl", stub_body)
    result = _run(
        HA_VERIFY,
        [
            "--rest-url",
            "http://127.0.0.1:8123",
            "--token",
            "stub-token",
            "--entity",
            "sensor.dev_cpu_utilization",
        ],
        **env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "smoke passed" in result.stdout


def test_deploy_agent_dry_run() -> None:
    result = _run(DEPLOY_AGENT, ["--version", "1.2.3", "--dry-run"])
    assert result.returncode == 0, result.stderr
    assert "1.2.3" in result.stdout
    script = DEPLOY_AGENT.read_text()
    assert "ms1design/jolt" in script


def test_ha_check_env_seams(tmp_path: Path) -> None:
    """R1/I4: HA_CHECK_CMD/HA_RESTART_CMD overrides and HA_CONTAINER exist."""
    docker_log = tmp_path / "docker.log"
    docker_stub = _stub_bin(
        tmp_path, "docker", f'printf \'%s\\n\' "$@" >> "{docker_log}"'
    )
    # The documented env overrides replace the door command entirely.
    override = _run_check(
        'HA_CHECK_CMD="echo overrode-check" ha_check_door container', extra_env={}
    )
    assert override.returncode == 0, override.stderr
    assert "overrode-check" in override.stdout
    # Without an override the container door honors HA_CONTAINER.
    container = _run_check(
        "HA_CONTAINER=jetson-dev-ha-1 ha_check_door container", extra_env=docker_stub
    )
    assert container.returncode == 0, container.stderr
    logged = docker_log.read_text()
    assert "exec" in logged and "jetson-dev-ha-1" in logged
    # And the default stays ``homeassistant``.
    docker_log.write_text("")
    default = _run_check("ha_restart_door container", extra_env=docker_stub)
    assert default.returncode == 0, default.stderr
    assert "homeassistant" in docker_log.read_text()


def _run_check(
    body: str, *, extra_env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Source ha-check.sh (main is guarded) and run one sourced helper."""
    return subprocess.run(
        ["bash", "-c", f'source "{HA_CHECK}"\n{body}'],
        capture_output=True,
        text=True,
        env={**os.environ, **extra_env},
        check=False,
    )


def test_quality_scale_file_covers_every_rule() -> None:
    """The self-assessment names all 54 scale rules with legal statuses.

    The slug set is pinned from contributors.home-assistant.io
    /core/quality-scale/rules/ — a drift means the scale changed and the
    ledger needs a re-review, not a silent rename.
    """
    import yaml

    expected = {
        # Bronze (20)
        "action-setup",
        "appropriate-polling",
        "brands",
        "common-modules",
        "config-flow",
        "config-flow-test-coverage",
        "dependency-transparency",
        "docs-actions",
        "docs-conditions",
        "docs-high-level-description",
        "docs-installation-instructions",
        "docs-removal-instructions",
        "docs-triggers",
        "entity-event-setup",
        "entity-unique-id",
        "has-entity-name",
        "runtime-data",
        "test-before-configure",
        "test-before-setup",
        "unique-config-entry",
        # Silver (10)
        "action-exceptions",
        "config-entry-unloading",
        "docs-configuration-parameters",
        "docs-installation-parameters",
        "entity-unavailable",
        "integration-owner",
        "log-when-unavailable",
        "parallel-updates",
        "reauthentication-flow",
        "test-coverage",
        # Gold (21)
        "devices",
        "diagnostics",
        "discovery",
        "discovery-update-info",
        "docs-data-update",
        "docs-examples",
        "docs-known-limitations",
        "docs-supported-devices",
        "docs-supported-functions",
        "docs-troubleshooting",
        "docs-use-cases",
        "dynamic-devices",
        "entity-category",
        "entity-device-class",
        "entity-disabled-by-default",
        "entity-translations",
        "exception-translations",
        "icon-translations",
        "reconfiguration-flow",
        "repair-issues",
        "stale-devices",
        # Platinum (3)
        "async-dependency",
        "inject-websession",
        "strict-typing",
    }

    manifest = json.loads(
        (REPO_ROOT / "custom_components" / "jolt" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["quality_scale"] == "custom"

    rules = yaml.safe_load(
        (REPO_ROOT / "custom_components" / "jolt" / "quality_scale.yaml").read_text(
            encoding="utf-8"
        )
    )["rules"]
    assert set(rules) == expected, (
        "quality_scale.yaml vs the 54-rule scale drifted — re-review the ledger"
    )
    for name, verdict in rules.items():
        status = verdict if isinstance(verdict, str) else verdict["status"]
        assert status in ("done", "todo", "exempt"), f"{name}: {status}"
        if status == "exempt":
            assert isinstance(verdict, dict) and verdict.get("comment"), name
