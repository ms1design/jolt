"""T04 regressions: LLM fleet entity naming, host prefixing, purge, grace.

Focused coverage for the T04 defects:

- same-kind servers on different ports have distinct names + entity ids;
- ``JetsonServicesEntity`` and ``ClusterEntity`` entities are host-prefixed;
- sanitized kinds round-trip through unique ids and the registry sweeps;
- legacy raw-kind model/loaded/binary rows are removed by the stale sweep;
- ``_purge_retired_loaded_models`` parses kinds containing underscores;
- the stale sweep runs when the first snapshot lands after a failed refresh;
- pending grace removals are retried when ``entity_id`` is still ``None``;
- bounded add retries replace in-flight entities and removal wins ordering;
- ``ServicesSync._pending_seed`` survives a ``data is None`` sync;
- presence removal/add retries and clears in-flight state;
- all four LLM entity families include the port in their names.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.util import slugify
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.jolt.binary_sensor import LLMServerBinarySensor
from custom_components.jolt.const import (
    API_V1_PREFIX,
    DOMAIN,
    IDENTITY_ENDPOINT,
    SERVICES_OPTIONS_ENDPOINT,
)
from custom_components.jolt.economics import TokenEconomics
from custom_components.jolt.presence import PresenceEntitySync
from custom_components.jolt.sensors_services import (
    LLMServerDecodeTokensPerSecondSensor,
    LLMServerDecodeTokensTotalSensor,
    LLMServerLoadedModelSensor,
    LLMServerModelsSensor,
    LLMServerPrefillTokensPerSecondSensor,
    LLMServerPrefillTokensTotalSensor,
    LLMServerTokensPerSecondSensor,
    _llm_key_from_unique_id,
    _purge_litellm_tps,
    _purge_retired_loaded_models,
    _purge_stale_llm_entities,
)
from custom_components.jolt.services_coordinator import (
    ServerRecord,
    ServicesSnapshot,
    parse_services_payload,
)
from custom_components.jolt.services_entities import ServicesSync, sanitize_kind
from tests.helpers import (
    DEVICE_ID,
    ENTRY_DATA,
    STATUS_URL,
    agent_url,
    valid_status_payload,
)
from tests.test_cluster_ha import (
    DEVICE_ID_A,
    DEVICE_ID_B,
    HOST_A,
    HOST_B,
    mock_host,
    spark_identity,
    spark_status,
)
from tests.test_cluster_ha import OPTIONS as CLUSTER_OPTIONS
from tests.test_entities import IDENTITY_PAYLOAD, _registry_entries, _setup_entry
from tests.test_services_ha import (
    _setup_services_entry,
    mock_services,
    ollama_record,
    services_payload,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CLIENT_DIR = REPO_ROOT / "client"
if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

from jolt_agent.services.probe import _empty_payload  # noqa: E402


def _record(kind: str = "ollama", port: int = 11434) -> ServerRecord:
    return ServerRecord(
        kind=kind,
        port=port,
        version=None,
        auth_required=False,
        models=({"id": "llama3"},),
        api="openai",
    )


class _FakeCoordinator:
    """Minimal coordinator surface consumed by ServicesSync / presence sync."""

    def __init__(self, data: Any = None) -> None:
        self.data = data
        self._listeners: list[Any] = []

    def async_add_listener(self, listener: Any) -> Any:
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove


def _new_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=dict(ENTRY_DATA),
        unique_id=DEVICE_ID,
        title="T04",
        options=dict(CLUSTER_OPTIONS),
    )
    entry.add_to_hass(hass)
    return entry


async def test_same_kind_different_ports_distinct_names_and_entity_ids(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Two same-kind servers on different ports never collide on names/ids."""
    holder: dict[str, Any] = {
        "payload": services_payload(
            ollama_record(port=11434), ollama_record(port=11435)
        )
    }
    entry = await _setup_services_entry(hass, aioclient_mock, holder)
    registry = _registry_entries(hass, entry)

    suffix_a = f"{DEVICE_ID}-llm_ollama_11434_models"
    suffix_b = f"{DEVICE_ID}-llm_ollama_11435_models"
    reg_a = registry[suffix_a]
    reg_b = registry[suffix_b]
    assert reg_a.entity_id is not None and reg_b.entity_id is not None
    assert reg_a.entity_id != reg_b.entity_id
    state_a = hass.states.get(reg_a.entity_id)
    state_b = hass.states.get(reg_b.entity_id)
    assert state_a is not None and state_b is not None
    name_a = state_a.attributes["friendly_name"]
    name_b = state_b.attributes["friendly_name"]
    assert name_a != name_b
    assert "11434" in name_a and "11435" in name_b
    assert "llm ollama 11434 models" in name_a
    assert "llm ollama 11435 models" in name_b


