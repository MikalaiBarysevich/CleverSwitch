import ctypes
import errno
import sys
from collections import deque

import pytest

if sys.platform != "linux":
    pytest.skip("Linux libevdev tests", allow_module_level=True)

from cleverswitch.swipeswitch.linux import libevdev  # noqa: E402
from cleverswitch.swipeswitch.linux.libevdev import EV_KEY, EV_REL, EV_SYN, SYN_DROPPED  # noqa: E402


class FakeLib:
    def __init__(self, responses):
        self.responses = deque(responses)
        self.calls = []
        self.flags = []
        self.libevdev_next_event = self._next_event

    def _next_event(self, handle, flags, event):
        self.calls.append(handle)
        self.flags.append(flags)
        status, *payload = self.responses.popleft()
        if payload and status >= 0:
            sec, usec, kind, code, value = payload[0]
            event._obj.sec = sec
            event._obj.usec = usec
            event._obj.type = kind
            event._obj.code = code
            event._obj.value = value
        return status


def make_evdev(responses):
    lib = FakeLib(responses)
    handle = ctypes.c_void_p(1)
    return libevdev.Evdev(lib, handle), lib, handle


def test_read_maps_normal_sync_eagain_and_retries_eintr():
    evdev, lib, handle = make_evdev(
        [
            (-errno.EINTR,),
            (0, (2, 3, EV_REL, libevdev.REL_X, 7)),
            (-errno.EAGAIN,),
            (libevdev._STATUS_SYNC, (0, 0, EV_SYN, SYN_DROPPED, 0)),
        ]
    )

    assert evdev.read() == libevdev.Event(2_000_003, EV_REL, libevdev.REL_X, 7)
    assert evdev.read() is None
    assert evdev.read() == libevdev.Event(0, EV_SYN, SYN_DROPPED, 0)
    assert lib.flags == [
        libevdev._READ_NORMAL,
        libevdev._READ_NORMAL,
        libevdev._READ_NORMAL,
        libevdev._READ_NORMAL,
    ]
    assert lib.calls == [handle] * 4


def test_read_propagates_fatal_errors():
    evdev, _, _ = make_evdev([(-errno.EIO,), (-errno.ENODEV,)])

    with pytest.raises(OSError, match="libevdev_next_event") as error:
        evdev.read()
    assert error.value.errno == errno.EIO

    with pytest.raises(OSError, match="libevdev_next_event") as error:
        evdev.read()
    assert error.value.errno == errno.ENODEV


@pytest.mark.parametrize(
    ("responses", "expected_flags"),
    [
        (
            [(libevdev._STATUS_SYNC,), (libevdev._STATUS_SYNC,), (-errno.EAGAIN,)],
            [libevdev._FORCE_SYNC, libevdev._READ_SYNC, libevdev._READ_SYNC],
        ),
        (
            [(libevdev._STATUS_SYNC,), (libevdev._STATUS_SYNC,), (0,)],
            [libevdev._FORCE_SYNC, libevdev._READ_SYNC, libevdev._READ_SYNC],
        ),
        (
            [(-errno.EINTR,), (libevdev._STATUS_SYNC,), (-errno.EAGAIN,)],
            [libevdev._FORCE_SYNC, libevdev._FORCE_SYNC, libevdev._READ_SYNC],
        ),
    ],
)
def test_sync_forces_then_consumes_sync_status_until_done(responses, expected_flags):
    evdev, lib, _ = make_evdev(responses)

    evdev.sync()

    assert lib.flags == expected_flags


def test_sync_propagates_fatal_error():
    evdev, _, _ = make_evdev([(libevdev._STATUS_SYNC,), (-errno.EIO,)])

    with pytest.raises(OSError, match="libevdev_next_event") as error:
        evdev.sync()
    assert error.value.errno == errno.EIO


def test_sync_propagates_fatal_error_during_force():
    evdev, lib, _ = make_evdev([(-errno.ENODEV,)])

    with pytest.raises(OSError, match="libevdev_next_event") as error:
        evdev.sync()
    assert error.value.errno == errno.ENODEV
    assert lib.flags == [libevdev._FORCE_SYNC]


def test_supports_held_and_close_delegate_to_library():
    lib = FakeLib([])
    lib.libevdev_has_event_code = lambda handle, kind, code: kind == EV_KEY and code == 1
    lib.libevdev_get_event_value = lambda handle, kind, code: kind == EV_KEY and code == 1
    lib.freed = []
    lib.libevdev_free = lambda handle: lib.freed.append(handle)
    handle = ctypes.c_void_p(1)
    evdev = libevdev.Evdev(lib, handle)

    assert evdev.supports(EV_KEY, 1)
    assert not evdev.supports(EV_REL, 1)
    assert evdev.held(1)
    evdev.close()
    assert lib.freed == [handle]
