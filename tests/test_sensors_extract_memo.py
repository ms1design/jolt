"""Memo cache safety for pure snapshot extraction helpers."""

from __future__ import annotations

from custom_components.jolt import sensors_extract as extract


def test_memo_returns_defensive_copies_and_not_poisoned() -> None:
    extract.clear_extract_cache()
    cpu = {
        "cores": {
            "0": {"freq": {"cur": 1500000}},
            "1": {"freq": {"cur": 1600000}},
        }
    }
    first = extract._core_frequencies(cpu)
    assert first == {"0": 1500000.0, "1": 1600000.0}
    first["0"] = 1.0
    first["injected"] = 2.0
    second = extract._core_frequencies(cpu)
    assert second == {"0": 1500000.0, "1": 1600000.0}
    assert second is not first


def test_memo_returns_copied_disk_records() -> None:
    extract.clear_extract_cache()
    disk = {"mounts": [{"device": "/dev/root", "mount": "/", "used_bytes": 1024**3}]}
    first = extract._disk_records(disk)
    assert first[0]["mount"] == "/"
    first[0]["mount"] = "/poison"
    second = extract._disk_records(disk)
    assert second[0]["mount"] == "/"


def test_empty_mapping_does_not_evict_live_cache_entry() -> None:
    extract.clear_extract_cache()
    cpu = {"cores": {"0": {"freq": {"cur": 1500000}}}}
    value = extract._core_frequencies(cpu)
    assert value == {"0": 1500000.0}
    cached_mapping = extract._EXTRACT_CACHE["_core_frequencies"][0]
    assert extract._core_frequencies({}) == {}
    # The live mapping entry survived the empty-section lookup.
    assert extract._EXTRACT_CACHE["_core_frequencies"][0] is cached_mapping
    assert extract._core_frequencies(cpu) == value


def test_changed_mapping_recomputes_and_clear_resets() -> None:
    extract.clear_extract_cache()
    first_cpu = {"cores": {"0": {"freq": {"cur": 1500000}}}}
    second_cpu = {"cores": {"0": {"freq": {"cur": 1700000}}}}
    assert extract._core_frequencies(first_cpu) == {"0": 1500000.0}
    assert extract._core_frequencies(second_cpu) == {"0": 1700000.0}
    extract.clear_extract_cache()
    assert extract._EXTRACT_CACHE == {}
    assert extract._core_frequencies(second_cpu) == {"0": 1700000.0}