async def test_sanitized_kind_unique_id_and_stale_purge_round_trip(
    hass: HomeAssistant,
) -> None:
    """Uppercase/punctuation kinds share one sanitized parse and never churn."""
    entry = _new_entry(hass)
    registry = er.async_get(hass)
    kind = "My-Kind!"
    sanitized = sanitize_kind(kind)

    def seed(unique_id: str) -> Any:
        return registry.async_get_or_create(
            "sensor", DOMAIN, unique_id, config_entry=entry
        )

    active_tps = seed(f"{DEVICE_ID}-llm_{sanitized}_9000_tokens_per_second")
    active_models = seed(f"{DEVICE_ID}-llm_{sanitized}_9000_models")
    stale = seed(f"{DEVICE_ID}-llm_other_9001_models")
    for reg in (active_tps, active_models, stale):
        assert reg.entity_id is not None

    assert _llm_key_from_unique_id(active_tps.unique_id, DEVICE_ID) == (
        sanitized,
        9000,
    )
    _purge_stale_llm_entities(
        registry, entry.entry_id, DEVICE_ID, [_record(kind=kind, port=9000)]
    )

    assert registry.async_get_entity_id("sensor", DOMAIN, active_tps.unique_id)
    assert registry.async_get_entity_id("sensor", DOMAIN, active_models.unique_id)
    assert registry.async_get_entity_id("sensor", DOMAIN, stale.unique_id) is None


async def test_legacy_raw_kind_llm_rows_are_removed(
    hass: HomeAssistant,
) -> None:
    """Legacy raw-kind models/loaded/binary rows do not orphan after sanitization."""
    entry = _new_entry(hass)
    registry = er.async_get(hass)
    raw_kind = "My-Kind!"
    port = 9000

    def seed(domain: str, unique_id: str) -> Any:
        return registry.async_get_or_create(
            domain, DOMAIN, unique_id, config_entry=entry
        )

    legacy = [
        seed("sensor", f"{DEVICE_ID}-llm_{raw_kind}_{port}_models"),
        seed("sensor", f"{DEVICE_ID}-llm_{raw_kind}_{port}_loaded_model"),
        seed("binary_sensor", f"{DEVICE_ID}-llm_{raw_kind}_{port}"),
    ]
    canonical_models = seed(
        "sensor",
        f"{DEVICE_ID}-llm_{sanitize_kind(raw_kind)}_{port}_models",
    )
    for reg in (*legacy, canonical_models):
        assert reg.entity_id is not None

    _purge_stale_llm_entities(
        registry,
        entry.entry_id,
        DEVICE_ID,
        [_record(kind=raw_kind, port=port)],
    )

    for reg in legacy:
        assert registry.async_get(reg.entity_id) is None
    assert registry.async_get(canonical_models.entity_id) is not None


def test_port_less_legacy_litellm_tps_is_purged(hass: HomeAssistant) -> None:
    """Old port-less litellm tps ids are still swept."""
    entry = _new_entry(hass)
    registry = er.async_get(hass)
    legacy = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-llm_litellm_tokens_per_second",
        config_entry=entry,
        suggested_object_id="llm_litellm_tokens_per_second",
    )
    assert legacy.entity_id is not None
    _purge_litellm_tps(registry, entry.entry_id)
    assert registry.async_get(legacy.entity_id) is None


def test_retired_loaded_models_sweep_handles_underscore_kind(
    hass: HomeAssistant,
) -> None:
    """A kind containing ``_`` is parsed whole, not split into capable suffix."""
    entry = _new_entry(hass)
    registry = er.async_get(hass)

    def seed(kind: str, port: int) -> Any:
        return registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{DEVICE_ID}-llm_{sanitize_kind(kind)}_{port}_loaded_model",
            config_entry=entry,
        )

    retired = seed("x_triton", 8001)
    kept_ollama = seed("ollama", 11434)
    kept_triton = seed("triton", 8002)
    for reg in (retired, kept_ollama, kept_triton):
        assert reg.entity_id is not None

    _purge_retired_loaded_models(registry, entry.entry_id)

    assert registry.async_get_entity_id("sensor", DOMAIN, retired.unique_id) is None
    assert registry.async_get_entity_id("sensor", DOMAIN, kept_ollama.unique_id)
    assert registry.async_get_entity_id("sensor", DOMAIN, kept_triton.unique_id)


