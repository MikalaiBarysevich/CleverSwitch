"""Low-level HID device access — direct ctypes binding to libhidapi.

Platform-specific library loading:
  Linux   → libhidapi-hidraw.so.0  (hidraw backend, non-exclusive — no kernel driver detach)
  macOS   → libhidapi.dylib        (IOHIDManager)
  Windows → hidapi.dll             (SetupAPI — bundled or in the Python Scripts directory)

All blocking I/O uses hid_read_timeout so callers control the exact wait time.
Each open handle is read by one HidChannel thread (gateway/hid_channel.py).
"""

from __future__ import annotations

import contextlib
import ctypes
import dataclasses
import logging
import os
import sys
import threading

from ..errors.errors import TransportError
from ..util.util import SYSTEM_LINUX, SYSTEM_MACOS, SYSTEM_WINDOWS, get_system
from .constants import (
    CONNECTION_BLUETOOTH,
    CONNECTION_RECEIVER,
    HIDPP_USAGE_PAGES,
    LOGITECH_VENDOR_ID,
    MAX_READ_SIZE,
)

log = logging.getLogger(__name__)

_SYSTEM = get_system()

# ── Platform-specific library candidates ──────────────────────────────────────

# Platform-agnostic search list — try all known names, first match wins.
# Matches Solaar's approach: no platform branching needed.
_LIB_NAMES: list[str] = [
    "libhidapi-hidraw.so.0",  # Linux preferred: hidraw backend (non-exclusive)
    "libhidapi-hidraw.so",
    "libhidapi-libusb.so",
    "libhidapi-libusb.so.0",
    "libhidapi.so.0",
    "libhidapi.so",
    "/opt/homebrew/lib/libhidapi.dylib",  # macOS Apple Silicon (Homebrew)
    "/usr/local/lib/libhidapi.dylib",  # macOS Intel (Homebrew)
    "libhidapi.dylib",
    "hidapi.dll",  # Windows: standalone install
    "libhidapi-0.dll",
]

# ── Load the library ──────────────────────────────────────────────────────────

# Python 3.8+ excludes arbitrary PATH directories from the default DLL search.
_meipass = getattr(sys, "_MEIPASS", None)
_WINDOWS_DLL = os.path.join(sys.prefix, "Scripts", "hidapi.dll")
_WINDOWS_HINT = (
    "Reinstall CleverSwitch from the latest Windows release to restore the bundled HIDAPI DLL"
    if _meipass
    else f"Install HIDAPI 0.16.0 or newer for Windows at {_WINDOWS_DLL}"
)
if _SYSTEM == SYSTEM_WINDOWS and not _meipass:
    _LIB_NAMES[:0] = [_WINDOWS_DLL, os.path.join(sys.prefix, "Scripts", "libhidapi-0.dll")]

# Release binaries bundle libhidapi into _MEIPASS.
# ctypes.CDLL does not search there, so try the bundled copy before any system install.
_BUNDLED_LIB = {
    SYSTEM_MACOS: "libhidapi.dylib",
    SYSTEM_LINUX: "libhidapi-hidraw.so.0",
    SYSTEM_WINDOWS: "hidapi.dll",
}.get(_SYSTEM)
if _BUNDLED_LIB and _meipass:
    _LIB_NAMES.insert(0, os.path.join(_meipass, _BUNDLED_LIB))

_lib: ctypes.CDLL | None = None
for _name in _LIB_NAMES:
    try:
        _lib = ctypes.CDLL(_name)
        log.debug(f"hidapi: loaded {_name}")
        break
    except OSError:
        continue

if _lib is None:
    _hint = {
        SYSTEM_LINUX: "sudo apt install libhidapi-hidraw0",
        SYSTEM_MACOS: "brew install hidapi",
        SYSTEM_WINDOWS: _WINDOWS_HINT,
    }.get(_SYSTEM, "install hidapi for your platform")
    raise ImportError(f"Cannot load hidapi library — {_hint}")

