"""Blueprint hygiene: every shipped automation blueprint must parse through
Home Assistant's own blueprint schema, carry a correct ``source_url``, be
present in the README blueprint table (the import buttons are generated from
it — drift there means a dead button), and — the layer where regressions
actually live — render into a valid automation end to end.
"""

from __future__ import annotations

import pathlib
import re
import shutil
from typing import Any

from homeassistant.components.automation.config import (
    AUTOMATION_BLUEPRINT_SCHEMA,
    _async_validate_config_item,
)
from homeassistant.components.blueprint.models import Blueprint
from homeassistant.util import yaml as yaml_util

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
BLUEPRINT_DIR = REPO_ROOT / "blueprints" / "automation"
RAW_BASE = "https://raw.githubusercontent.com/ms1design/jolt/main"
BLOB_BASE = "https://github.com/ms1design/jolt/blob/main"

# Required inputs only (no ``default`` in the blueprint): everything else
# renders from defaults. Values are shape-plausible; validation never
# touches real entities.
REQUIRED_INPUTS: dict[str, dict[str, Any]] = {
    "thermal-guardian.yaml": {"temperature_entities": ["sensor.device_tj"]},
    "throttle-watch.yaml": {},
    "ambient-fan-coach.yaml": {
        "device_temp": "sensor.device_tj",
        "fan_entity": "fan.device_fan",
    },
    "power-guardian.yaml": {"power_entity": "sensor.device_power"},
    "ups-safe-shutdown.yaml": {"shutdown_button": "button.device_poweroff"},
    "availability-watch.yaml": {"watched": ["sensor.device_power"]},
    "cluster-link-watch.yaml": {"link_sensors": ["sensor.cluster_interlink"]},
    "green-hours-performance.yaml": {
        "price_entity": "sensor.energy_price",
        "performance_entity": "select.device_power_mode",
        "performance_option": "MAXN",
        "quiet_option": "25W",
    },
}


def _load(path: pathlib.Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml_util.load_yaml_dict(path)
    assert isinstance(data, dict), f"{path.name}: not a mapping"
    return data


def _blueprint_paths() -> list[pathlib.Path]:
    paths = sorted(BLUEPRINT_DIR.glob("*.yaml"))
    assert paths, "no blueprints found — the suite died with the directory?"
    return paths


def test_blueprints_parse_and_validate() -> None:
    """HA's blueprint + automation schema must accept every file verbatim."""
    names: set[str] = set()
    for path in _blueprint_paths():
        raw = _load(path)
        blueprint = Blueprint(
            raw,
            path=str(path),
            expected_domain="automation",
            schema=AUTOMATION_BLUEPRINT_SCHEMA,
        )

        meta = raw["blueprint"]
        assert meta["domain"] == "automation"
        assert meta["name"] not in names, f"duplicate blueprint name: {meta['name']}"
        names.add(meta["name"])

        # source_url must point at this file's GitHub page — the README's
        # My Home Assistant badge carries the raw URL variant.
        expected = f"{BLOB_BASE}/blueprints/automation/{path.name}"
        assert meta.get("source_url") == expected, (
            f"{path.name}: source_url {meta.get('source_url')!r} != {expected!r}"
        )

        for input_name, payload in blueprint.inputs.items() if blueprint.inputs else []:
            assert payload.get("name"), f"{path.name}: input '{input_name}' unnamed"
            assert "selector" in payload, (
                f"{path.name}: input '{input_name}' has no selector"
            )


def test_blueprints_listed_in_readme() -> None:
    """Every blueprint file must appear in the README (table + import link)."""
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "blueprint_import" in readme, "README lost the import-badge column"
    for path in _blueprint_paths():
        assert path.name in readme, f"{path.name}: missing from README table"


def test_blueprint_inputs_referenced() -> None:
    """Every declared input must be consumed via !input somewhere."""
    for path in _blueprint_paths():
        text = path.read_text(encoding="utf-8")
        for input_name in _load(path)["blueprint"]["input"]:
            pattern = rf"!input\s+{re.escape(input_name)}\b"
            assert re.search(pattern, text), (
                f"{path.name}: input '{input_name}' declared but never used"
            )


async def test_blueprints_render_to_valid_automations(hass, tmp_path) -> None:
    """The full pipeline: blueprint + inputs -> automation config, validated.

    Catches the regression class schema-parsing cannot: an ``!input`` moved
    into an illegal position, a variable referenced before assignment, a
    trigger/condition/action the automation schema rejects after
    substitution.
    """
    bp_dir = pathlib.Path(hass.config.config_dir) / "blueprints" / "automation"
    bp_dir.mkdir(parents=True, exist_ok=True)
    for path in _blueprint_paths():
        shutil.copy(path, bp_dir / path.name)

    for path in _blueprint_paths():
        missing = {
            k
            for k in _load(path)["blueprint"]["input"]
            if "default" not in _load(path)["blueprint"]["input"][k]
        } - REQUIRED_INPUTS.get(path.name, {}).keys()
        assert not missing, f"{path.name}: required inputs missing from test: {missing}"

        config = {
            "alias": f"render-check-{path.stem}",
            "use_blueprint": {
                "path": path.name,
                "input": REQUIRED_INPUTS.get(path.name, {}),
            },
        }
        await _async_validate_config_item(
            hass, config, raise_on_errors=True, warn_on_errors=False
        )