def test_t37_engine_row_suffixes_parse_for_purge_sweeps(
    hass: HomeAssistant,
) -> None:
    """Prefill/decode rate+total unique ids parse for purge + stale sweeps."""
    entry = _new_entry(hass)
    registry = er.async_get(hass)
    tails = (
        "prefill_tokens_per_second",
        "decode_tokens_per_second",
        "prefill_tokens_total",
        "decode_tokens_total",
        "tokens_per_second",
    )

    def seed(unique_id: str) -> Any:
        return registry.async_get_or_create(
            "sensor", DOMAIN, unique_id, config_entry=entry
        )

    proxy_rows = [seed(f"{DEVICE_ID}-llm_litellm_8000_{tail}") for tail in tails]
    legacy_proxy = seed(f"{DEVICE_ID}-llm_litellm_{tails[0]}")
    active_rows = [seed(f"{DEVICE_ID}-llm_vllm_6001_{tail}") for tail in tails]
    stale_rows = [seed(f"{DEVICE_ID}-llm_other_9000_{tail}") for tail in tails]
    for reg in (*proxy_rows, legacy_proxy, *active_rows, *stale_rows):
        assert reg.entity_id is not None

    for reg in active_rows:
        assert _llm_key_from_unique_id(reg.unique_id, DEVICE_ID) == ("vllm", 6001)

    _purge_litellm_tps(registry, entry.entry_id)
    for reg in (*proxy_rows, legacy_proxy):
        assert registry.async_get(reg.entity_id) is None

    _purge_stale_llm_entities(
        registry, entry.entry_id, DEVICE_ID, [_record(kind="vllm", port=6001)]
    )
    for reg in active_rows:
        assert registry.async_get(reg.entity_id) is not None
    for reg in stale_rows:
        assert registry.async_get(reg.entity_id) is None


def test_placeholder_snapshot_is_not_authoritative() -> None:
    """The pre-scan ``_empty_payload`` shape has no completed-scan marker."""
    placeholder = parse_services_payload(_empty_payload(60))
    assert placeholder.servers == ()
    assert placeholder.scan_completed is False

    real = parse_services_payload(services_payload(ollama_record()))
    assert real.scan_completed is True


async def test_placeholder_snapshot_preserves_live_rows_until_real_scan(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """T26: pre-scan placeholder never purges rows; first real scan sweeps."""
    holder: dict[str, Any] = {"payload": _empty_payload(60)}
    mock_services(aioclient_mock, holder)
    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=IDENTITY_PAYLOAD)
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    aioclient_mock.get(
        agent_url(f"{API_V1_PREFIX}/control/jetson_clocks"),
        json={"boot": False},
    )
    aioclient_mock.post(
        agent_url(SERVICES_OPTIONS_ENDPOINT), json={"servers": [], "meta": {}}
    )

    entry = _new_entry(hass)
    registry = er.async_get(hass)
    live = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-llm_ollama_11434_models",
        config_entry=entry,
        suggested_object_id="custom_live_ollama",
    )
    assert live.entity_id is not None
    registry.async_update_entity(live.entity_id, name="Custom Ollama")
    stale = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-llm_stale_9900_models",
        config_entry=entry,
        suggested_object_id="llm_stale_9900_models",
    )
    assert stale.entity_id is not None

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    entries = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-llm_ollama_11434_models" in entries
    assert f"{DEVICE_ID}-llm_stale_9900_models" in entries
    assert entries[f"{DEVICE_ID}-llm_ollama_11434_models"].entity_id == live.entity_id

    from custom_components.jolt import get_runtime_data

    services = get_runtime_data(entry).services
    assert services is not None
    holder["payload"] = services_payload(ollama_record())
    await services.async_refresh()
    await hass.async_block_till_done()

    entries = _registry_entries(hass, entry)
    preserved = entries.get(f"{DEVICE_ID}-llm_ollama_11434_models")
    assert preserved is not None
    assert preserved.entity_id == live.entity_id
    assert preserved.name == "Custom Ollama"
    assert f"{DEVICE_ID}-llm_stale_9900_models" not in entries


