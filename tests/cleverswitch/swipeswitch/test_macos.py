import ctypes
import plistlib
from unittest.mock import MagicMock

import pytest

from cleverswitch.model.config.modifier import Modifier
from cleverswitch.model.config.swipe_direction import SwipeDirection
from cleverswitch.model.config.swipe_switch_config import SwipeSwitchConfig
from cleverswitch.swipeswitch.macos.hid_loop import HidLoop
from cleverswitch.swipeswitch.macos.iohid import BUTTON, DESKTOP, IOHID, KEYBOARD, Value, X, Y
from cleverswitch.swipeswitch.swipe_detector import SwipeDetector
from cleverswitch.swipeswitch.swipe_sink import SwipeSink

CTRL = Value(1, 1, 1, KEYBOARD, 0xE0, False, 1)
UP = CTRL._replace(timestamp=3, amount=0)
MOVE = Value(2, 2, 1, DESKTOP, X, True, 200)
CLICK = MOVE._replace(page=BUTTON, usage=1, relative=False, amount=1)
NEUTRAL = Modifier.NONE, False


def _play(*batches, snapshots=(NEUTRAL,), cutoffs=None):
    directions = []
    cfg = SwipeSwitchConfig(
        enabled=True,
        modifiers=Modifier.CTRL,
        distance_counts=200,
        cooldown_ms=0,
        directions={SwipeDirection.RIGHT: 1, SwipeDirection.DOWN: 2},
    )
    source = MagicMock(spec=IOHID)
    source.snapshot.side_effect = snapshots
    if cutoffs is None:
        source.now.return_value = 0
    else:
        source.now.side_effect = cutoffs
    loop = HidLoop(source, SwipeSink(SwipeDetector(cfg), directions.append, lambda: False))
    data = iter([None, *batches])

    def read():
        try:
            return next(data)
        except StopIteration:
            loop.interrupt()
            return []

    source.read.side_effect = read
    loop.run()
    loop.close()
    source.interrupt.assert_called_once()
    source.close.assert_called_once()
    return directions


def test_classifies_both_axes_of_each_report_before_the_next_report_or_release():
    assert _play([CTRL, MOVE, MOVE._replace(usage=Y, amount=300), UP]) == [SwipeDirection.DOWN]
    assert _play([CTRL, MOVE, MOVE._replace(usage=Y, report=2, amount=300)]) == [SwipeDirection.RIGHT]


def test_ignores_absolute_motion_scroll_and_non_modifier_keys():
    assert not _play([CTRL, MOVE._replace(relative=False), MOVE._replace(usage=0x38)])
    assert not _play([CTRL._replace(usage=4), MOVE])


def test_buttons_and_extra_modifiers_cancel_even_if_released_before_next_motion():
    assert not _play([CTRL, MOVE, CLICK], [CLICK._replace(amount=0)], [MOVE])
    assert not _play([CTRL], [CTRL._replace(usage=0xE1)], [UP._replace(usage=0xE1)], [MOVE])


def test_combines_keyboards_but_keeps_mouse_displacement_separate():
    half = MOVE._replace(timestamp=4, amount=100)
    start = [CTRL, CTRL._replace(device=3), UP, half, half._replace(device=4)]
    assert not _play(start)
    assert _play(start, [half]) == [SwipeDirection.RIGHT]


def test_late_correction_from_another_pointer_is_not_discarded():
    assert not _play(
        [CTRL._replace(timestamp=1)],
        [MOVE._replace(timestamp=2, amount=150), MOVE._replace(device=3, timestamp=4, amount=1)],
        [MOVE._replace(timestamp=3, amount=-100), MOVE._replace(timestamp=5, amount=50)],
    )


def test_groups_consecutive_reports_per_device_without_merging_around_another_report_id():
    motion = MOVE._replace(timestamp=4, report=1, amount=100)
    button = CLICK._replace(timestamp=4, report=2)
    assert not _play([CTRL._replace(timestamp=1)], [motion, button, motion])


def test_motion_queued_before_the_modifier_does_not_count():
    assert not _play([CTRL._replace(timestamp=10)], [MOVE], [MOVE._replace(timestamp=11, amount=1)])


def test_delayed_ctrl_release_does_not_switch_after_release():
    assert not _play(
        [CTRL._replace(timestamp=1)],
        [MOVE._replace(timestamp=4), UP._replace(timestamp=3)],
    )


def test_delayed_motion_after_release_dispatch_still_switches():
    assert _play(
        [CTRL._replace(timestamp=1)],
        [UP._replace(timestamp=4), MOVE._replace(timestamp=3)],
    ) == [SwipeDirection.RIGHT]


def test_stale_control_reconciles_instead_of_arming():
    assert not _play(
        [CTRL._replace(timestamp=10), UP._replace(timestamp=20)],
        [CTRL._replace(timestamp=5)],
        [MOVE._replace(timestamp=21)],
        snapshots=(NEUTRAL, NEUTRAL),
    )


def test_startup_discards_historical_queued_press_motion_and_release():
    assert _play(
        [
            CTRL._replace(timestamp=40),
            MOVE._replace(timestamp=50),
            UP._replace(timestamp=60),
        ],
        [MOVE._replace(timestamp=101)],
        [CTRL._replace(timestamp=102), MOVE._replace(timestamp=103)],
        cutoffs=[100],
    ) == [SwipeDirection.RIGHT]


def test_hotplug_discards_historical_queued_press_motion_and_release():
    assert _play(
        None,
        [CTRL._replace(timestamp=150)],
        [MOVE._replace(timestamp=160)],
        [UP._replace(timestamp=170)],
        [MOVE._replace(timestamp=201)],
        [CTRL._replace(timestamp=202), MOVE._replace(timestamp=203)],
        snapshots=(NEUTRAL, NEUTRAL),
        cutoffs=[100, 200],
    ) == [SwipeDirection.RIGHT]


