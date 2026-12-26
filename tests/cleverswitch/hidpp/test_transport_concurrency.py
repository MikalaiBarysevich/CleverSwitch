"""Concurrency guards for hidpp/transport.py — the issue #108 use-after-free.

The crash was a write landing inside hid_close's free: the reader thread ran
_try_connect → try_reopen → hid_close while the write topic's drain thread was inside
hid_write on the same hid_device*. These tests drive that exact interleaving against a fake
hidapi that reports any call made with a handle it has already closed.
"""

from __future__ import annotations

import ctypes
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from cleverswitch.errors.errors import TransportError
from cleverswitch.gateway.hid_channel import HidChannel
from cleverswitch.hidpp import transport as native
from cleverswitch.hidpp.constants import CONNECTION_BLUETOOTH, CONNECTION_RECEIVER
from cleverswitch.hidpp.transport import HIDTransport


class FakeHidLib:
    """Tracks which handles are open and records any hidapi call made against a closed one."""

    def __init__(self) -> None:
        self._next_handle = 1000
        self._open: set[int] = set()
        self._guard = threading.Lock()
        self.violations: list[str] = []

    def hid_open_path(self, _path):
        with self._guard:
            self._next_handle += 1
            handle = self._next_handle
            self._open.add(handle)
            return handle

    def hid_close(self, handle) -> None:
        with self._guard:
            self._open.discard(handle)
        time.sleep(0)  # widen the window a real free would occupy

    def _check(self, call: str, handle) -> bool:
        with self._guard:
            live = handle in self._open
        if not live:
            self.violations.append(f"{call} on closed handle {handle}")
        return live

    def hid_write(self, handle, _buf, size):
        if not self._check("hid_write", handle):
            return -1
        time.sleep(0)
        return size

    def hid_read_timeout(self, handle, _buf, _size, _timeout):
        if not self._check("hid_read_timeout", handle):
            return -1
        time.sleep(0)
        return 0

    def hid_error(self, _dev=None) -> str:
        return "fake error"


@pytest.fixture
def fake_lib(mocker) -> FakeHidLib:
    lib = FakeHidLib()
    mocker.patch.object(native, "_IS_WINDOWS", False)
    mocker.patch("cleverswitch.hidpp.transport._lib", lib)
    mocker.patch.object(native, "_HAS_INTERRUPTS", False)
    return lib


def _hammer(target, count: int, stop: threading.Event) -> list[threading.Thread]:
    threads = [threading.Thread(target=target, daemon=True) for _ in range(count)]
    for thread in threads:
        thread.start()
    return threads


def test_write_never_reaches_hidapi_while_another_thread_reopens(fake_lib):
    transport = HIDTransport(CONNECTION_RECEIVER, b"/dev/hidraw0")
    stop = threading.Event()
    unexpected: list[BaseException] = []
    msg = bytes([0x11]) + bytes(19)

    def writer() -> None:
        while not stop.is_set():
            try:
                transport.write(msg)
            except TransportError:
                pass  # expected while the handle is briefly closed
            except BaseException as error:  # noqa: BLE001 — the test is asserting on this
                unexpected.append(error)

    def reopener() -> None:
        while not stop.is_set():
            transport.try_reopen()

    threads = _hammer(writer, 4, stop) + _hammer(reopener, 1, stop)
    time.sleep(0.5)
    stop.set()
    for thread in threads:
        thread.join(timeout=2.0)

    assert fake_lib.violations == []
    assert unexpected == []


def test_read_never_reaches_hidapi_while_another_thread_closes(fake_lib):
    transport = HIDTransport(CONNECTION_RECEIVER, b"/dev/hidraw0")
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            try:
                transport.read(timeout=0)
            except TransportError:
                pass

    def closer() -> None:
        while not stop.is_set():
            transport.close()
            transport.try_open()

    threads = _hammer(reader, 3, stop) + _hammer(closer, 1, stop)
    time.sleep(0.5)
    stop.set()
    for thread in threads:
        thread.join(timeout=2.0)

    assert fake_lib.violations == []