# ── Initialise hidapi ────────────────────────────────────────────────────────
# hid_init() must be called before hid_darwin_set_open_exclusive() because
# hid_init() resets the exclusive flag to 1 for backward compatibility.
# Without this, the first hid_enumerate() triggers hid_init() which overrides
# our non-exclusive setting.

_lib.hid_init.restype = ctypes.c_int
_lib.hid_init.argtypes = []
_lib.hid_init()

# ── macOS: disable exclusive device opening ───────────────────────────────────
# hid_darwin_set_open_exclusive(0) allows coexistence with Logi Options+.
# Must be called AFTER hid_init() and before the first hid_open_path().

if _SYSTEM == SYSTEM_MACOS:
    _set_excl = getattr(_lib, "hid_darwin_set_open_exclusive", None)
    if _set_excl is not None:
        _set_excl.argtypes = [ctypes.c_int]
        _set_excl.restype = None
        _set_excl(0)
        log.debug("macOS: hid_darwin_set_open_exclusive(0) — non-exclusive access enabled")
    else:
        log.warning("macOS: hidapi < 0.12 — run 'brew upgrade hidapi' to allow coexistence with Logi Options+")


# ── struct hid_device_info ────────────────────────────────────────────────────
# Mirrors the layout from hidapi.h up to and including the `next` pointer.
# The `bus_type` field (added in hidapi 0.12) comes after `next`, so omitting
# it here does not affect the offset of any earlier field.


class _DeviceInfo(ctypes.Structure):
    pass  # forward declaration — required for self-referential struct


_DeviceInfo._fields_ = [
    ("path", ctypes.c_char_p),
    ("vendor_id", ctypes.c_ushort),
    ("product_id", ctypes.c_ushort),
    ("serial_number", ctypes.c_wchar_p),
    ("release_number", ctypes.c_ushort),
    ("manufacturer_string", ctypes.c_wchar_p),
    ("product_string", ctypes.c_wchar_p),
    ("usage_page", ctypes.c_ushort),
    ("usage", ctypes.c_ushort),
    ("interface_number", ctypes.c_int),
    ("next", ctypes.POINTER(_DeviceInfo)),
    ("bus_type", ctypes.c_int),
]

# ── hidapi function signatures ────────────────────────────────────────────────

_lib.hid_enumerate.restype = ctypes.POINTER(_DeviceInfo)
_lib.hid_enumerate.argtypes = [ctypes.c_ushort, ctypes.c_ushort]

_lib.hid_free_enumeration.restype = None
_lib.hid_free_enumeration.argtypes = [ctypes.POINTER(_DeviceInfo)]

_lib.hid_open_path.restype = ctypes.c_void_p
_lib.hid_open_path.argtypes = [ctypes.c_char_p]

_lib.hid_open.restype = ctypes.c_void_p
_lib.hid_open.argtypes = [ctypes.c_ushort, ctypes.c_ushort, ctypes.c_wchar_p]

_lib.hid_close.restype = None
_lib.hid_close.argtypes = [ctypes.c_void_p]

_lib.hid_read_timeout.restype = ctypes.c_int
_lib.hid_read_timeout.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_ubyte),
    ctypes.c_size_t,
    ctypes.c_int,
]


def _bind_interrupts(lib) -> bool:
    try:
        interrupt = lib.hid_read_interrupt
        interrupted = lib.hid_is_read_interrupted
        clear = lib.hid_read_clear_interrupt
    except AttributeError:
        return False
    for fn in (interrupt, interrupted, clear):
        fn.argtypes = [ctypes.c_void_p]
    interrupt.restype = clear.restype = None
    interrupted.restype = ctypes.c_int
    return True


_HAS_INTERRUPTS = _bind_interrupts(_lib)
if hasattr(_lib, "hid_read_error"):
    _lib.hid_read_error.argtypes = [ctypes.c_void_p]
    _lib.hid_read_error.restype = ctypes.c_wchar_p