@pytest.mark.parametrize("held", [(Modifier.CTRL, False), (Modifier.NONE, True)])
def test_startup_and_hotplug_discard_motion_until_a_fresh_press(held):
    assert _play(
        [CTRL, MOVE],
        [UP],
        [CTRL, MOVE._replace(amount=150)],
        None,
        [MOVE],
        [UP],
        [MOVE],
        [CTRL._replace(timestamp=4), MOVE._replace(timestamp=5)],
        snapshots=(held, held, NEUTRAL, held, held, NEUTRAL),
    ) == [SwipeDirection.RIGHT]


@pytest.fixture
def frameworks(mocker):
    quartz = mocker.patch("cleverswitch.swipeswitch.macos.iohid.Quartz").return_value
    quartz.open_run_loop.return_value = (4, 5)
    quartz.held_flags.return_value = 0
    quartz.button_down.return_value = False
    cf, io, mach = MagicMock(), MagicMock(), MagicMock()
    cf.CFRunLoopRunInMode.return_value = 3  # kCFRunLoopRunTimedOut
    mach.mach_absolute_time.return_value = 100
    mocker.patch.object(ctypes, "CDLL", side_effect=[cf, io, mach])
    io.IOHIDManagerCreate.return_value = 42
    io.IOHIDManagerOpen.return_value = 0
    return quartz, cf, io, mach


def test_composite_devices_match_once_across_desktop_usages(frameworks):
    _, cf, _, _ = frameworks
    source = IOHID()
    rules = plistlib.loads(cf.CFDataCreate.call_args_list[0].args[1])
    assert rules == [{"DeviceUsagePairs": [{"DeviceUsagePage": 1, "DeviceUsage": u} for u in (1, 2, 6, 7)]}]
    source.close()


def test_native_callbacks_copy_signed_deltas_reset_on_unplug_and_surface_errors(frameworks):
    quartz, cf, io, mach = frameworks
    source = IOHID()
    rules = [plistlib.loads(call.args[1]) for call in cf.CFDataCreate.call_args_list]
    assert {"UsagePage": 7, "Usage": 0xE0} in rules[1]
    io.IOHIDManagerOpen.assert_called_once_with(42, 0)
    receive = io.IOHIDManagerRegisterInputValueCallback.call_args.args[1]
    remove = io.IOHIDManagerRegisterDeviceRemovalCallback.call_args.args[1]
    io.IOHIDElementGetDevice.return_value = 2
    io.IOHIDValueGetTimeStamp.return_value = 2
    io.IOHIDElementGetReportID.return_value = 1
    io.IOHIDElementGetUsagePage.return_value = DESKTOP
    io.IOHIDElementGetUsage.return_value = X
    io.IOHIDElementIsRelative.return_value = True
    io.IOHIDValueGetIntegerValue.return_value = -250
    assert source.read() is None
    assert source.snapshot() == NEUTRAL
    assert source.now() == mach.mach_absolute_time.return_value
    receive(None, 0, 2, 123)
    assert source.read() == [MOVE._replace(amount=-250)]
    receive(None, 0, 2, 123)
    remove(None, 0, 42, 2)
    assert source.read() is None
    assert source.read() == []
    receive(None, -1, 2, None)
    with pytest.raises(OSError, match="Input Monitoring"):
        source.read()
    source.interrupt()
    quartz.wake_stop.assert_called_once()
    source.close()
    io.IOHIDManagerUnscheduleFromRunLoop.assert_called_once_with(42, 4, 5)
    quartz.close_run_loop.assert_called_once()
    cf.CFRelease.assert_called_with(42)


def test_read_collects_a_bounded_number_of_ready_sources(frameworks, mocker):
    from cleverswitch.swipeswitch.macos import iohid

    quartz, cf, io, _ = frameworks
    mocker.patch.object(iohid, "_DISPATCH_LIMIT", 2)
    source = IOHID()
    assert source.read() is None
    receive = io.IOHIDManagerRegisterInputValueCallback.call_args.args[1]
    io.IOHIDElementGetDevice.return_value = 2
    io.IOHIDValueGetTimeStamp.return_value = 2
    io.IOHIDElementGetReportID.return_value = 1
    io.IOHIDElementGetUsagePage.return_value = DESKTOP
    io.IOHIDElementGetUsage.return_value = X
    io.IOHIDElementIsRelative.return_value = True
    io.IOHIDValueGetIntegerValue.return_value = 5
    receive(None, 0, 2, 123)

    def run_available(*_args):
        receive(None, 0, 2, 123)
        return iohid._RUN_HANDLED_SOURCE

    cf.CFRunLoopRunInMode.side_effect = run_available
    assert len(source.read()) == 3
    assert quartz.run.call_count == 1
    assert cf.CFRunLoopRunInMode.call_count == 2
    source.close()


def test_failed_open_releases_native_resources(frameworks):
    quartz, cf, io, _ = frameworks
    io.IOHIDManagerOpen.return_value = -1
    with pytest.raises(OSError, match="Input Monitoring"):
        IOHID()
    io.IOHIDManagerClose.assert_called_once_with(42, 0)
    quartz.close_run_loop.assert_called_once()
    cf.CFRelease.assert_called_with(42)


def test_permission_revoked_during_reconnect_ends_the_attempt(frameworks):
    quartz, _, io, _ = frameworks
    source = IOHID()
    assert source.read() is None
    quartz.listen_access_granted.return_value = False
    io.IOHIDManagerRegisterDeviceMatchingCallback.call_args.args[1](None, 0, 42, 2)
    with pytest.raises(PermissionError, match="Input Monitoring"):
        source.read()
    source.close()