def test_write_on_closed_transport_raises_transport_error(fake_lib):
    transport = HIDTransport(CONNECTION_RECEIVER, b"/dev/hidraw0")
    transport.close()

    with pytest.raises(TransportError):
        transport.write(bytes([0x11]) + bytes(19))

    assert fake_lib.violations == []


def test_write_output_report_falls_back_without_deadlocking(fake_lib, mocker):
    """The hidapi < 0.15 fallback re-enters the write path — it must not re-acquire the lock."""
    mocker.patch("cleverswitch.hidpp.transport._hid_send_output_report", None)
    transport = HIDTransport(CONNECTION_BLUETOOTH, b"/dev/hidraw1")

    done = threading.Event()

    def call() -> None:
        transport.write_output_report(bytes([0x11]) + bytes(19))
        done.set()

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    thread.join(timeout=2.0)

    assert done.is_set(), "write_output_report fallback deadlocked on the handle lock"
    assert fake_lib.violations == []


@pytest.mark.parametrize("missing", [None, "hid_read_interrupt", "hid_is_read_interrupted", "hid_read_clear_interrupt"])
def test_interrupt_binding_requires_all_symbols(missing):
    lib = SimpleNamespace(hid_read_interrupt=Mock(), hid_is_read_interrupted=Mock(), hid_read_clear_interrupt=Mock())
    if missing:
        delattr(lib, missing)
    assert native._bind_interrupts(lib) is (missing is None)


def test_legacy_read_uses_bounded_timeout(fake_lib, mocker):
    read = mocker.spy(fake_lib, "hid_read_timeout")
    device = HIDTransport(CONNECTION_RECEIVER, b"fake")
    device.interrupt_read()
    assert device.read() is None
    assert read.call_args.args[-1] == 100


@pytest.mark.parametrize("version", ["0.14.0", "0.15.0", "0.15.99", "unknown"])
def test_windows_rejects_unsafe_or_unknown_dll_even_with_backported_symbols(version):
    with pytest.raises(ImportError, match=r"0\.16\.0.*Scripts.*hidapi\.dll"):
        native._bind_windows_api(Mock(), version, True)


def test_windows_rejects_incomplete_dll(fake_lib):
    with pytest.raises(ImportError, match="incomplete read interrupt API"):
        native._bind_windows_api(fake_lib, "0.16.0", False)
    with pytest.raises(ImportError, match="missing hid_winapi_set_write_timeout"):
        native._bind_windows_api(fake_lib, "0.16.0", True)


def test_windows_disables_write_timeout_on_each_handle(fake_lib, mocker):
    mocker.patch.object(native, "_IS_WINDOWS", True)
    setter = fake_lib.hid_winapi_set_write_timeout = Mock()
    native._bind_windows_api(fake_lib, "0.16.0", True)
    assert setter.argtypes == [ctypes.c_void_p, ctypes.c_ulong]
    assert setter.restype is None
    device = HIDTransport(CONNECTION_RECEIVER, b"fake")
    first = device._dev
    device.try_reopen()
    assert first != device._dev
    assert setter.call_args_list == [call(first, 0xFFFFFFFF), call(device._dev, 0xFFFFFFFF)]
    device.close()


class InterruptibleLib(FakeHidLib):
    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.interrupted = threading.Event()
        self.in_read = False
        self.report = None
        self.after_clear = None
        self.error = "hid_read_timeout: operation interrupted"
        self.cleared = []

    def hid_read_timeout(self, handle, buf, _size, timeout):
        assert self._check("read", handle)
        if timeout == 0:
            assert not self.interrupted.is_set()
            if self.after_clear is None:
                return 0
            if self.after_clear == -1:
                return -1
            buf[: len(self.after_clear)] = self.after_clear
            return len(self.after_clear)
        assert timeout == -1
        self.in_read = True
        self.started.set()
        try:
            assert self.interrupted.wait(2), "read never interrupted"
            if self.report:
                buf[: len(self.report)] = self.report
                return len(self.report)
            return -1
        finally:
            self.in_read = False

    def hid_read_interrupt(self, handle):
        assert self._check("interrupt", handle)
        self.interrupted.set()

    def hid_is_read_interrupted(self, handle):
        assert self._check("query", handle)
        return int(self.interrupted.is_set())

    def hid_read_clear_interrupt(self, handle):
        assert self._check("clear", handle)
        assert not self.in_read
        self.cleared.append(handle)
        self.interrupted.clear()

    def hid_read_error(self, _handle):
        return self.error

    def hid_write(self, handle, buf, size):
        assert not self.in_read
        assert not self.interrupted.is_set()
        return super().hid_write(handle, buf, size)