_lib.hid_write.restype = ctypes.c_int
_lib.hid_write.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_ubyte),
    ctypes.c_size_t,
]

_lib.hid_error.restype = ctypes.c_wchar_p
_lib.hid_error.argtypes = [ctypes.c_void_p]

# hid_send_output_report — hidapi >= 0.15, uses HidD_SetOutputReport (control pipe).
# More reliable for Bluetooth on Windows (GATT Write With Response vs Write Without Response).
_hid_send_output_report = getattr(_lib, "hid_send_output_report", None)
if _hid_send_output_report is not None:
    _hid_send_output_report.restype = ctypes.c_int
    _hid_send_output_report.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ubyte),
        ctypes.c_size_t,
    ]
    log.debug("hidapi: hid_send_output_report available (>= 0.15)")


_hid_version_str = getattr(_lib, "hid_version_str", None)
if _hid_version_str is not None:
    _hid_version_str.restype = ctypes.c_char_p
    _hid_version_str.argtypes = []


def hidapi_version() -> str:
    """Version of the loaded hidapi, reported in --version and the log header."""
    if _hid_version_str is None:
        return "unknown"
    raw = _hid_version_str()
    return raw.decode() if raw else "unknown"


def _hid_err(dev: int | None = None) -> str:
    msg = _lib.hid_error(dev)
    return msg if msg else "unknown hidapi error"


# ── Platform helpers ──────────────────────────────────────────────────────────

_IS_LINUX = _SYSTEM == SYSTEM_LINUX
_IS_MACOS = _SYSTEM == SYSTEM_MACOS
_IS_WINDOWS = _SYSTEM == SYSTEM_WINDOWS


def _bind_windows_api(lib, version: str, has_interrupts: bool) -> None:
    # Older Windows backends can free pending read buffers before cancellation completes.
    parts = version.split(".")
    if len(parts) < 3 or not all(p.isdecimal() for p in parts[:3]) or tuple(map(int, parts[:3])) < (0, 16, 0):
        raise ImportError(f"{_WINDOWS_HINT} (loaded HIDAPI {version})")
    if not has_interrupts:
        raise ImportError(f"{_WINDOWS_HINT} (incomplete read interrupt API)")
    try:
        setter = lib.hid_winapi_set_write_timeout
    except AttributeError as exc:
        raise ImportError(f"{_WINDOWS_HINT} (missing hid_winapi_set_write_timeout)") from exc
    setter.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    setter.restype = None


_WIN_INFINITE = 0xFFFFFFFF
if _IS_WINDOWS:
    _bind_windows_api(_lib, hidapi_version(), _HAS_INTERRUPTS)


def _autorelease_pool():
    """Short-lived macOS autorelease pool for one hid_open_path/hid_close call.

    Long-lived worker threads have no ambient pool, and hidapi's IOHIDManager backend creates
    autoreleased objects on open/close; without draining them per call they accumulate for the
    thread's lifetime. Non-macOS and PyObjC-less installs use a no-op context.
    """
    if not _IS_MACOS:
        return contextlib.nullcontext()
    try:
        import objc
    except ImportError:
        return contextlib.nullcontext()
    return objc.autorelease_pool()


# hid_enumerate walks and frees a process-global linked list. Concurrent callers (the discovery
# loop plus every disconnected HID channel's _try_connect) must not overlap.
_ENUM_LOCK = threading.Lock()

# Fallback for libraries without the complete HIDAPI 0.16 interrupt API.
_READ_POLL_MS = 100


def _is_hidpp_interface(info: dict) -> bool:
    """True if this enumeration entry is the HID++ interface."""
    return info["usage_page"] in HIDPP_USAGE_PAGES


def enumerate_hid_devices(
    vendor_id: int = LOGITECH_VENDOR_ID, product_id: int = 0, verbose_extra: bool = False
) -> dict[int, list[HidDeviceInfo]]:
    """Call hid_enumerate and return HID++ capable devices (receivers + BT), freeing the linked list."""
    with _ENUM_LOCK:
        result = _enumerate_locked(vendor_id, product_id)
    _log(f"All suitable hid devices={result}", verbose_extra)
    return result


