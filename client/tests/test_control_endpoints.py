# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Endpoint tests: the real app under TestClient with a fake executor.

Self-contained seams (conftest untouched): capability stubs + recording
executor are defined here. Covers the HTTP contract — 202 ack envelope with
journal id, X-Request-Id idempotency replay, 409 concurrency, problem+json
envelopes for gating/conflicts, capability gating matrix (orin/spark/
unknown), polkit-absent degradation, drop-caches note attr.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientResponse
from aiohttp.test_utils import TestClient, TestServer
from conftest import AppClient, write_token_file

from jolt_agent.app import REQUEST_ID_HEADER, create_app
from jolt_agent.binaries import PKCHECK_BIN, SUDO_BIN, SYSTEMCTL_BIN
from jolt_agent.config import AgentConfig
from jolt_agent.control import (
    DROP_CACHES_HELPER,
    EXEC_TIMEOUT,
    HWMON_DIR,
    JETSON_CLOCKS_BIN,
    NVFANCONTROL_CONF,
    NVPMODEL_BIN,
    THERMAL_DIR,
    ControlError,
    ControlService,
    DropCachesRunner,
    ExecResult,
)
from jolt_agent.providers import ProviderRegistry, StubProvider

Handler = Callable[[list[str]], Awaitable[ExecResult]]

ORIN_CAPS: dict[str, Any] = {
    "providers": ["stub-jtop"],
    "controls": ["nvpmodel", "jetson_clocks", "fan"],
    "nvpmodel_models": [
        {"id": 0, "name": "POWER_MAXN", "requires_reboot": False},
        {"id": 1, "name": "POWER_MODE_15W", "requires_reboot": True},
    ],
    "family": "p3767",
    "jetson_clocks": False,
}

SPARK_CAPS: dict[str, Any] = {
    "providers": ["stub-spark"],
    "controls": ["power", "drop_caches"],
    "nvpmodel_models": [],
    "family": "dgx-spark",
}

UNKNOWN_CAPS: dict[str, Any] = {
    "providers": ["stub-jtop", "stub-spark"],
    "controls": [],
    "nvpmodel_models": [],
}

# gpu_clock capability shapes (contract v2; mirrors test_control.py —
# self-contained on purpose): curated presets + the probed mode default.
ORIN_GPU_CLOCK_CAPS: dict[str, Any] = {
    **ORIN_CAPS,
    "controls": [*ORIN_CAPS["controls"], "gpu_clock"],
    "gpu_clock": {
        "presets_mhz": [408, 612],
        "default_mhz": 1300,
        "mechanism": "devfreq",
    },
}

SPARK_GPU_CLOCK_CAPS: dict[str, Any] = {
    **SPARK_CAPS,
    "controls": [*SPARK_CAPS["controls"], "gpu_clock"],
    "gpu_clock": {
        "presets_mhz": [1400, 1800, 2100, 2200],
        "default_mhz": 2418,
        "mechanism": "smi",
    },
}

CONTROL = "/api/v1/control"


# --------------------------------------------------------------------------
# Seams (duplicated from test_control.py on purpose — self-contained)
# --------------------------------------------------------------------------


class FakeExecutor:
    """Recording executor: every call appended; results scriptable via handler."""

    def __init__(self, handler: Handler | None = None) -> None:
        self.calls: list[tuple[list[str], str | None, float]] = []
        self._handler = handler

    async def run(
        self, command: Sequence[str], *, stdin: str | None = None, timeout: float = EXEC_TIMEOUT
    ) -> ExecResult:
        self.calls.append((list(command), stdin, timeout))
        if self._handler is not None:
            return await self._handler(list(command))
        return ExecResult(0)

    def commands(self) -> list[list[str]]:
        return [command for command, _, _ in self.calls]


class CapsStub(StubProvider):
    """StubProvider whose capability probe returns a fixed dict."""

    def __init__(self, provider_name: str, caps: dict[str, Any]) -> None:
        super().__init__(provider_name)
        self._caps = caps

    async def capabilities(self) -> dict[str, Any]:
        return dict(self._caps)


