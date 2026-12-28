"""Gates for ``scripts/e2e_lan.sh`` and the README network docs.

CI-runnable without devices: ``--dry-run`` executes the full assertion
matrix against ``scripts/fixtures/e2e-lan/`` and must exit 0. Also checks
the README "Supported setups" section against the operational rules it
must document.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "e2e_lan.sh"
README = REPO_ROOT / "README.md"


def _run_dry_run() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), "--dry-run"],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=REPO_ROOT,
    )


def test_script_exists_and_parses() -> None:
    assert SCRIPT.is_file(), "scripts/e2e_lan.sh must exist"
    result = subprocess.run(
        ["bash", "-n", str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, f"bash -n failed:\n{result.stderr}"


@pytest.mark.skipif(
    shutil.which("shellcheck") is None, reason="shellcheck not installed"
)
def test_shellcheck_clean() -> None:
    result = subprocess.run(
        ["shellcheck", str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (
        f"shellcheck findings:\n{result.stdout}{result.stderr}"
    )


def test_dry_run_exits_zero_idempotent() -> None:
    for attempt in (1, 2):
        result = _run_dry_run()
        assert result.returncode == 0, (
            f"dry-run attempt {attempt} failed (exit {result.returncode}):\n"
            f"{result.stdout}\n{result.stderr}"
        )
        assert "0 failed" in result.stdout, "summary must report zero failures"


def test_dry_run_exercises_full_matrix() -> None:
    result = _run_dry_run()
    stdout = result.stdout
    # Every acceptance step must produce a PASS line in dry mode (matrix is
    # complete — RUN_IP_CHANGE gating lifted, fixtures cover all branches).
    for marker in (
        "preflight.tools",
        "install",
        "discovery",
        "pair.init",
        "pair.submit",
        "entities",
        "ip_change.no_dupes",
        "ip_change.reachable",
        "reauth.trigger",
        "uninstall.run",
        "user.residue",
        "unit.residue",
        "opt.residue",
        "state.residue",
        "avahi.residue",
        "uninstall.ha_entry",
    ):
        assert f"PASS {marker}" in stdout, f"missing dry-run PASS for {marker}"


def test_dry_run_fixtures_complete() -> None:
    """Payload fixtures on disk + trivial constants inlined in the script
    (`fixture()` builtin table) — together they must cover every fixture
    reference the dry-run lane makes."""
    fixture_dir = REPO_ROOT / "scripts" / "fixtures" / "e2e-lan"
    on_disk = {
        str(path.relative_to(fixture_dir))
        for path in fixture_dir.rglob("*")
        if path.is_file()
    }
    payload = {
        "ha/entries_before.json",
        "ha/entries_after.json",
        "ha/flow_form.json",
        "ha/flow_entry.json",
        "ha/states.json",
        "device/install.txt",
        "device/uninstall.txt",
        "device/ip.txt",
        "device/ip_new.txt",
    }
    assert payload <= on_disk, f"missing fixtures: {sorted(payload - on_disk)}"
    # the inlined one-worders: the builtin table must name each of them
    builtin = (REPO_ROOT / "scripts" / "e2e_lan.sh").read_text()
    trivial = {
        "ha/api_ok.code",
        "ha/entry_delete.code",
        "device/ping_ok.code",
        "device/ping_wrong.code",
        "device/renew.txt",
        "device/user.txt",
        "device/unit.txt",
        "device/opt.txt",
        "device/state.txt",
        "device/avahi.txt",
        "device/sudoers.txt",
        "device/polkit.txt",
        "device/helper.txt",
        "device/ufw.txt",
    }
    inlined = {name for name in trivial if name in builtin}
    assert inlined == trivial, f"not inlined in fixture(): {sorted(trivial - inlined)}"


# --------------------------------------------- README vs operational rules --
# One needle per operational rule the README's "Supported setups" section
# must document.

README_SUPPORTED_SETUPS_NEEDLES = [
    # single mDNS stack per host (RFC 6762 §15).
    "Single mDNS stack per host",
    "avahi-daemon",
    "RFC 6762",
    # TXT budget, secrets never in TXT (auth=token flag only).
    "200 B",
    "auth=token",
    # ufw 5353/udp in; docker bridge NATs multicast →
    # host networking or manual-add fallback.
    "5353/udp",
    "8720/tcp",
    "host networking",
    "Manual-add fallback",
    # no VLAN reflector in v1; same-subnet requirement.
    "VLAN reflector",
    "Same subnet required",
    # instance rename cosmetic; identity = id TXT → unique_id.
    "cosmetic",
    "unique_id",
    # HAOS deploy door: container door; 22222 dev SSH.
    "22222",
]


def test_readme_supported_setups_covers_operational_rules() -> None:
    text = README.read_text(encoding="utf-8")
    assert "### Host requirements" in text, (
        "README needs the condensed 'Host requirements' subsection "
        "(under Supported Devices & Features)"
    )
    missing = [
        needle for needle in README_SUPPORTED_SETUPS_NEEDLES if needle not in text
    ]
    assert not missing, f"README missing coverage for: {missing}"