def _enumerate_locked(vendor_id: int, product_id: int) -> dict[int, list[HidDeviceInfo]]:
    """Caller must hold _ENUM_LOCK — the walk dereferences nodes owned by the returned list."""
    head = _lib.hid_enumerate(vendor_id, product_id)
    try:
        result: dict[int, list[HidDeviceInfo]] = {}
        seen_paths: set[bytes] = set()
        node = head
        while node:
            hid_device_content = node.contents
            node = hid_device_content.next
            pid = hid_device_content.product_id
            bus_type = hid_device_content.bus_type
            path = hid_device_content.path

            if hid_device_content.usage_page not in HIDPP_USAGE_PAGES:
                continue

            # Linux also exposes each device paired with a receiver as a separate HID device.
            if (
                _IS_LINUX
                and bus_type == 0x01
                and hid_device_content.serial_number is not None
                and len(hid_device_content.serial_number) > 0
            ):
                continue

            if path in seen_paths:
                continue
            seen_paths.add(path)

            hid_device_info = HidDeviceInfo(
                hid_device_content.path,
                hid_device_content.vendor_id,
                hid_device_content.product_id,
                hid_device_content.usage_page,
                hid_device_content.usage,
                CONNECTION_RECEIVER if bus_type == 0x01 else CONNECTION_BLUETOOTH,
            )

            pid_collections = result.get(pid, list[HidDeviceInfo]())
            pid_collections.append(hid_device_info)
            result[pid] = pid_collections

        return result
    finally:
        _lib.hid_free_enumeration(head)


def _log(msg: str, verbose_extra: bool = False) -> None:
    if verbose_extra:
        log.debug(msg)


@dataclasses.dataclass
class HidDeviceInfo:
    path: bytes
    vid: int
    pid: int
    usage_page: int
    usage: int
    connection_type: str  # CONNECTION_RECEIVER or CONNECTION_BLUETOOTH


# ── HIDTransport ──────────────────────────────────────────────────────────────


