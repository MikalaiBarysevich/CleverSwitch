"""macOS autorelease-pool placement for hidapi open/close in transport.py."""

from __future__ import annotations

import sys
import types

import pytest

from cleverswitch.hidpp import transport
from cleverswitch.hidpp.constants import CONNECTION_RECEIVER
from cleverswitch.hidpp.transport import HIDTransport


class _PoolRecorder:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.active = 0
        self.max_active = 0

    def factory(self):
        recorder = self

        class _Pool:
            def __enter__(self):
                recorder.active += 1
                recorder.max_active = max(recorder.max_active, recorder.active)
                recorder.events.append("enter")
                return self

            def __exit__(self, *_exc):
                recorder.events.append("exit")
                recorder.active -= 1
                return False

        return _Pool()


class _FakeHidLib:
    def __init__(self, recorder: _PoolRecorder) -> None:
        self.recorder = recorder
        self.fail_open = False
        self.fail_close = False

    def hid_open_path(self, _path):
        self.recorder.events.append(f"open:{self.recorder.active}")
        if self.fail_open:
            return 0
        return 1234

    def hid_close(self, _handle) -> None:
        self.recorder.events.append(f"close:{self.recorder.active}")
        if self.fail_close:
            raise RuntimeError("close failed")

    def hid_read_timeout(self, _handle, _buf, _size, _timeout):
        self.recorder.events.append(f"read:{self.recorder.active}")
        return 0

    def hid_write(self, _handle, _buf, size):
        self.recorder.events.append(f"write:{self.recorder.active}")
        return size

    def hid_error(self, _dev=None) -> str:
        return "fake error"


@pytest.fixture
def mac_pools(mocker):
    recorder = _PoolRecorder()
    fake_objc = types.ModuleType("objc")
    fake_objc.autorelease_pool = recorder.factory
    mocker.patch.dict(sys.modules, {"objc": fake_objc})
    mocker.patch.object(transport, "_IS_MACOS", True)
    mocker.patch.object(transport, "_IS_WINDOWS", False)
    lib = _FakeHidLib(recorder)
    mocker.patch.object(transport, "_lib", lib)
    mocker.patch.object(transport, "_HAS_INTERRUPTS", False)
    return recorder, lib


def test_open_and_close_each_use_a_short_pool_on_macos(mac_pools):
    recorder, _lib = mac_pools

    transport_obj = HIDTransport(CONNECTION_RECEIVER, b"/dev/hidraw0")
    transport_obj.try_reopen()

    assert recorder.events == [
        "enter",
        "open:1",
        "exit",
        "enter",
        "close:1",
        "exit",
        "enter",
        "open:1",
        "exit",
    ]
    assert recorder.active == 0
    assert recorder.max_active == 1


def test_reads_and_writes_do_not_enter_an_autorelease_pool(mac_pools):
    recorder, _lib = mac_pools
    transport_obj = HIDTransport(CONNECTION_RECEIVER, b"/dev/hidraw0")
    recorder.events.clear()

    assert transport_obj.read(timeout=0) is None
    transport_obj.write(b"\x11")

    assert recorder.events == ["read:0", "write:0"]
    assert recorder.active == 0


def test_failed_open_still_exits_autorelease_pool(mac_pools):
    recorder, lib = mac_pools
    lib.fail_open = True

    with pytest.raises(OSError, match="fake error"):
        HIDTransport(CONNECTION_RECEIVER, b"/dev/hidraw0")

    assert recorder.events == ["enter", "open:1", "exit"]
    assert recorder.active == 0


def test_failed_close_still_exits_autorelease_pool(mac_pools):
    recorder, lib = mac_pools
    transport_obj = HIDTransport(CONNECTION_RECEIVER, b"/dev/hidraw0")
    recorder.events.clear()
    lib.fail_close = True

    with pytest.raises(RuntimeError, match="close failed"):
        transport_obj.close()

    assert recorder.events == ["enter", "close:1", "exit"]
    assert recorder.active == 0


def test_pool_helper_is_noop_off_macos(mocker):
    fake_objc = types.ModuleType("objc")

    def _must_not_call():
        raise AssertionError("objc.autorelease_pool called off macOS")

    fake_objc.autorelease_pool = _must_not_call
    mocker.patch.dict(sys.modules, {"objc": fake_objc})
    mocker.patch.object(transport, "_IS_MACOS", False)

    with transport._autorelease_pool():
        pass


def test_pool_helper_is_noop_when_objc_is_missing(mocker):
    mocker.patch.dict(sys.modules, {"objc": None})
    mocker.patch.object(transport, "_IS_MACOS", True)

    with transport._autorelease_pool():
        pass
