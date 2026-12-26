import logging
import threading
import time
from collections.abc import Callable
from threading import Thread

from ..errors.errors import TransportError
from ..hidpp.constants import CONNECTION_BLUETOOTH
from ..hidpp.transport import HidDeviceInfo, HIDTransport
from ..listener.event_listener import EventListener
from ..util.util import SYSTEM_MACOS, get_system

log = logging.getLogger(__name__)

# How long a write may wait for a channel that has never connected yet. Measured once from
# construction, so a collection that never connects can only ever park the write topic's drain
# thread for this window. Aligned with RESPONSE_TIMEOUT in subscriber/task/info_task.py.
_FIRST_CONNECT_GRACE = 2.0

# Waits between attempts to open a node the OS reports present. After the last one the channel
# waits for the next attach().
_OPEN_RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0, 16.0)

# Allow ample time for the legacy 100 ms read timeout and reader-owned cleanup.
_CLOSE_JOIN_TIMEOUT = 2.0


class HidChannel(Thread):
    """Reader thread for one HID collection. Its owner says which node path to use with attach() and
    detach(); every connection change is reported through `on_state_changed`, and the owning
    DeviceLink decides what that means for the device."""

    def __init__(
        self,
        device_info: HidDeviceInfo,
        event_listener: EventListener,
        on_state_changed: Callable[[], None],
    ) -> None:
        super().__init__(daemon=True)
        self._device_info = device_info
        self._on_state_changed = on_state_changed
        self._use_output_report = device_info.connection_type == CONNECTION_BLUETOOTH
        self._connected = False
        # Once the grace wait can end, later submissions must never wait for a reconnect.
        self._first_connect_or_stop = threading.Event()
        self._grace_deadline = time.monotonic() + _FIRST_CONNECT_GRACE
        # Not `_stop`: Thread._stop is an internal method on Python 3.11/12, and an instance
        # attribute with that name shadows it, making join()/is_alive() raise TypeError.
        self._stop_event = threading.Event()
        self._wake = threading.Event()
        self._event_listener: EventListener = event_listener

        self._command_lock = threading.Lock()
        self._desired_path: bytes | None = None
        self._generation = 0
        # Publish or withdraw the transport under the same lock as write-failure requests.
        self._transport: HIDTransport | None = None
        # Block writes to this transport until its reopen succeeds or it is withdrawn.
        self._reopen_transport: HIDTransport | None = None

        self._open_path: bytes | None = None
        self._open_generation = -1
        self._dead_generation = -1
        self._failing_generation = -1
        self._open_failures = 0

    @property
    def device_info(self) -> HidDeviceInfo:
        return self._device_info

    @property
    def connected(self) -> bool:
        return self._connected

    # Any thread. Every call is a fresh report that the node is present, so a path given up on after
    # a failure is tried again.
    def attach(self, path: bytes) -> None:
        with self._command_lock:
            self._desired_path = path
            self._generation += 1
        self._wake_reader()

    def detach(self) -> None:
        with self._command_lock:
            self._desired_path = None
        self._wake_reader()

    def _wake_reader(self) -> None:
        self._wake.set()
        transport = self._transport
        if transport is not None:
            transport.interrupt_read()

    def run(self):
        # The reader owns the handle through cleanup. Other threads request a stop
        # and join; the transport waits for in-flight I/O before freeing the handle.
        try:
            while not self._stop_event.is_set():
                self._step()
        finally:
            self._close_transport()

    def _step(self) -> None:
        with self._command_lock:
            if self._stop_event.is_set():
                return
            self._wake.clear()
            desired, generation = self._desired_path, self._generation
            reopen_transport = self._reopen_transport

        if self._connected:
            if desired != self._open_path:
                self._drop()
            elif reopen_transport is not None:
                self._reopen_after_write_failure(reopen_transport)
            else:
                self._read_once()
            return

        if desired is None or generation == self._dead_generation:
            self._sleep(None)
            return
        self._try_open(desired, generation)

    def _read_once(self) -> None:
        try:
            hid_event = self._transport.read()
        except TransportError:
            if self._stop_event.is_set():
                return
            log.debug(f"Device disconnected pid=0x{self._device_info.pid:04X}")
            self._lost()
            return
        if hid_event is None:
            return
        self._event_listener.listen(hid_event)
        log.debug(f"Received HID event from pid=0x{self._device_info.pid:04X}: {hid_event.hex()}")

    def _try_open(self, path: bytes, generation: int) -> None:
        if generation != self._failing_generation:
            self._failing_generation = generation
            self._open_failures = 0
        self._close_transport()
        try:
            transport = HIDTransport(self._device_info.connection_type, path)
        except OSError as e:
            self._on_open_failure(generation, e)
            return
        with self._command_lock:
            self._transport = transport
        self._open_path = path
        self._open_generation = generation
        self._open_failures = 0
        self._set_connected(True)

    def _on_open_failure(self, generation: int, error: OSError) -> None:
        if self._open_failures < len(_OPEN_RETRY_DELAYS):
            delay = _OPEN_RETRY_DELAYS[self._open_failures]
            self._open_failures += 1
            log.debug(f"Failed to open HID device pid=0x{self._device_info.pid:04X}: {error}; retrying in {delay}s")
            self._sleep(delay)
            return
        self._dead_generation = generation
        hint = " (check the Input Monitoring permission)" if get_system() == SYSTEM_MACOS else ""
        log.warning(
            f"Cannot open HID device pid=0x{self._device_info.pid:04X}: {error}{hint}; waiting for it to be reconnected"
        )

    # A failure on the open handle. If the OS has reported the node since it was opened, that report
    # may be the device coming back, so the open is retried; otherwise the channel waits for one.
    def _lost(self) -> None:
        with self._command_lock:
            generation = self._generation
        if generation == self._open_generation:
            self._dead_generation = generation
        self._drop()

    def _drop(self) -> None:
        self._close_transport()
        self._open_path = None
        self._set_connected(False)

    # A failed write alone doesn't mean the device left: CHANGE_HOST makes the device leave mid-write,
    # and the OS reports its removal separately. The handle is reopened quietly; only a failed reopen,
    # or a failed read, reports it gone.
    def _reopen_after_write_failure(self, transport: HIDTransport) -> None:
        if self._stop_event.is_set():
            return
        try:
            transport.try_reopen()
        except OSError as e:
            if self._stop_event.is_set():
                return
            log.debug(f"Write failed for pid=0x{self._device_info.pid:04X} and reopen failed: {e}")
            self._lost()
            return

        with self._command_lock:
            if self._reopen_transport is transport:
                self._reopen_transport = None
        log.debug(f"Write failed for pid=0x{self._device_info.pid:04X}, handle reopened")

    def _sleep(self, timeout: float | None) -> None:
        if not self._stop_event.is_set():
            self._wake.wait(timeout)

    def _close_transport(self) -> None:
        with self._command_lock:
            transport = self._transport
            self._transport = None
            self._reopen_transport = None
        if transport is not None:
            transport.close()

    def _set_connected(self, state: bool) -> None:
        with self._command_lock:
            self._connected = state
            if state:
                self._first_connect_or_stop.set()
        self._on_state_changed()

    # Runs on the owning DeviceLink's write-topic drain thread.
    def submit(self, msg: bytes) -> None:
        if self._stop_event.is_set():
            return
        if not self._connected:
            grace = max(0.0, self._grace_deadline - time.monotonic())
            if not self._first_connect_or_stop.wait(grace):
                log.debug(f"Dropping write to pid=0x{self._device_info.pid:04X}: device disconnected")
                return

        self._write(msg)

    def _write(self, msg: bytes) -> None:
        with self._command_lock:
            if self._stop_event.is_set():
                return
            transport = self._transport
            connected = self._connected
            reopen_transport = self._reopen_transport
        if not connected or transport is None or transport is reopen_transport:
            log.debug(f"Cannot write to pid=0x{self._device_info.pid:04X}: disconnected")
            return
        log.debug(f"Writing to pid=0x{self._device_info.pid:04X}: {msg.hex()}")
        try:
            if self._use_output_report:
                transport.write_output_report(msg)
            else:
                transport.write(msg)
        except TransportError:
            with self._command_lock:
                if self._stop_event.is_set() or transport is not self._transport:
                    return
                self._reopen_transport = transport
            log.debug(f"Write failed for pid=0x{self._device_info.pid:04X}, requesting reconnect")
            transport.interrupt_read()

    def close(self):
        with self._command_lock:
            self._stop_event.set()
            self._first_connect_or_stop.set()
        self._wake_reader()
        if threading.current_thread() is self:
            return  # run()'s finally closes the handle on the way out
        # Started, not alive: the reader may exit between _stop_event.set() and here, and has
        # then already closed its handle.
        if self.ident is not None:
            self.join(timeout=_CLOSE_JOIN_TIMEOUT)
            if self.is_alive():
                log.warning(f"HID channel pid=0x{self._device_info.pid:04X} did not stop in time; reader owns cleanup")
            return
        self._close_transport()