class HIDTransport:
    """Owns one open hid_device* handle.

    Read by its HidChannel's reader thread; written from the write topic's drain thread.
    """

    def __init__(self, kind: str, path: bytes) -> None:
        self._kind = kind
        self._path = path
        self._dev: int | None = None
        self._state = threading.Condition()
        self._reading = False
        self._can_interrupt = False
        self._wake_pending = False
        self._pending = 0
        self._exclusive_lock = threading.Lock()
        self._open_locked()
        log.debug(f"Opened {kind} path={path}")

    # ── sync I/O (used by discovery / protocol layer) ─────────────────────────

    def _open_locked(self) -> None:
        with _autorelease_pool():
            self._dev = _lib.hid_open_path(self._path)
            if not self._dev:
                self._dev = None
                raise OSError(_hid_err())
            if _IS_WINDOWS:
                # A finite timeout can return while Windows still owns the write
                # buffer and OVERLAPPED. Keep the handle reserved until completion.
                _lib.hid_winapi_set_write_timeout(self._dev, _WIN_INFINITE)

    def _close_locked(self) -> None:
        if self._dev is not None:
            with _autorelease_pool():
                _lib.hid_close(self._dev)
                self._dev = None

    def interrupt_read(self) -> None:
        """Wake a channel even if the command arrived just before read entry."""
        if _HAS_INTERRUPTS:
            with self._state:
                if self._can_interrupt:
                    _lib.hid_read_interrupt(self._dev)
                else:
                    self._wake_pending = True

    @contextlib.contextmanager
    def _exclusive(self):
        # Register before interrupting: no reader may start until all writers and
        # lifecycle operations finish. Keep the condition free during native I/O
        # so a stalled write cannot block the channel's shutdown signal.
        with self._state:
            self._pending += 1
        try:
            with self._state:
                if self._can_interrupt:
                    _lib.hid_read_interrupt(self._dev)
                self._state.wait_for(lambda: not self._reading)
            with self._exclusive_lock:
                yield
        finally:
            with self._state:
                self._pending -= 1
                self._state.notify_all()

    def try_open(self) -> None:
        with self._exclusive():
            self._open_locked()

    def try_reopen(self) -> None:
        with self._exclusive():
            self._close_locked()
            self._open_locked()

    def read(self, timeout: int | None = None) -> bytes | None:
        """Block for up to *timeout* ms waiting for one HID packet.

        timeout=0  → non-blocking (return None immediately if no data)
        timeout=-1 → block until data arrives or interrupted
        timeout>0  → wait at most *timeout* ms

        By default wait until interrupted, or poll on older libraries.
        Returns None on timeout or interruption. Raises TransportError on device error.
        """
        if timeout is None:
            timeout = -1 if _HAS_INTERRUPTS else _READ_POLL_MS
        buf = (ctypes.c_ubyte * MAX_READ_SIZE)()
        with self._state:
            self._state.wait_for(lambda: not self._pending and not self._reading)
            if self._dev is None:
                log.warning("read on closed transport")
                raise TransportError("read on closed transport")
            if self._wake_pending:
                self._wake_pending = False
                return None
            self._reading = True
            self._can_interrupt = _HAS_INTERRUPTS
        try:
            try:
                n = _lib.hid_read_timeout(self._dev, buf, MAX_READ_SIZE, timeout)
            finally:
                with self._state:
                    self._can_interrupt = False
                    interrupted = _HAS_INTERRUPTS and _lib.hid_is_read_interrupted(self._dev)
                    if interrupted:
                        _lib.hid_read_clear_interrupt(self._dev)
            # A disconnect can race with the interrupt. Reserve the handle through
            # one nonblocking retry, but keep the condition free for shutdown.
            if n < 0 and interrupted:
                n = _lib.hid_read_timeout(self._dev, buf, MAX_READ_SIZE, 0)
            if n < 0:
                read_error = getattr(_lib, "hid_read_error", None)
                detail = (read_error and read_error(self._dev)) or _hid_err(self._dev)
                log.debug(f"hid_read_timeout failed: {detail}")
                raise TransportError(f"hid_read_timeout failed: {detail}")
            return bytes(buf[:n]) if n else None
        finally:
            with self._state:
                self._reading = False
                self._state.notify_all()

    def write(self, msg: bytes) -> None:
        """Write one HID packet (first byte must be the report ID)."""
        with self._exclusive():
            self._write_locked(msg)

    def _write_locked(self, msg: bytes) -> None:
        if self._dev is None:
            raise TransportError("write on closed transport")
        buf = (ctypes.c_ubyte * len(msg))(*msg)
        n = _lib.hid_write(self._dev, buf, len(msg))
        if n < 0:
            raise TransportError(f"hid_write failed: {_hid_err(self._dev)}")

    def write_output_report(self, msg: bytes) -> None:
        """Write via HidD_SetOutputReport (control pipe).

        Uses GATT Write With Response on BT — more reliable than WriteFile
        (GATT Write Without Response). Falls back to hid_write if hidapi < 0.15.
        """
        with self._exclusive():
            if _hid_send_output_report is None:
                self._write_locked(msg)
                return
            if self._dev is None:
                raise TransportError("write_output_report on closed transport")
            buf = (ctypes.c_ubyte * len(msg))(*msg)
            n = _hid_send_output_report(self._dev, buf, len(msg))
            if n < 0:
                raise TransportError(f"hid_send_output_report failed: {_hid_err(self._dev)}")

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def close(self) -> None:
        with self._exclusive():
            self._close_locked()

    def __repr__(self) -> str:
        return f"HIDTransport(kind={self._kind!r}, path={self._path!r})"