def build_service(
    config: AgentConfig,
    caps: dict[str, Any],
    executor: FakeExecutor,
    *,
    hwmon_dir: str = HWMON_DIR,
    thermal_dir: str = THERMAL_DIR,
    nvfancontrol_conf: str = NVFANCONTROL_CONF,
    mem_sleep_path: str | None = None,
    devfreq_dir: str | None = None,
    pid: int | None = None,
    drop_runner: DropCachesRunner | None = None,
) -> tuple[ProviderRegistry, ControlService]:
    registry = ProviderRegistry([CapsStub("stub-jtop", caps)])
    if drop_runner is None:
        # Hermetic default: the sudo rung through the fake executor (never the
        # real euid/PATH of the CI machine); FakeExecutor's rc-0 default acks.
        drop_runner = DropCachesRunner(
            executor,
            euid=lambda: 1000,
            which=lambda _name: SUDO_BIN,
            drop_path=str(config.state_dir / "unused-drop"),
        )
    service = ControlService(
        registry,
        config.state_dir,
        executor=executor,
        hwmon_dir=hwmon_dir,
        thermal_dir=thermal_dir,
        nvfancontrol_conf=nvfancontrol_conf,
        mem_sleep_path=mem_sleep_path
        if mem_sleep_path is not None
        else str(config.state_dir / "absent-mem-sleep"),
        devfreq_dir=devfreq_dir
        if devfreq_dir is not None
        else str(config.state_dir / "absent-devfreq"),
        pid=pid,
        drop_runner=drop_runner,
    )
    return registry, service


def build_gpu_devfreq_tree(tmp_path: Path, nodes: dict[str, list[int]]) -> str:
    """``devfreq_dir`` fixture: node names -> MHz steps, files in raw Hz scale."""
    devfreq = tmp_path / "devfreq"
    for name, steps in nodes.items():
        node = devfreq / name
        node.mkdir(parents=True)
        (node / "available_frequencies").write_text(
            " ".join(str(step * 1_000_000) for step in steps) + "\n", encoding="ascii"
        )
    return str(devfreq)


@asynccontextmanager
async def control_client(
    config: AgentConfig, token: str, registry: ProviderRegistry, control: ControlService
) -> AsyncIterator[AppClient]:
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry, control=control)
    async with TestClient(TestServer(app)) as client:
        yield client


async def api_post(
    client: AppClient,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: object = None,
    data: bytes | None = None,
) -> ClientResponse:
    return await client.session.post(
        client.make_url(path), headers=headers, json=json_body, data=data
    )


# --------------------------------------------------------------------------
# Ack envelope + gating matrix
# --------------------------------------------------------------------------


async def test_nvpmodel_ack_envelope_and_amber_flag(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client,
            f"{CONTROL}/nvpmodel",
            headers={**auth_headers, REQUEST_ID_HEADER: "req-amber"},
            json_body={"id": 1},
        )
        assert response.status == 202
        assert response.headers[REQUEST_ID_HEADER] == "req-amber"
        body = await response.json()

    assert body["accepted"] is True
    assert body["control"] == "nvpmodel"
    assert body["request_id"] == "req-amber"
    assert len(body["journal_id"]) == 32
    assert body["requires_reboot"] is True  # amber flag propagated
    assert body["id"] == 1 and body["name"] == "POWER_MODE_15W"
    nvpmodel_calls = [c for c, _, _ in executor.calls if NVPMODEL_BIN in c]
    assert nvpmodel_calls == [[SUDO_BIN, "-n", NVPMODEL_BIN, "-m", "1"]]


