# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""mDNS advertisement — TXT schema, avahi file, zeroconf fallback, watchdog."""

from __future__ import annotations

import asyncio
import os
import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from jolt_agent import mdns
from jolt_agent.binaries import SUDO_BIN, SYSTEMCTL_BIN

DEVICE_ID = "abcdef1234567890"


@pytest.fixture(autouse=True)
def _fresh_health(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate the module-level health dict between tests."""
    monkeypatch.setattr(mdns, "_health", {"backend": None, "enabled": False, "detail": ""})


def _parse_body(content: str) -> ET.Element:
    return ET.fromstring(content[content.index("<service-group>") :])


# ---------------------------------------------------------------- TXT builder


def test_txt_records_schema() -> None:
    records = mdns.build_txt_records(
        device_id=DEVICE_ID, api_port=8720, board="NVIDIA Jetson Orin devkit", fw="0.1.0"
    )
    assert records[0] == f"id={DEVICE_ID}"
    assert records[1] == "v=1"
    assert records[2] == "api=8720"
    assert records[3] == "board=NVIDIA Jetson Orin devkit"
    assert records[4] == "fw=0.1.0"
    assert records[5] == "auth=token"
    total = sum(1 + len(record.encode("utf-8")) for record in records)
    assert total <= mdns.TXT_MAX_BYTES
    assert not any(record.startswith("tk=") for record in records)  # token optional


def test_txt_token_record_discovery_confirmation() -> None:
    """tk= rides the announcement when the token resolves — discovery confirmation."""
    token = "test-token-not-real-000"
    records = mdns.build_txt_records(
        device_id=DEVICE_ID,
        api_port=8720,
        board="NVIDIA Jetson Orin devkit",
        fw="0.1.0",
        token=token,
    )
    assert f"tk={token}" in records
    total = sum(1 + len(record.encode("utf-8")) for record in records)
    assert total <= mdns.TXT_MAX_BYTES
    # BYO token with = padding survives sanitization, parser-safe.
    padded = mdns.build_txt_records(
        device_id=DEVICE_ID,
        api_port=8720,
        board="b",
        fw="0.1.0",
        token="abc=  def",
    )
    assert "tk=abcdef" in padded
    # The avahi XML carries the same record.
    xml = mdns.render_avahi_service(
        device_id=DEVICE_ID,
        api_port=8720,
        board="b",
        fw="0.1.0",
        token=token,
    )
    assert "&lt;none&gt;" not in xml and f"tk={token}" in xml


def test_txt_truncates_huge_board_to_budget() -> None:
    records = mdns.build_txt_records(device_id="d" * 64, api_port=8720, board="B" * 500, fw="0.1.0")
    total = sum(1 + len(record.encode("utf-8")) for record in records)
    assert total <= mdns.TXT_MAX_BYTES
    assert records[3].startswith("board=BBB")
    assert len(records[3]) < 500


def test_txt_long_token_fits_or_is_dropped_within_budget(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A long token must never push TXT records past the 200 B / 255 B limits."""
    caplog.set_level("WARNING", logger="jolt_agent.mdns")
    # Fits alongside the pairing-critical records with board/fw truncated.
    token = "k" * 100
    records = mdns.build_txt_records(
        device_id=DEVICE_ID, api_port=8720, board="B" * 500, fw="0.1.0", token=token
    )
    total = sum(1 + len(record.encode("utf-8")) for record in records)
    assert total <= mdns.TXT_MAX_BYTES
    assert all(len(record.encode("utf-8")) <= mdns.TXT_MAX_RECORD_BYTES for record in records)
    assert f"tk={token}" in records

    # Too long to fit: dropped with a warning, board/fw remain present.
    caplog.clear()
    records = mdns.build_txt_records(
        device_id=DEVICE_ID,
        api_port=8720,
        board="NVIDIA Jetson Orin devkit",
        fw="0.1.0",
        token="t" * 400,
    )
    total = sum(1 + len(record.encode("utf-8")) for record in records)
    assert total <= mdns.TXT_MAX_BYTES
    assert all(len(record.encode("utf-8")) <= mdns.TXT_MAX_RECORD_BYTES for record in records)
    assert not any(record.startswith("tk=") for record in records)
    assert "dropping tk" in caplog.text
    properties = mdns.txt_properties(records)
    assert properties["board"] == "NVIDIA Jetson Orin devkit"
    assert properties["fw"] == "0.1.0"


def test_txt_token_respects_per_record_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Even with a larger aggregate budget, a >255 B TK record is rejected."""
    monkeypatch.setattr(mdns, "TXT_MAX_BYTES", 1000)
    caplog.set_level("WARNING", logger="jolt_agent.mdns")
    records = mdns.build_txt_records(
        device_id=DEVICE_ID, api_port=8720, board="b", fw="0.1.0", token="t" * 300
    )
    assert not any(record.startswith("tk=") for record in records)
    assert "dropping tk" in caplog.text


@pytest.mark.parametrize("board", ["é" * 200, "板" * 100, "Jetson Orin é板 mix"])
def test_txt_truncates_multibyte_board_bytewise(board: str) -> None:
    """The budget is counted in UTF-8 BYTES — truncation must be too.

    A char slice would encode past the budget and trip the builder assert,
    which ``MdnsAdvertiser.start``'s blanket guard converts into mDNS
    entirely disabled on a legitimate non-ASCII board model.
    """
    records = mdns.build_txt_records(device_id=DEVICE_ID, api_port=8720, board=board, fw="0.1.0")
    total = sum(1 + len(record.encode("utf-8")) for record in records)
    assert total <= mdns.TXT_MAX_BYTES
    board_value = mdns.txt_properties(records)["board"]
    assert "\ufffd" not in board_value  # decode-clean: no replacement chars
    assert board_value  # a real truncation kept content (budget > 0 here)


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(
    "board",
    ["NVIDIA Jetson Orin devkit", "é" * 200, "板" * 100, "Jetson Orin é板 mix"],
)
def test_txt_board_parity_with_installer(board: str) -> None:
    """The installer's ``txt_fit_board`` and the agent's ``build_txt_records``
    must fit the SAME board to the SAME string: the rendered
    avahi files stay byte-identical, so the agent's re-render over the
    installer's file is an idempotent overwrite — for multibyte boards too.
    """
    install_sh = Path(__file__).resolve().parents[1] / "install.sh"
    fw = "0.1.0"
    # source the REAL installer (its BASH_SOURCE guard keeps main off the
    # sourced path) and call the production helper — not a test copy.
    proc = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1" && txt_fit_board "$2" "$3" "$4" "$5"',
            "bash",
            str(install_sh),
            board,
            DEVICE_ID,
            "8720",
            fw,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    fitted = proc.stdout.rstrip("\n")
    records = mdns.build_txt_records(device_id=DEVICE_ID, api_port=8720, board=board, fw=fw)
    assert next(record for record in records if record.startswith("board=")) == f"board={fitted}"
    total = sum(1 + len(record.encode("utf-8")) for record in records)
    assert total <= mdns.TXT_MAX_BYTES


def test_sanitize_txt_value_strips_equals_and_control() -> None:
    assert mdns.sanitize_txt_value("a=b\x00c\td") == "a bcd"
    assert mdns.sanitize_txt_value("plain board") == "plain board"


def test_txt_properties_roundtrip() -> None:
    records = mdns.build_txt_records(device_id="id1", api_port=8720, board="b", fw="1")
    assert mdns.txt_properties(records) == {
        "id": "id1",
        "v": "1",
        "api": "8720",
        "board": "b",
        "fw": "1",
        "auth": "token",
    }


def test_instance_name_suffix() -> None:
    assert mdns.short_id(DEVICE_ID) == "abcdef12"
    assert mdns.instance_name(DEVICE_ID, hostname="jetson") == "jetson-abcdef12"


# ---------------------------------------------------------------- avahi file


def test_avahi_xml_wellformed_and_deterministic() -> None:
    content = mdns.render_avahi_service(
        device_id=DEVICE_ID, api_port=8720, board="Jetson Orin", fw="0.1.0"
    )
    assert content.startswith("<?xml version=")
    assert '<!DOCTYPE service-group SYSTEM "avahi-service.dtd">' in content
    root = _parse_body(content)
    assert root.tag == "service-group"
    name = root.find("name")
    assert name is not None
    assert name.get("replace-wildcards") == "yes"
    assert name.text == "%h-abcdef12"
    service = root.find("service")
    assert service is not None
    assert service.findtext("type") == "_jolt._tcp"
    assert service.findtext("port") == "8720"
    txt = [element.text for element in service.findall("txt-record")]
    assert txt[0] == f"id={DEVICE_ID}"
    assert txt[-1] == "auth=token"
    # Same inputs render byte-identical ⇒ idempotent overwrite of the installer file.
    again = mdns.render_avahi_service(
        device_id=DEVICE_ID, api_port=8720, board="Jetson Orin", fw="0.1.0"
    )
    assert again == content


def test_avahi_xml_escapes_board() -> None:
    content = mdns.render_avahi_service(
        device_id="aaaa1111", api_port=8720, board="A&B<C>", fw="0.1.0"
    )
    assert "A&amp;B&lt;C&gt;" in content
    _parse_body(content)  # still well-formed


def test_avahi_xml_escapes_quotes() -> None:
    board = "A&B<C>\"D'E"
    content = mdns.render_avahi_service(
        device_id="aaaa1111", api_port=8720, board=board, fw="0.1.0"
    )
    assert "A&amp;B&lt;C&gt;&quot;D&apos;E" in content
    root = _parse_body(content)
    txt = [element.text for element in root.findall("service/txt-record")]
    assert f"board={board}" in txt


def test_write_avahi_service_file_mode_and_idempotence(tmp_path: Path) -> None:
    target = tmp_path / "services" / "jolt.service"
    content = mdns.render_avahi_service(device_id=DEVICE_ID, api_port=8720, board="b", fw="0.1.0")
    assert mdns.write_avahi_service_file(target, content) is True
    assert target.read_text(encoding="utf-8") == content
    assert target.stat().st_mode & 0o777 == 0o644
    # Identical content is not rewritten (preserves mtime, avoids avahi
    # inotify churn during agent restarts).
    os.utime(target, (1, 1))
    assert mdns.write_avahi_service_file(target, content) is True
    assert target.stat().st_mtime == 1
    # A loose mode on an identical file is repaired in place.
    target.chmod(0o600)
    assert mdns.write_avahi_service_file(target, content) is True
    assert target.stat().st_mode & 0o777 == 0o644


def test_read_board_name_uses_first_readable_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "model"
    model.write_text("NVIDIA Jetson Orin\x00\n", encoding="utf-8")
    monkeypatch.setattr(mdns, "BOARD_PATHS", (str(model), str(tmp_path / "missing")))
    assert mdns.read_board_name() == "NVIDIA Jetson Orin"


def test_read_board_name_unknown_when_nothing_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mdns, "BOARD_PATHS", (str(tmp_path / "a"), str(tmp_path / "b")))
    assert mdns.read_board_name() == "unknown"


# ---------------------------------------------------------------- advertiser


async def test_avahi_backend_writes_file_and_reloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrote: list[tuple[Path, str]] = []
    reloads: list[int] = []

    def fake_write(path: Path, content: str) -> bool:
        wrote.append((path, content))
        return True

    async def fake_reload() -> bool:
        reloads.append(1)
        return True

    monkeypatch.setattr(mdns, "avahi_binary_present", lambda: True)
    monkeypatch.setattr(mdns, "write_avahi_service_file", fake_write)
    monkeypatch.setattr(mdns, "reload_avahi", fake_reload)

    async def active() -> bool:
        return True

    monkeypatch.setattr(mdns, "avahi_active", active)

    advertiser = mdns.MdnsAdvertiser(
        device_id=DEVICE_ID,
        api_port=8720,
        board="Jetson Orin",
        fw="0.1.0",
        avahi_file=tmp_path / "jolt.service",
        watchdog_interval=0.01,
    )
    await advertiser.start()
    assert wrote and wrote[0][0] == tmp_path / "jolt.service"
    assert wrote[0][1].startswith("<?xml version=")
    assert reloads == [1]
    health = mdns.mdns_health()
    assert health["backend"] == "avahi"
    assert health["enabled"] is True
    await advertiser.stop()
    assert mdns.mdns_health()["enabled"] is False


async def test_avahi_inactive_still_writes_file_and_flags_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_write(path: Path, content: str) -> bool:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return True

    async def inactive() -> bool:
        return False

    async def no_reload() -> bool:
        return True

    monkeypatch.setattr(mdns, "avahi_binary_present", lambda: True)
    monkeypatch.setattr(mdns, "write_avahi_service_file", fake_write)
    monkeypatch.setattr(mdns, "reload_avahi", no_reload)
    monkeypatch.setattr(mdns, "avahi_active", inactive)

    advertiser = mdns.MdnsAdvertiser(device_id=DEVICE_ID, avahi_file=tmp_path / "jolt.service")
    await advertiser.start()
    health = mdns.mdns_health()
    assert health["backend"] == "avahi"
    assert health["enabled"] is False
    assert "not active" in health["detail"]
    assert (tmp_path / "jolt.service").is_file()  # file published on next avahi start
    await advertiser.stop()


async def test_watchdog_flags_inactive_avahi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    state = {"active": True}
    caplog.set_level("WARNING", logger="jolt_agent.mdns")

    async def active() -> bool:
        return state["active"]

    async def no_reload() -> bool:
        return True

    writes: list[tuple[Path, str]] = []

    def fake_write(path: Path, content: str) -> bool:
        writes.append((path, content))
        return True

    monkeypatch.setattr(mdns, "avahi_binary_present", lambda: True)
    monkeypatch.setattr(mdns, "write_avahi_service_file", fake_write)
    monkeypatch.setattr(mdns, "reload_avahi", no_reload)
    monkeypatch.setattr(mdns, "avahi_active", active)

    advertiser = mdns.MdnsAdvertiser(
        device_id=DEVICE_ID,
        avahi_file=tmp_path / "jolt.service",
        watchdog_interval=0.01,
    )
    await advertiser.start()
    assert mdns.mdns_health()["enabled"] is True

    state["active"] = False
    for _ in range(200):
        await asyncio.sleep(0.01)
        if not mdns.mdns_health()["enabled"]:
            break
    health = mdns.mdns_health()
    assert health["enabled"] is False
    assert health["detail"] == "avahi-daemon inactive"
    assert "avahi-daemon inactive" in caplog.text
    await advertiser.stop()


async def test_watchdog_recovers_after_late_avahi_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watchdog starts UNCONDITIONALLY — an
    avahi that was down at agent start must not pin the health flag negative
    after avahi recovers, until a restart."""
    state = {"active": False}

    async def active() -> bool:
        return state["active"]

    async def no_reload() -> bool:
        return True

    def fake_write(path: Path, content: str) -> bool:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return True

    monkeypatch.setattr(mdns, "avahi_binary_present", lambda: True)
    monkeypatch.setattr(mdns, "write_avahi_service_file", fake_write)
    monkeypatch.setattr(mdns, "reload_avahi", no_reload)
    monkeypatch.setattr(mdns, "avahi_active", active)

    advertiser = mdns.MdnsAdvertiser(
        device_id=DEVICE_ID,
        avahi_file=tmp_path / "jolt.service",
        watchdog_interval=0.01,
    )
    await advertiser.start()
    assert mdns.mdns_health()["enabled"] is False  # avahi down at start

    state["active"] = True  # avahi recovers — no agent restart involved
    for _ in range(200):
        await asyncio.sleep(0.01)
        if mdns.mdns_health()["enabled"]:
            break
    health = mdns.mdns_health()
    assert health["enabled"] is True
    assert health["detail"] == ""
    await advertiser.stop()


async def test_zeroconf_missing_disables_mdns_never_crashes(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("WARNING", logger="jolt_agent.mdns")
    monkeypatch.setattr(mdns, "_import_zeroconf", lambda: None)
    monkeypatch.setattr(mdns, "avahi_binary_present", lambda: False)

    advertiser = mdns.MdnsAdvertiser(device_id=DEVICE_ID)
    await advertiser.start()
    health = mdns.mdns_health()
    assert health["enabled"] is False
    assert "zeroconf" in health["detail"]
    assert "mDNS disabled" in caplog.text
    await advertiser.stop()  # stop on a disabled backend is safe


async def test_zeroconf_fallback_registration_and_clean_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, calls = _fake_zeroconf_module()
    monkeypatch.setattr(mdns, "_import_zeroconf", lambda: module)
    monkeypatch.setattr(mdns, "avahi_binary_present", lambda: False)
    monkeypatch.setattr(mdns, "default_route_ip", lambda: "192.168.1.50")
    monkeypatch.setattr(mdns, "lan_interfaces", lambda: ["eth0"])

    advertiser = mdns.MdnsAdvertiser(
        device_id=DEVICE_ID,
        api_port=8720,
        board="Jetson Orin",
        fw="0.1.0",
        hostname="jetson",
    )
    await advertiser.start()
    assert mdns.mdns_health()["backend"] == "zeroconf"
    assert mdns.mdns_health()["enabled"] is True

    init = next(call for call in calls if call[0] == "init")
    assert init[1] == {"interfaces": ["eth0"]}
    info_call = next(call for call in calls if call[0] == "info")
    assert info_call[2] == "jetson-abcdef12._jolt._tcp.local."
    properties = info_call[3]["properties"]
    assert properties["id"] == DEVICE_ID
    assert properties["v"] == "1"
    assert properties["api"] == "8720"
    assert properties["auth"] == "token"
    assert info_call[3]["port"] == 8720
    register = next(call for call in calls if call[0] == "register")
    assert register == ("register", "jetson-abcdef12._jolt._tcp.local.", True)

    await advertiser.stop()
    assert ("unregister", "jetson-abcdef12._jolt._tcp.local.") in calls
    assert ("close",) in calls
    assert mdns.mdns_health()["enabled"] is False


async def test_zeroconf_no_default_route_disables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, _calls = _fake_zeroconf_module()
    monkeypatch.setattr(mdns, "_import_zeroconf", lambda: module)
    monkeypatch.setattr(mdns, "avahi_binary_present", lambda: False)
    monkeypatch.setattr(mdns, "default_route_ip", lambda: None)

    advertiser = mdns.MdnsAdvertiser(device_id=DEVICE_ID)
    await advertiser.start()
    health = mdns.mdns_health()
    assert health["enabled"] is False
    assert "default-route" in health["detail"]
    await advertiser.stop()


async def test_start_never_raises_on_internal_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom() -> bool:
        raise RuntimeError("no avahi check available")

    monkeypatch.setattr(mdns, "avahi_binary_present", boom)
    advertiser = mdns.MdnsAdvertiser(device_id=DEVICE_ID)
    await advertiser.start()
    health = mdns.mdns_health()
    assert health["enabled"] is False
    assert health["detail"] == "startup failed"
    await advertiser.stop()


def test_lan_interfaces_is_a_list_of_strings() -> None:
    interfaces = mdns.lan_interfaces()
    assert isinstance(interfaces, list)
    assert all(isinstance(name, str) for name in interfaces)
    assert "lo" not in interfaces


def test_lan_interfaces_ioctl_uses_full_ifreq_buffer(monkeypatch: pytest.MonkeyPatch) -> None:
    """64-bit struct ifreq is 40 bytes; the ioctl buffer must be at least that."""
    buffers: list[bytearray] = []
    requests: list[int] = []

    class _FakeSocket:
        def fileno(self) -> int:
            return 42

        def close(self) -> None:
            pass

    class _FakeSocketModule:
        AF_INET = 2
        SOCK_DGRAM = 2

        def socket(self, *_args: object, **_kwargs: object) -> _FakeSocket:
            return _FakeSocket()

        def if_nameindex(self) -> list[tuple[int, str]]:
            return [(1, "lo"), (2, "eth0")]

    def fake_ioctl(_fd: int, request: int, arg: bytearray) -> int:
        requests.append(request)
        buffers.append(arg)
        if request == mdns._SIOCGIFFLAGS:
            struct.pack_into("H", arg, 16, mdns._IFF_UP)
        return 0

    monkeypatch.setattr(mdns, "socket", _FakeSocketModule())
    monkeypatch.setattr(mdns, "fcntl", SimpleNamespace(ioctl=fake_ioctl))
    assert mdns.lan_interfaces() == ["eth0"]
    assert requests == [mdns._SIOCGIFFLAGS, mdns._SIOCGIFADDR]
    assert buffers
    assert all(len(buffer) >= 40 for buffer in buffers)
    assert all(len(buffer) == mdns._IFREQ_SIZE for buffer in buffers)


class _BlockingProcess:
    def __init__(self, *, immediate: int | None = None) -> None:
        self.returncode: int | None = immediate
        self.killed = False
        self._released = asyncio.Event()
        if immediate is not None:
            self._released.set()

    async def wait(self) -> int:
        if self.returncode is not None and not self._released.is_set():
            return self.returncode
        await self._released.wait()
        self.returncode = -9 if self.returncode is None else self.returncode
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self._released.set()


async def test_avahi_active_subprocess_timeout_returns_false(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("WARNING", logger="jolt_agent.mdns")
    monkeypatch.setattr(mdns, "AVAHI_TIMEOUT", 0.01)
    monkeypatch.setattr(mdns, "avahi_binary_present", lambda: True)
    proc = _BlockingProcess()

    async def fake_exec(*_args: object, **_kwargs: object) -> _BlockingProcess:
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    assert await mdns.avahi_active() is False
    assert proc.killed is True
    assert "timed out" in caplog.text


async def test_reload_avahi_timeout_falls_through_to_next_command(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("WARNING", logger="jolt_agent.mdns")
    monkeypatch.setattr(mdns, "AVAHI_TIMEOUT", 0.01)
    commands: list[tuple[object, ...]] = []
    processes = [
        _BlockingProcess(),
        _BlockingProcess(),
        _BlockingProcess(immediate=0),
    ]

    async def fake_exec(*args: object, **_kwargs: object) -> _BlockingProcess:
        commands.append(args)
        return processes[len(commands) - 1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    assert await mdns.reload_avahi() is True
    assert commands == [
        (SUDO_BIN, "-n", SYSTEMCTL_BIN, "reload", "avahi-daemon"),
        (SYSTEMCTL_BIN, "reload", "avahi-daemon"),
        ("killall", "-HUP", "avahi-daemon"),
    ]
    assert processes[0].killed is True
    assert processes[1].killed is True
    assert processes[2].killed is False
    assert "reload failed" not in caplog.text


async def test_avahi_reload_failure_flags_health_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def active() -> bool:
        return True

    async def failed_reload() -> bool:
        return False

    def fake_write(_path: Path, _content: str) -> bool:
        return True

    monkeypatch.setattr(mdns, "avahi_binary_present", lambda: True)
    monkeypatch.setattr(mdns, "write_avahi_service_file", fake_write)
    monkeypatch.setattr(mdns, "reload_avahi", failed_reload)
    monkeypatch.setattr(mdns, "avahi_active", active)
    advertiser = mdns.MdnsAdvertiser(device_id=DEVICE_ID, avahi_file=tmp_path / "jolt.service")
    await advertiser.start()
    health = mdns.mdns_health()
    assert health == {
        "backend": "avahi",
        "enabled": False,
        "detail": "avahi-daemon reload failed",
    }
    await advertiser.stop()


def _fake_zeroconf_module() -> tuple[ModuleType, list[tuple[Any, ...]]]:
    """A recorder standing in for the (optional) zeroconf package."""
    calls: list[tuple[Any, ...]] = []

    class FakeServiceInfo:
        def __init__(self, type_: str, name: str, **kwargs: object) -> None:
            self.type = type_
            self.name = name
            self.kwargs = kwargs
            calls.append(("info", type_, name, kwargs))

    class FakeZeroconf:
        def __init__(self, **kwargs: object) -> None:
            calls.append(("init", kwargs))

        def register_service(self, info: FakeServiceInfo, allow_name_change: bool = False) -> None:
            calls.append(("register", info.name, allow_name_change))

        def unregister_service(self, info: FakeServiceInfo) -> None:
            calls.append(("unregister", info.name))

        def close(self) -> None:
            calls.append(("close",))

    module = type(
        "zeroconf", (ModuleType,), {"ServiceInfo": FakeServiceInfo, "Zeroconf": FakeZeroconf}
    )("zeroconf")
    return module, calls


def test_txt_budget_overrun_degrades_instead_of_assert() -> None:
    """Records that cannot fit after the board clamp: shed board/fw with a
    warning — never an assert (stripped under -O) and never an oversized
    record on the wire."""
    records = mdns.build_txt_records(
        device_id="d" * 40,  # chunky fixed records: no budget left for board
        api_port=8720,
        board="Orin NX 16GB",
        fw="w" * 100,
        token="t" * 32,
    )
    total = sum(1 + len(r.encode("utf-8")) for r in records)
    assert total <= mdns.TXT_MAX_BYTES
    # pairing-critical minimum survives the shed
    keys = {r.partition("=")[0] for r in records}
    assert {"id", "v", "api", "auth"} <= keys
