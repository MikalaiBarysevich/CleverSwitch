import ctypes
import errno
import os
import time
from dataclasses import dataclass

EV_SYN = 0
EV_KEY = 1
EV_REL = 2
SYN_REPORT = 0
SYN_DROPPED = 3
REL_X = 0
REL_Y = 1

_READ_SYNC = 1
_READ_NORMAL = 2
_FORCE_SYNC = 4
_STATUS_SYNC = 1


@dataclass(frozen=True)
class Event:
    timestamp: int  # CLOCK_MONOTONIC, in microseconds
    type: int
    code: int
    value: int


class _InputEvent(ctypes.Structure):
    _fields_ = [
        ("sec", ctypes.c_long),
        ("usec", ctypes.c_long),
        ("type", ctypes.c_uint16),
        ("code", ctypes.c_uint16),
        ("value", ctypes.c_int32),
    ]


class Libevdev:
    """Load the optional shared library only when the Linux swipe reader starts."""

    def __init__(self) -> None:
        lib = ctypes.CDLL("libevdev.so.2")
        pointer = ctypes.c_void_p
        lib.libevdev_new_from_fd.argtypes = [ctypes.c_int, ctypes.POINTER(pointer)]
        lib.libevdev_new_from_fd.restype = ctypes.c_int
        lib.libevdev_free.argtypes = [pointer]
        lib.libevdev_free.restype = None
        lib.libevdev_set_clock_id.argtypes = [pointer, ctypes.c_int]
        lib.libevdev_set_clock_id.restype = ctypes.c_int
        lib.libevdev_has_event_code.argtypes = [pointer, ctypes.c_uint, ctypes.c_uint]
        lib.libevdev_has_event_code.restype = ctypes.c_int
        lib.libevdev_get_event_value.argtypes = [pointer, ctypes.c_uint, ctypes.c_uint]
        lib.libevdev_get_event_value.restype = ctypes.c_int
        lib.libevdev_next_event.argtypes = [pointer, ctypes.c_uint, ctypes.POINTER(_InputEvent)]
        lib.libevdev_next_event.restype = ctypes.c_int
        self._lib = lib

    def open(self, fd: int) -> "Evdev":
        handle = ctypes.c_void_p()
        _check(self._lib.libevdev_new_from_fd(fd, ctypes.byref(handle)), "libevdev_new_from_fd")
        try:
            _check(self._lib.libevdev_set_clock_id(handle, time.CLOCK_MONOTONIC), "libevdev_set_clock_id")
        except BaseException:
            self._lib.libevdev_free(handle)
            raise
        return Evdev(self._lib, handle)


class Evdev:
    """A libevdev context. The caller retains ownership of its fd."""

    def __init__(self, lib: ctypes.CDLL, handle: ctypes.c_void_p) -> None:
        self._lib = lib
        self._handle = handle
        self._event = _InputEvent()

    def supports(self, kind: int, code: int) -> bool:
        return bool(self._lib.libevdev_has_event_code(self._handle, kind, code))

    def held(self, code: int) -> bool:
        return bool(self._lib.libevdev_get_event_value(self._handle, EV_KEY, code))

    def read(self) -> Event | None:
        status = self._next(_READ_NORMAL)
        if status == -errno.EAGAIN:
            return None
        if status == _STATUS_SYNC:
            return Event(0, EV_SYN, SYN_DROPPED, 0)
        event = self._event
        return Event(event.sec * 1_000_000 + event.usec, event.type, event.code, event.value)

    def sync(self) -> None:
        # Consume synthetic deltas only inside libevdev; they are never live input.
        self._next(_FORCE_SYNC)
        while self._next(_READ_SYNC) == _STATUS_SYNC:
            pass

    def close(self) -> None:
        self._lib.libevdev_free(self._handle)

    def _next(self, flags: int) -> int:
        while (status := self._lib.libevdev_next_event(self._handle, flags, ctypes.byref(self._event))) == -errno.EINTR:
            pass
        if status != -errno.EAGAIN:
            _check(status, "libevdev_next_event")
        return status


def _check(status: int, operation: str) -> None:
    if status < 0:
        raise OSError(-status, f"{operation}: {os.strerror(-status)}")
