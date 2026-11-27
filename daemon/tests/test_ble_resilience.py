"""The daemon must survive any error the BLE stack throws.

bleak's WinRT backend does not always raise BleakError: right after a cold
boot, service discovery failed with a bare ``AssertionError`` inside
``client.connect()``, and after a dropped link ``client.mtu_size`` asserted on
a missing GATT session. Both escaped the ``except BleakError`` handlers and
killed the process. The Windows task only starts the launcher script, which
exits at once, so nothing restarted the daemon and the display stayed empty
until the next logon. These tests pin "log it, back off, reconnect".
"""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import claude_usage_daemon as daemon  # noqa: E402


class FakeClient:
    """Stand-in for BleakClient whose calls fail the way WinRT does."""

    def __init__(self, address, connect_error=None, mtu_error=None, write_error=None):
        self.address = address
        self.connect_error = connect_error
        self.mtu_error = mtu_error
        self.write_error = write_error
        self.is_connected = False
        self.disconnect_calls = 0

    async def connect(self):
        if self.connect_error:
            raise self.connect_error
        self.is_connected = True

    async def disconnect(self):
        self.disconnect_calls += 1
        self.is_connected = False

    @property
    def mtu_size(self):
        if self.mtu_error:
            raise self.mtu_error
        return 255

    async def write_gatt_char(self, _uuid, _data, response=False):
        if self.write_error:
            raise self.write_error


@pytest.fixture
def logs(monkeypatch):
    lines: list[str] = []
    monkeypatch.setattr(daemon, "log", lines.append)
    return lines


def test_assertion_error_during_connect_is_a_failed_connection(monkeypatch, logs):
    clients: list[FakeClient] = []

    def make_client(address):
        client = FakeClient(address, connect_error=AssertionError())
        clients.append(client)
        return client

    monkeypatch.setattr(daemon, "BleakClient", make_client)

    ok = asyncio.run(daemon.connect_and_run("28:84:85:90:70:5D", asyncio.Event(), []))

    assert ok is False
    assert any("AssertionError" in line for line in logs)
    # A half-open WinRT connection must be released before the retry.
    assert clients[0].disconnect_calls == 1


def test_write_survives_lost_gatt_session(logs):
    client = FakeClient("addr", mtu_error=AssertionError(), write_error=AssertionError())
    session = daemon.Session(client)

    ok = asyncio.run(session.write_payload({"p": "both"}))

    assert ok is False
    assert any("AssertionError" in line for line in logs)


def test_main_keeps_running_after_unexpected_session_error(monkeypatch, tmp_path, logs):
    monkeypatch.setattr(daemon, "SAVED_ADDR_FILE", tmp_path / "ble-address")
    monkeypatch.setattr(daemon, "load_cached_address", lambda: "28:84:85:90:70:5D")
    monkeypatch.setattr(daemon, "build_providers", lambda _name: [])
    monkeypatch.setattr(daemon.signal, "signal", lambda *_args: None)

    calls = {"n": 0}

    async def flaky_connect_and_run(_address, stop_event, _providers):
        calls["n"] += 1
        if calls["n"] == 1:
            raise AssertionError("WinRT session gone")
        stop_event.set()
        return True

    monkeypatch.setattr(daemon, "connect_and_run", flaky_connect_and_run)

    asyncio.run(daemon.main([]))

    assert calls["n"] == 2
    assert any("AssertionError" in line for line in logs)