@pytest.fixture
def interruptible(mocker):
    lib = InterruptibleLib()
    mocker.patch.object(native, "_IS_WINDOWS", False)
    mocker.patch.object(native, "_lib", lib)
    mocker.patch.object(native, "_HAS_INTERRUPTS", True)
    mocker.patch.object(native, "_hid_send_output_report", lib.hid_write)
    return lib, HIDTransport(CONNECTION_RECEIVER, b"fake")


def test_windows_stalled_write_retains_handle_past_channel_shutdown(mocker):
    lib = InterruptibleLib()
    lib.hid_winapi_set_write_timeout = Mock()
    mocker.patch.object(native, "_lib", lib)
    mocker.patch.object(native, "_IS_WINDOWS", True)
    mocker.patch.object(native, "_HAS_INTERRUPTS", True)
    mocker.patch("cleverswitch.gateway.hid_channel._CLOSE_JOIN_TIMEOUT", 0.01)
    entered, release = threading.Event(), threading.Event()
    close = mocker.spy(lib, "hid_close")

    def stall(handle, _buf, size):
        lib.hid_winapi_set_write_timeout.assert_called_once_with(handle, 0xFFFFFFFF)
        entered.set()
        assert release.wait(3)
        return size

    mocker.patch.object(lib, "hid_write", side_effect=stall)
    info = Mock(connection_type=CONNECTION_RECEIVER, pid=1)
    channel = HidChannel(info, Mock(), Mock())
    channel.attach(b"fake")
    channel.start()
    with ThreadPoolExecutor(2) as pool:
        try:
            assert lib.started.wait(1)
            writer = pool.submit(channel.submit, b"x")
            assert entered.wait(1)
            pool.submit(channel.close).result(timeout=1)
            assert channel.is_alive()
            close.assert_not_called()
        finally:
            release.set()
            channel.close()
        writer.result(timeout=1)
    channel.join(timeout=1)
    assert not channel.is_alive()
    close.assert_called_once()


def test_stalled_read_retry_does_not_block_shutdown_or_release_handle(interruptible, mocker):
    lib, device = interruptible
    entered, release = threading.Event(), threading.Event()
    original = lib.hid_read_timeout

    def stall_retry(handle, buf, size, timeout):
        if timeout == 0:
            entered.set()
            assert release.wait(3)
        return original(handle, buf, size, timeout)

    mocker.patch.object(lib, "hid_read_timeout", side_effect=stall_retry)
    mocker.patch("cleverswitch.gateway.hid_channel.HIDTransport", return_value=device)
    mocker.patch("cleverswitch.gateway.hid_channel._CLOSE_JOIN_TIMEOUT", 0.01)
    close = mocker.spy(lib, "hid_close")
    channel = HidChannel(Mock(connection_type=CONNECTION_RECEIVER, pid=1), Mock(), Mock())
    channel.attach(b"fake")
    channel.start()
    with ThreadPoolExecutor(1) as pool:
        try:
            assert lib.started.wait(1)
            device.interrupt_read()
            assert entered.wait(1)
            pool.submit(channel.close).result(timeout=1)
            assert channel.is_alive()
            assert not lib.interrupted.is_set()
            close.assert_not_called()
        finally:
            release.set()
            channel.close()
    channel.join(timeout=1)
    assert not channel.is_alive()
    close.assert_called_once()