@pytest.mark.parametrize(
    ("caps", "control", "body"),
    [
        (SPARK_CAPS, "nvpmodel", {"id": 0}),
        (SPARK_CAPS, "jetson_clocks", {"enabled": True}),
        (SPARK_CAPS, "fan", {"mode": "speed", "value": 50}),
        (SPARK_CAPS, "gpu_clock", {"mhz": 2200}),
        (UNKNOWN_CAPS, "nvpmodel", {"id": 0}),
        (UNKNOWN_CAPS, "jetson_clocks", {"enabled": True}),
        (UNKNOWN_CAPS, "fan", {"mode": "speed", "value": 50}),
        (UNKNOWN_CAPS, "gpu_clock", {"mhz": 2200}),
    ],
)
async def test_gated_controls_answer_403_problem_json(
    config: AgentConfig,
    token: str,
    auth_headers: dict[str, str],
    caps: dict[str, Any],
    control: str,
    body: dict[str, Any],
) -> None:
    """Spark/unknown boards: L4T-only families are gated."""
    executor = FakeExecutor()
    registry, service = build_service(config, caps, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client, f"{CONTROL}/{control}", headers=auth_headers, json_body=body
        )
        assert response.status == 403
        assert response.content_type == "application/problem+json"
        problem = await response.json()
        assert problem["code"] == "capability_not_supported"
        assert problem["retryable"] is False
    assert executor.calls == []  # nothing privileged was even attempted


async def test_orin_board_serves_all_five_controls(
    config: AgentConfig, token: str, auth_headers: dict[str, str], tmp_path: Path
) -> None:
    hwmon = tmp_path / "hwmon"
    node = hwmon / "hwmon0"
    node.mkdir(parents=True)
    (node / "pwm1").write_text("0", encoding="ascii")
    thermal = tmp_path / "thermal"
    thermal.mkdir()
    conf = tmp_path / "nvfancontrol.conf"
    conf.write_text("FAN_PROFILE quiet {\n}\nFAN_DEFAULT_PROFILE quiet\n", encoding="ascii")

    executor = FakeExecutor()
    registry, service = build_service(
        config,
        ORIN_CAPS,
        executor,
        hwmon_dir=str(hwmon),
        thermal_dir=str(thermal),
        nvfancontrol_conf=str(conf),
        mem_sleep_path=str(tmp_path / "absent"),
    )
    requests: list[tuple[str, dict[str, Any]]] = [
        ("nvpmodel", {"id": 0}),
        ("jetson_clocks", {"enabled": True}),
        ("fan", {"mode": "speed", "value": 50}),
        ("power", {"action": "poweroff"}),
        ("drop_caches", {}),
    ]
    async with control_client(config, token, registry, service) as client:
        for name, body in requests:
            response = await api_post(
                client, f"{CONTROL}/{name}", headers=auth_headers, json_body=body
            )
            assert response.status == 202, name
            payload = await response.json()
            assert payload["accepted"] is True and payload["control"] == name


# --------------------------------------------------------------------------
# Idempotency (X-Request-Id, 10 s dedupe)
# --------------------------------------------------------------------------


async def test_idempotent_replay_returns_original_result(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_CAPS, executor)
    headers = {**auth_headers, REQUEST_ID_HEADER: "dup-1"}
    async with control_client(config, token, registry, service) as client:
        first = await api_post(client, f"{CONTROL}/drop_caches", headers=headers)
        assert first.status == 202
        first_body = await first.json()
        second = await api_post(client, f"{CONTROL}/drop_caches", headers=headers)
        assert second.status == 202
        assert await second.json() == first_body  # replay, journal id included
        other = await api_post(
            client,
            f"{CONTROL}/drop_caches",
            headers={**auth_headers, REQUEST_ID_HEADER: "dup-2"},
        )
        assert await other.json() != first_body

    drop_calls = [c for c in executor.commands() if DROP_CACHES_HELPER in c]
    assert len(drop_calls) == 2  # dup-1 executed once, dup-2 fresh