async def test_stale_sweep_runs_when_first_snapshot_recovers(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A failed first services refresh does not prevent the later sweep."""
    holder: dict[str, Any] = {
        "status": 500,
        "payload": services_payload(ollama_record()),
    }
    entry = await _setup_services_entry(hass, aioclient_mock, holder)
    assert entry.state is ConfigEntryState.LOADED
    from custom_components.jolt import get_runtime_data

    services = get_runtime_data(entry).services
    assert services is not None and services.data is None

    registry = er.async_get(hass)
    stale = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-llm_stale_9900_models",
        config_entry=entry,
        suggested_object_id="llm_stale_9900_models",
    )
    assert stale.entity_id is not None

    holder["status"] = 200
    await services.async_refresh()
    await hass.async_block_till_done()

    entries = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-llm_stale_9900_models" not in entries
    # The pending add-grace waiver survived the failed sync: the live row
    # materialises immediately on the recovered snapshot.
    assert f"{DEVICE_ID}-llm_ollama_11434_models" in entries


async def test_services_sync_pending_seed_survives_data_none(
    hass: HomeAssistant,
) -> None:
    """A no-data sync must not consume the add-grace waiver."""
    coordinator = _FakeCoordinator(data=None)
    sync = ServicesSync(
        hass,
        coordinator,  # type: ignore[arg-type]
        lambda *_args, **_kwargs: None,
        lambda record: [Entity()],
        device_id=DEVICE_ID,
        identity={},
        grace=30.0,
    )
    sync.start()
    assert sync._pending_seed is True

    coordinator.data = ServicesSnapshot(servers=(_record(),), meta={})
    sync.sync()
    assert sync._pending_seed is False
    assert ("ollama", 11434) in sync._entities


async def test_services_sync_retries_pending_removal_and_removes_row(
    hass: HomeAssistant,
) -> None:
    """A grace-expired key with ``entity_id is None`` is retried next sync."""
    entry = _new_entry(hass)
    registry = er.async_get(hass)
    reg = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-llm_ollama_11434_models",
        config_entry=entry,
        suggested_object_id="llm_ollama_11434_models",
    )
    assert reg.entity_id is not None

    coordinator = _FakeCoordinator(data=ServicesSnapshot(servers=(_record(),), meta={}))
    added: list[list[Entity]] = []
    entities = [Entity()]
    sync = ServicesSync(
        hass,
        coordinator,  # type: ignore[arg-type]
        lambda new_entities, *_args: added.append(list(new_entities)),
        lambda record: list(entities),
        device_id=DEVICE_ID,
        identity={},
        grace=0.0,
    )
    sync.start()
    entity = entities[0]
    assert entity.entity_id is None
    assert ("ollama", 11434) in sync._entities

    coordinator.data = ServicesSnapshot(servers=(), meta={})
    sync.sync()
    assert ("ollama", 11434) in sync._entities
    assert ("ollama", 11434) in sync._pending_removals

    entity.entity_id = reg.entity_id
    sync.sync()
    assert ("ollama", 11434) not in sync._entities
    assert ("ollama", 11434) not in sync._pending_removals
    assert registry.async_get_entity_id("sensor", DOMAIN, reg.unique_id) is None


async def test_services_sync_bounded_add_retry_clears_in_flight(
    hass: HomeAssistant,
) -> None:
    """An entity whose registration never completes is replaced by a fresh one."""
    coordinator = _FakeCoordinator(data=ServicesSnapshot(servers=(_record(),), meta={}))
    created: list[Entity] = []

    def factory(record: ServerRecord) -> list[Entity]:
        entity = Entity()
        created.append(entity)
        return [entity]

    sync = ServicesSync(
        hass,
        coordinator,  # type: ignore[arg-type]
        lambda *_args, **_kwargs: None,
        factory,
        device_id=DEVICE_ID,
        identity={},
        grace=0.0,
    )
    sync.start()
    first = created[0]
    assert sync._entities[("ollama", 11434)] == [first]

    # Two retry ticks increment the counter; the third replaces the entity.
    for _ in range(2):
        sync.sync()
        assert sync._entities[("ollama", 11434)] == [first]
    sync.sync()
    assert len(created) == 2
    replacement = created[1]
    assert replacement is not first
    assert sync._entities[("ollama", 11434)] == [replacement]
    assert ("ollama", 11434) not in sync._add_attempts


async def test_services_sync_removal_precedes_add_retry(
    hass: HomeAssistant,
) -> None:
    """A removed key with registered + unregistered entities still cleans rows."""
    entry = _new_entry(hass)
    registry = er.async_get(hass)
    reg = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-llm_ollama_11434_models",
        config_entry=entry,
        suggested_object_id="llm_ollama_11434_models",
    )
    assert reg.entity_id is not None

    coordinator = _FakeCoordinator(data=ServicesSnapshot(servers=(_record(),), meta={}))
    created: list[Entity] = []

    def factory(record: ServerRecord) -> list[Entity]:
        registered = Entity()
        registered.entity_id = reg.entity_id
        unregistered = Entity()
        created.extend([registered, unregistered])
        return [registered, unregistered]

    sync = ServicesSync(
        hass,
        coordinator,  # type: ignore[arg-type]
        lambda *_args, **_kwargs: None,
        factory,
        device_id=DEVICE_ID,
        identity={},
        grace=0.0,
    )
    sync.start()
    # Push the bounded-add counter to its threshold while still active.
    sync.sync()
    sync.sync()
    coordinator.data = ServicesSnapshot(servers=(), meta={})
    sync.sync()

    # The registered row is removed even though the key is pending removal
    # because its sibling is still unregistered.
    assert registry.async_get(reg.entity_id) is None
    assert ("ollama", 11434) in sync._entities
    assert ("ollama", 11434) in sync._pending_removals


async def test_presence_removal_retry_and_in_flight_clear(
    hass: HomeAssistant,
) -> None:
    """Presence removal retries while unregistered, then clears state."""
    entry = _new_entry(hass)
    registry = er.async_get(hass)
    reg = registry.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        f"{DEVICE_ID}-throttle_active",
        config_entry=entry,
        suggested_object_id="throttle_active",
    )
    assert reg.entity_id is not None

    state = {"present": True}
    coordinator = _FakeCoordinator()
    created: list[Entity] = []

    def factory() -> Entity:
        entity = Entity()
        created.append(entity)
        return entity

    sync = PresenceEntitySync(
        hass,
        coordinator,  # type: ignore[arg-type]
        lambda entities, *_args: None,
        present=lambda _coordinator: state["present"],
        factory=factory,  # type: ignore[arg-type]
    )
    sync.sync()
    assert len(created) == 1
    first = created[0]
    assert sync._entity is first

    # Absent tick while registration is still in flight: retry, keep state.
    state["present"] = False
    sync.sync()
    assert sync._entity is first

    # Once registration lands, the next absent tick removes the row + state.
    first.entity_id = reg.entity_id
    sync.sync()
    assert sync._entity is None
    assert registry.async_get_entity_id("binary_sensor", DOMAIN, reg.unique_id) is None

    # A later present tick creates a replacement.
    state["present"] = True
    sync.sync()
    assert len(created) == 2
    assert sync._entity is created[1]

    # Registration never completes: bounded absent retries clear the state.
    state["present"] = False
    for _ in range(3):
        sync.sync()
    assert sync._entity is None

    state["present"] = True
    sync.sync()
    assert len(created) == 3
    assert sync._entity is created[2]

    # Present ticks while registration keeps failing replace the in-flight
    # entity with a fresh one after the bounded retries reset.
    stale = created[2]
    for _ in range(2):
        sync.sync()
        assert sync._entity is stale
    sync.sync()
    assert len(created) == 4
    assert sync._entity is created[3]
    assert sync._entity is not stale
    assert sync._add_attempts == 0


async def test_services_entities_host_prefixed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """LLM service entities receive the hostname-prefixed entity-id scheme."""
    hostname = "agx-orin-lab"
    identity = {**IDENTITY_PAYLOAD, "hostname": hostname}
    holder: dict[str, Any] = {"payload": services_payload(ollama_record())}
    mock_services(aioclient_mock, holder)
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=valid_status_payload(),
        identity_payload=identity,
    )
    host_slug = slugify(hostname)
    entries = _registry_entries(hass, entry)
    llm_entries = [
        reg
        for unique_id, reg in entries.items()
        if "-llm_" in unique_id and reg.entity_id is not None
    ]
    assert llm_entries
    assert all(host_slug in (reg.entity_id or "") for reg in llm_entries)


async def test_cluster_entities_host_prefixed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Cluster-device entities receive the owner host's prefix."""
    from custom_components.jolt.cluster import async_confirm_cluster

    hostname_a = "spark-alpha"
    hostname_b = "spark-beta"

    def identity(device_id: str, peers: list[str], hostname: str) -> dict[str, Any]:
        return {**spark_identity(device_id, peers), "hostname": hostname}

    entries: list[MockConfigEntry] = []
    names = {DEVICE_ID_A: hostname_a, DEVICE_ID_B: hostname_b}
    for host, device_id, peers, hostname in (
        (HOST_A, DEVICE_ID_A, [HOST_B], hostname_a),
        (HOST_B, DEVICE_ID_B, [HOST_A], hostname_b),
    ):
        mock_host(
            aioclient_mock,
            host,
            device_id,
            identity(device_id, peers, hostname),
            spark_status(device_id),
        )
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                "host": host,
                "port": 47800,
                "token": "secret",
                "device_id": device_id,
            },
            unique_id=device_id,
            title=f"Spark {device_id[-1]}",
            options=dict(CLUSTER_OPTIONS),
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        entries.append(entry)

    group_uuid = async_confirm_cluster(hass, entries[0], entries[1])
    await hass.async_block_till_done()

    owner = min(entries, key=lambda entry: entry.entry_id)
    owner_host = names[owner.unique_id]
    owner_slug = slugify(owner_host)
    registry = er.async_get(hass)
    cluster_rows = [
        reg
        for reg in registry.entities.values()
        if reg.unique_id.startswith(f"cluster-{group_uuid}-")
        and reg.entity_id is not None
    ]
    assert cluster_rows
    assert all(owner_slug in (reg.entity_id or "") for reg in cluster_rows)