@pytest.mark.parametrize("operation", ["write", "write_output_report", "try_reopen", "close"])
def test_exclusive_operation_interrupts_and_waits_for_read(interruptible, operation):
    lib, device = interruptible
    original = device._dev
    done = Future()

    def run_operation():
        try:
            if operation.startswith("write"):
                getattr(device, operation)(b"one")
                getattr(device, operation)(b"two")
            else:
                getattr(device, operation)()
        except BaseException as exc:
            done.set_exception(exc)
        else:
            done.set_result(None)

    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(device.read)
        assert lib.started.wait(1)
        # A lost notification must fail the test without hanging executor shutdown.
        threading.Thread(target=run_operation, daemon=True).start()
        done.result(timeout=1)
        assert result.result(timeout=1) is None
    assert lib.cleared == [original]
    assert not lib.interrupted.is_set()
    assert not lib.violations


def test_early_wakes_coalesce_then_buffered_data_survives_interrupt(interruptible):
    lib, device = interruptible
    device.interrupt_read()
    device.interrupt_read()
    assert device.read() is None
    assert not lib.started.is_set()
    lib.report = b"queued"
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(device.read)
        assert lib.started.wait(1)
        device.interrupt_read()
        assert result.result(timeout=1) == lib.report
    assert lib.cleared == [device._dev]


def test_queued_writer_precedes_next_read(interruptible, mocker):
    lib, device = interruptible
    order = []

    def write(*_args):
        order.append("write")
        return 1

    def next_read(*_args):
        order.append("read")
        return 0

    mocker.patch.object(lib, "hid_write", side_effect=write)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(device.read)
        assert lib.started.wait(1)
        # Park the writer after it has interrupted the first read, before native I/O.
        with device._exclusive_lock:
            writer = pool.submit(device.write, b"x")
            assert first.result(timeout=1) is None
            mocker.patch.object(lib, "hid_read_timeout", side_effect=next_read)
            waiting = threading.Event()
            wait = device._state.wait

            def signal_wait(_timeout=None):
                waiting.set()
                assert wait(timeout=1), "reader did not receive the writer completion notification"

            mocker.patch.object(device._state, "wait", side_effect=signal_wait)
            second = pool.submit(device.read)
            assert waiting.wait(1)
        writer.result(timeout=1)
        assert second.result(timeout=2) is None
    assert order == ["write", "read"]


@pytest.mark.parametrize("queued", [None, b"queued"])
def test_interrupt_does_not_depend_on_diagnostic_wording(interruptible, mocker, queued):
    lib, device = interruptible
    lib.error = "Lecture interrompue"
    lib.after_clear = queued
    read = mocker.spy(lib, "hid_read_timeout")
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(device.read)
        assert lib.started.wait(1)
        device.interrupt_read()
        assert result.result(timeout=1) == queued
    assert [call.args[-1] for call in read.call_args_list] == [-1, 0]


def test_disconnect_wins_over_concurrent_interrupt(interruptible):
    lib, device = interruptible
    lib.after_clear = -1
    lib.error = "hid_read_timeout: unexpected poll error (device disconnected)"
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(device.read)
        assert lib.started.wait(1)
        device.interrupt_read()
        with pytest.raises(TransportError, match="disconnected"):
            result.result(timeout=1)
    assert not lib.interrupted.is_set()


def test_uninterrupted_failure_is_not_retried(interruptible, mocker):
    lib, device = interruptible
    lib.error = "device disconnected"
    read = mocker.patch.object(lib, "hid_read_timeout", return_value=-1)
    with pytest.raises(TransportError, match="device disconnected"):
        device.read()
    read.assert_called_once()
    assert lib.cleared == []


@pytest.mark.parametrize("operation", ["write", "try_reopen"])
def test_shutdown_signal_does_not_wait_on_native_io(interruptible, mocker, operation):
    lib, device = interruptible
    entered = threading.Event()
    release = threading.Event()

    def stall(*_args):
        entered.set()
        assert release.wait(2)
        return 1

    mocker.patch.object(lib, "hid_write" if operation == "write" else "hid_open_path", side_effect=stall)
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(device.write, b"x") if operation == "write" else pool.submit(device.try_reopen)
        try:
            assert entered.wait(1)
            pool.submit(device.interrupt_read).result(timeout=1)
            assert not lib.interrupted.is_set()
        finally:
            release.set()
        pending.result(timeout=1)
    device.close()
