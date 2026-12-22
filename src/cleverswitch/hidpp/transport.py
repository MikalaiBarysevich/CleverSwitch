"""Low-level HID device access — direct ctypes binding to libhidapi.

Platform-specific library loading:
  Linux   → libhidapi-hidraw.so.0  (hidraw backend, non-exclusive — no kernel driver detach)
  macOS   → libhidapi.dylib        (IOHIDManager)
  Windows → hidapi.dll             (SetupAPI — located next to the cython-hidapi hid.pyd)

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
    "libhidapi-0.dll",  # Windows: bundled with cython-hidapi (pip install hidapi)
]

# ── Load the library ──────────────────────────────────────────────────────────

# Python 3.8+ on Windows no longer searches PATH / CWD for DLLs by default.
# Add the Scripts directory (where cleverswitch.exe lives) to the DLL search path.
if _SYSTEM == SYSTEM_WINDOWS:
    _scripts_dir = os.path.join(sys.prefix, "Scripts")
    if os.path.isdir(_scripts_dir):
        os.add_dll_directory(_scripts_dir)
    # PyInstaller bundles files into a temp _MEIPASS directory
    _meipass = getattr(sys, "_MEIPASS", None)
    if _meipass and os.path.isdir(_meipass):
        os.add_dll_directory(_meipass)

# The macOS and Linux release binaries bundle libhidapi into _MEIPASS (see scripts/*/build.sh).
# ctypes.CDLL does not search there, so try the bundled copy before any system install.
_BUNDLED_LIB = {SYSTEM_MACOS: "libhidapi.dylib", SYSTEM_LINUX: "libhidapi-hidraw.so.0"}.get(_SYSTEM)
_meipass = getattr(sys, "_MEIPASS", None)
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
        SYSTEM_WINDOWS: "pip install hidapi",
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
    """Version of the loaded hidapi. Reported in --version and the log header — issue #108 hinged
    on which build shipped, and the bundled DLL is not pinned."""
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

# Bounded read poll. The handle lock is released between polls, so an outbound write never queues
# behind an idle reader. Worst-case added host-switch latency is one poll; in the common case the
# read has just returned the ES-key notification and releases the lock immediately.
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
        # Serializes every hidapi call on this handle. The reader thread, the write topic's drain
        # thread and (at shutdown) the discovery thread all reach the same hid_device*; without
        # this, a write can land inside hid_close's free. Plain Lock, never RLock — the _locked
        # helpers below exist so no public method ever re-enters.
        self._lock = threading.Lock()
        with self._lock:
            self._open_locked()
        log.debug(f"Opened {kind} path={path}")

    # ── sync I/O (used by discovery / protocol layer) ─────────────────────────

    def _open_locked(self) -> None:
        with _autorelease_pool():
            self._dev = _lib.hid_open_path(self._path)
            if not self._dev:
                self._dev = None
                raise OSError(_hid_err())

    def _close_locked(self) -> None:
        if self._dev is not None:
            with _autorelease_pool():
                _lib.hid_close(self._dev)
                self._dev = None

    def try_open(self) -> None:
        with self._lock:
            self._open_locked()

    def try_reopen(self) -> None:
        with self._lock:
            self._close_locked()
            self._open_locked()

    def read(self, timeout: int = _READ_POLL_MS) -> bytes | None:
        """Block for up to *timeout* ms waiting for one HID packet.

        timeout=0  → non-blocking (return None immediately if no data)
        timeout=-1 → block until data arrives (holds the handle lock for that whole time)
        timeout>0  → wait at most *timeout* ms

        Returns None on timeout. Raises TransportError on device error.
        """
        with self._lock:
            if self._dev is None:
                log.warning("read on closed transport")
                raise TransportError("read on closed transport")
            buf = (ctypes.c_ubyte * MAX_READ_SIZE)()
            n = _lib.hid_read_timeout(self._dev, buf, MAX_READ_SIZE, timeout)
            if n < 0:
                # One read of the per-device error string — it is freed and re-duped by any
                # concurrent hidapi call, so never sample it twice for one failure.
                err = _hid_err(self._dev)
                log.debug(f"hid_read_timeout failed: {err}")
                raise TransportError(f"hid_read_timeout failed: {err}")
            return bytes(buf[:n]) if n > 0 else None

    def write(self, msg: bytes) -> None:
        """Write one HID packet (first byte must be the report ID)."""
        with self._lock:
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
        with self._lock:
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
        with self._lock:
            self._close_locked()

    def __repr__(self) -> str:
        return f"HIDTransport(kind={self._kind!r}, path={self._path!r})"