def test_llm_sensor_names_include_port_all_families() -> None:
    """Port is part of every LLM family's display name."""
    coordinator = _FakeCoordinator()
    record = _record(kind="vllm", port=8001)
    kwargs = {
        "device_id": DEVICE_ID,
        "identity": {},
        "record": record,
    }
    models = LLMServerModelsSensor(coordinator, **kwargs)  # type: ignore[arg-type]
    loaded = LLMServerLoadedModelSensor(coordinator, **kwargs)  # type: ignore[arg-type]
    tps = LLMServerTokensPerSecondSensor(
        coordinator,
        economics=TokenEconomics(),
        **kwargs,  # type: ignore[arg-type]
    )
    prefill_tps = LLMServerPrefillTokensPerSecondSensor(
        coordinator,
        economics=TokenEconomics(),
        **kwargs,  # type: ignore[arg-type]
    )
    decode_tps = LLMServerDecodeTokensPerSecondSensor(
        coordinator,
        economics=TokenEconomics(),
        **kwargs,  # type: ignore[arg-type]
    )
    prefill_total = LLMServerPrefillTokensTotalSensor(
        coordinator,
        economics=TokenEconomics(),
        **kwargs,  # type: ignore[arg-type]
    )
    decode_total = LLMServerDecodeTokensTotalSensor(
        coordinator,
        economics=TokenEconomics(),
        **kwargs,  # type: ignore[arg-type]
    )
    binary = LLMServerBinarySensor(coordinator, **kwargs)  # type: ignore[arg-type]
    assert models.name == "llm vllm 8001 models"
    assert loaded.name == "llm vllm 8001 loaded model"
    assert tps.name == "llm vllm 8001 tokens per second"
    assert prefill_tps.name == "llm vllm 8001 prefill tokens per second"
    assert decode_tps.name == "llm vllm 8001 decode tokens per second"
    assert prefill_total.name == "llm vllm 8001 prefill tokens total"
    assert decode_total.name == "llm vllm 8001 decode tokens total"
    # Display precision suggestions: 2 decimals for rates, none for totals.
    assert prefill_tps._attr_suggested_display_precision == 2
    assert decode_tps._attr_suggested_display_precision == 2
    assert prefill_total._attr_suggested_display_precision == 0
    assert decode_total._attr_suggested_display_precision == 0
    assert binary.name == "llm vllm 8001"


async def test_sanitized_proxy_capable_kind_factory_gates(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Sanitized kind forms drive the factory gates consistently."""
    holder: dict[str, Any] = {
        "payload": services_payload(
            {
                "kind": "LiteLLM",
                "port": 8000,
                "version": None,
                "auth_required": False,
                "models": [{"id": "gpt-4o"}],
                "api": "openai",
            },
            {
                "kind": "Ollama",
                "port": 11434,
                "version": "0.5.7",
                "auth_required": False,
                "models": [{"id": "llama3", "loaded": True}],
                "api": "openai",
            },
        )
    }
    entry = await _setup_services_entry(hass, aioclient_mock, holder)
    entries = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-llm_litellm_8000_models" in entries
    assert f"{DEVICE_ID}-llm_litellm_8000_tokens_per_second" not in entries
    assert f"{DEVICE_ID}-llm_ollama_11434_loaded_model" in entries