async def test_requests_without_id_header_always_execute(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        for _ in range(2):
            response = await api_post(client, f"{CONTROL}/drop_caches", headers=auth_headers)
            assert response.status == 202
    drop_calls = [c for c in executor.commands() if DROP_CACHES_HELPER in c]
    assert len(drop_calls) == 2  # generated ids never dedupe


# --------------------------------------------------------------------------
# drop_caches ladder over HTTP: typed 503 problem+json (S2)
# --------------------------------------------------------------------------


async def test_drop_caches_unavailable_answers_typed_503(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    """No mechanism (sudo auth denied) -> 503 drop_caches_unavailable, never a
    generic exec_unavailable; the problem+json carries the install hint."""

    async def handler(command: list[str]) -> ExecResult:
        if DROP_CACHES_HELPER in command:
            return ExecResult(1, stderr="sudo: a password is required\n")
        return ExecResult(0)

    executor = FakeExecutor(handler)
    registry, service = build_service(config, SPARK_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(client, f"{CONTROL}/drop_caches", headers=auth_headers)
        assert response.status == 503
        assert response.content_type == "application/problem+json"
        body = await response.json()
        assert body["code"] == "drop_caches_unavailable"
        assert body["retryable"] is False
        assert "sudoers" in body["message"]


# --------------------------------------------------------------------------
# Concurrency: 409 state_conflict
# --------------------------------------------------------------------------


async def test_transition_in_progress_answers_409(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    """409 while the first transition holds the family lock (B10: deterministic).

    The second POST is sent only after the first executor call has entered —
    the lock is still held (``release`` unset) — so the second request's
    arrival is explicit and its outcome cannot race the release.
    """
    entered = asyncio.Event()
    release = asyncio.Event()

    async def handler(command: list[str]) -> ExecResult:
        if NVPMODEL_BIN in command:
            entered.set()
            await release.wait()
        return ExecResult(0)

    executor = FakeExecutor(handler)
    registry, service = build_service(config, ORIN_CAPS, executor)
    async with control_client(config, token, registry, service) as client:

        async def post(mode_id: int) -> ClientResponse:
            return await api_post(
                client, f"{CONTROL}/nvpmodel", headers=auth_headers, json_body={"id": mode_id}
            )

        first = asyncio.create_task(post(0))
        await entered.wait()  # first transition holds the lock inside the executor
        second = await post(1)  # arrives while the lock is held -> 409
        problem = await second.json()
        release.set()
        first_response = await first

    assert first_response.status == 202
    assert second.status == 409
    assert problem["code"] == "state_conflict"
    assert problem["retryable"] is True


# --------------------------------------------------------------------------
# Power + polkit degradation + suspend gate
# --------------------------------------------------------------------------


async def test_power_ack_with_journal_id(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    executor = FakeExecutor()
    registry, service = build_service(config, SPARK_CAPS, executor, pid=99)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client, f"{CONTROL}/power", headers=auth_headers, json_body={"action": "poweroff"}
        )
        assert response.status == 202
        body = await response.json()
        assert body["action"] == "poweroff" and body["journal_id"]

    assert executor.commands() == [
        [PKCHECK_BIN, "--action-id", "org.freedesktop.login1.power-off", "--process", "99"],
        [SYSTEMCTL_BIN, "poweroff"],
    ]


async def test_polkit_absent_degrades_to_503(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    """No pkcheck binary (polkit absent) => clean 503, systemctl never runs."""

    async def handler(command: list[str]) -> ExecResult:
        if command[0] == PKCHECK_BIN:
            raise ControlError(503, "exec_unavailable", "command unavailable: pkcheck")
        return ExecResult(0)

    executor = FakeExecutor(handler)
    registry, service = build_service(config, SPARK_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client, f"{CONTROL}/power", headers=auth_headers, json_body={"action": "reboot"}
        )
        assert response.status == 503
        problem = await response.json()
        assert problem["code"] == "exec_unavailable"
        assert problem["retryable"] is False
    assert not any(command[0] == SYSTEMCTL_BIN for command in executor.commands())


async def test_suspend_gated_on_mem_sleep_probe(
    config: AgentConfig, token: str, auth_headers: dict[str, str], tmp_path: Path
) -> None:
    mem_sleep = tmp_path / "mem_sleep"
    mem_sleep.write_text("[s2idle] deep\n", encoding="ascii")
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_CAPS, executor, mem_sleep_path=str(mem_sleep))
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client, f"{CONTROL}/power", headers=auth_headers, json_body={"action": "suspend"}
        )
        assert response.status == 202
        assert [SYSTEMCTL_BIN, "suspend"] in executor.commands()

        # unknown family: suspend is not even offered
        unknown_registry, unknown_service = build_service(
            config,
            UNKNOWN_CAPS,
            executor,
            mem_sleep_path=str(mem_sleep),
        )
    async with control_client(config, token, unknown_registry, unknown_service) as client:
        response = await api_post(
            client, f"{CONTROL}/power", headers=auth_headers, json_body={"action": "suspend"}
        )
        assert response.status == 403
        problem = await response.json()
        assert problem["code"] == "capability_not_supported"


# --------------------------------------------------------------------------
# drop_caches honesty note + jc bounce/persistence at HTTP level
# --------------------------------------------------------------------------


async def test_drop_caches_note_attr_and_no_body_required(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    async def handler(command: list[str]) -> ExecResult:
        if DROP_CACHES_HELPER in command:
            return ExecResult(0, stdout="8192\n")
        return ExecResult(0)

    executor = FakeExecutor(handler)
    registry, service = build_service(config, SPARK_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(client, f"{CONTROL}/drop_caches", headers=auth_headers)  # no body
        assert response.status == 202
        body = await response.json()

    assert body["reclaimed_kib"] == 8192
    assert "page cache" in str(body["note"]).lower()
    assert "not freed" in str(body["note"]).lower()


async def test_jc_bounce_exact_order_over_http(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    caps = {**ORIN_CAPS, "jetson_clocks": True}
    store = config.state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    executor = FakeExecutor()
    registry, service = build_service(config, caps, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client, f"{CONTROL}/nvpmodel", headers=auth_headers, json_body={"id": 0}
        )
        assert response.status == 202
        body = await response.json()

    assert body["jetson_clocks_bounced"] is True
    assert executor.commands() == [
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--restore", str(store)],
        [SUDO_BIN, "-n", NVPMODEL_BIN, "-m", "0"],
        [SUDO_BIN, "-n", JETSON_CLOCKS_BIN],
    ]


async def test_jc_boot_flag_written_to_persist_file(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client,
            f"{CONTROL}/jetson_clocks",
            headers=auth_headers,
            json_body={"enabled": True, "boot": True},
        )
        assert response.status == 202
        body = await response.json()

    assert body["boot"] is True
    assert body["applies_after_s"] == 60
    flag_path = config.state_dir / "jetson_clocks_boot.json"
    assert flag_path.is_file()
    assert json.loads(flag_path.read_text(encoding="utf-8"))["enabled"] is True


async def test_app_startup_applies_jc_boot_flag_once(config: AgentConfig, token: str) -> None:
    """The startup hook applies the persisted jc state via the control path.

    The app spawns ``ControlService.apply_jetson_clocks_boot`` at startup;
    with the flag enabled and the boot window passed, the stored state goes
    back on through the normal (fake-executed) control path.
    """
    caps = {**ORIN_CAPS, "jetson_clocks": True}
    executor = FakeExecutor()
    registry = ProviderRegistry([CapsStub("stub-jtop", caps)])
    store = config.state_dir / "l4t_dfs.conf"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("baseline\n", encoding="ascii")
    flag = config.state_dir / "jetson_clocks_boot.json"
    flag.write_text(json.dumps({"enabled": True, "applies_after_s": 0}), encoding="utf-8")
    service = ControlService(
        registry, config.state_dir, executor=executor, uptime_reader=lambda: 120.0
    )
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry, control=service)
    async with TestClient(TestServer(app)):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.0
        while "applied_uptime" not in flag.read_text(encoding="utf-8"):
            assert loop.time() < deadline, "the startup boot-apply never ran"
            await asyncio.sleep(0.02)
    assert [SUDO_BIN, "-n", JETSON_CLOCKS_BIN] in executor.commands()


# --------------------------------------------------------------------------
# gpu_clock at HTTP level: ack contract, 400s, stats serve key, boot wiring
# --------------------------------------------------------------------------


async def test_gpu_clock_ack_envelope_over_http(
    config: AgentConfig, token: str, auth_headers: dict[str, str], tmp_path: Path
) -> None:
    """202 ack with the pinned fields: requested_mhz / applied_mhz / mechanism."""
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_GPU_CLOCK_CAPS, executor, devfreq_dir=devfreq)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client,
            f"{CONTROL}/gpu_clock",
            headers={**auth_headers, REQUEST_ID_HEADER: "req-gc"},
            json_body={"mhz": 1100},
        )
        assert response.status == 202
        body = await response.json()

    assert body["accepted"] is True
    assert body["control"] == "gpu_clock"
    assert body["request_id"] == "req-gc"
    assert len(body["journal_id"]) == 32
    assert body["requested_mhz"] == 1100
    assert body["applied_mhz"] == 1020  # the realized step, not the request
    assert body["mechanism"] == "devfreq"
    assert "mode_limited" not in body  # the cap (1300) did not bind
    assert executor.calls[0][1] == "1020000000"


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({}, id="missing-mhz"),
        pytest.param({"mhz": "2200"}, id="string-mhz"),
        pytest.param({"mhz": True}, id="bool-mhz"),
        pytest.param({"mhz": 0}, id="zero-mhz"),
    ],
)
async def test_gpu_clock_bad_payloads_answer_400(
    config: AgentConfig,
    token: str,
    auth_headers: dict[str, str],
    payload: dict[str, Any],
) -> None:
    executor = FakeExecutor()
    registry, service = build_service(config, SPARK_GPU_CLOCK_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client, f"{CONTROL}/gpu_clock", headers=auth_headers, json_body=payload
        )
        assert response.status == 400
        problem = await response.json()
        assert problem["code"] == "bad_request"
    assert executor.calls == []


async def test_status_stats_serves_gpu_clock_mhz(
    config: AgentConfig,
    token: str,
    auth_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pending-confirm read-back: ``stats.gpu_clock_mhz`` rides the status
    payload — int ceiling once applied, null when the GPU stands at its
    default (never an absent key: the integration distinguishes null from
    unknown)."""
    uptime_file = tmp_path / "uptime"
    uptime_file.write_text("100.0 0.0\n", encoding="ascii")
    monkeypatch.setattr("jolt_agent.control.BOOT_UPTIME_PATH", str(uptime_file))
    state = config.state_dir / "gpu_clock.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    # ``applied_uptime`` in the past: the startup boot hook takes its
    # same-boot skip — the served value must never race a background apply.
    state.write_text(
        json.dumps(
            {
                "mhz": 2200,
                "applied_mhz": 2200,
                "default_mhz": 2418,
                "applied_uptime": 1.0,
                "updated": "2026-12-18T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    executor = FakeExecutor()
    registry, service = build_service(config, SPARK_GPU_CLOCK_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await client.session.get(
            client.make_url("/api/v1/status?sections=stats"), headers=auth_headers
        )
        assert response.status == 200
        body = await response.json()
        assert body["sections"]["stats"]["gpu_clock_mhz"] == 2200

        state.unlink()  # the ceiling removed: the served value follows
        response = await client.session.get(
            client.make_url("/api/v1/status?sections=stats"), headers=auth_headers
        )
        body = await response.json()
        assert body["sections"]["stats"]["gpu_clock_mhz"] is None


async def test_app_startup_applies_gpu_clock_ceiling(
    config: AgentConfig, token: str, tmp_path: Path
) -> None:
    """The startup hook re-applies the persisted ceiling via the control path.

    The app spawns ``ControlService.apply_gpu_clock_boot`` alongside the jc
    boot task; with a persisted integer ceiling the cap goes back on through
    the normal (fake-executed) control path and stamps the boot.
    """
    devfreq = build_gpu_devfreq_tree(tmp_path, {"170000000.gpu": [306, 918, 1020, 1122, 1300]})
    executor = FakeExecutor()
    registry = ProviderRegistry([CapsStub("stub-jtop", ORIN_GPU_CLOCK_CAPS)])
    state = config.state_dir / "gpu_clock.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"mhz": 1020, "applied_mhz": 1020}), encoding="utf-8")
    service = ControlService(
        registry,
        config.state_dir,
        executor=executor,
        devfreq_dir=devfreq,
        uptime_reader=lambda: 120.0,
    )
    write_token_file(config.state_dir, token)
    app = create_app(config, registry=registry, control=service)
    async with TestClient(TestServer(app)):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.0
        while "applied_uptime" not in state.read_text(encoding="utf-8"):
            assert loop.time() < deadline, "the startup boot-apply never ran"
            await asyncio.sleep(0.02)
    assert [
        SUDO_BIN,
        "-n",
        "/usr/bin/tee",
        f"{devfreq}/170000000.gpu/max_freq",
    ] in executor.commands()
    # the pre-v2 state (no default_mhz) was migrated through the advert:
    # the law now carries the probed mode default.
    assert json.loads(state.read_text(encoding="utf-8"))["default_mhz"] == 1300


# --------------------------------------------------------------------------
# Envelope hygiene: auth, unknown control, malformed bodies
# --------------------------------------------------------------------------


async def test_control_requires_bearer_token(config: AgentConfig, token: str) -> None:
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client,
            f"{CONTROL}/power",
            json_body={"action": "poweroff"},  # no auth header
        )
        assert response.status == 401
        problem = await response.json()
        assert problem["code"] == "unauthorized"
    assert executor.calls == []


async def test_unknown_control_name_is_404(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    executor = FakeExecutor()
    registry, service = build_service(config, UNKNOWN_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(client, f"{CONTROL}/nope", headers=auth_headers, json_body={})
        assert response.status == 404
        problem = await response.json()
        assert problem["code"] == "not_found"


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"id": "not-an-int"}, id="nvpmodel-string-id"),
        pytest.param({"enabled": "yes"}, id="jc-string-enabled"),
        pytest.param({"mode": "speed", "value": 150}, id="fan-out-of-range"),
        pytest.param({"action": "hibernate"}, id="power-unknown-action"),
        pytest.param({}, id="power-missing-action"),
    ],
)
async def test_bad_payloads_answer_400_bad_request(
    config: AgentConfig, token: str, auth_headers: dict[str, str], payload: dict[str, Any]
) -> None:
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        for control in ("nvpmodel", "jetson_clocks", "fan", "power"):
            response = await api_post(
                client, f"{CONTROL}/{control}", headers=auth_headers, json_body=payload
            )
            assert response.status == 400, (control, payload)
            problem = await response.json()
            assert problem["code"] == "bad_request"


async def test_malformed_json_body_is_400(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await api_post(
            client, f"{CONTROL}/nvpmodel", headers=auth_headers, data=b"{not-json"
        )
        assert response.status == 400
        assert (await response.json())["code"] == "bad_request"

        response = await api_post(
            client, f"{CONTROL}/nvpmodel", headers=auth_headers, data=b"[1, 2]"
        )
        assert response.status == 400


async def test_jetson_clocks_boot_state_read_back(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    """GET /api/v1/control/jetson_clocks — the persisted boot flag (item 4).

    The integration seeds the on-boot switch from this read-back at setup;
    a control POST carrying the boot flag updates what the route serves.
    """
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        response = await client.session.get(
            client.make_url(f"{CONTROL}/jetson_clocks"), headers=auth_headers
        )
        assert response.status == 200
        body = await response.json()
        assert body == {"boot": False, "applies_after_s": 60}

        response = await api_post(
            client,
            f"{CONTROL}/jetson_clocks",
            headers=auth_headers,
            json_body={"enabled": True, "boot": True},
        )
        assert response.status == 202
        assert (await response.json())["boot"] is True

        response = await client.session.get(
            client.make_url(f"{CONTROL}/jetson_clocks"), headers=auth_headers
        )
        assert response.status == 200
        assert (await response.json())["boot"] is True


async def test_control_state_read_back_is_jetson_clocks_only(
    config: AgentConfig, token: str, auth_headers: dict[str, str]
) -> None:
    """Other families have no persisted control state — clean 404s."""
    executor = FakeExecutor()
    registry, service = build_service(config, ORIN_CAPS, executor)
    async with control_client(config, token, registry, service) as client:
        for name in ("nvpmodel", "fan", "power", "nope"):
            response = await client.session.get(
                client.make_url(f"{CONTROL}/{name}"), headers=auth_headers
            )
            assert response.status == 404, name
            problem = await response.json()
            assert problem["code"] == "not_found"
