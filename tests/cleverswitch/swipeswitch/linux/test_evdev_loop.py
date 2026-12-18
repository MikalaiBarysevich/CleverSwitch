import errno
import os
import sys
import threading
from collections import deque
from unittest.mock import Mock, call

import pytest

from cleverswitch.model.config.modifier import Modifier

if sys.platform != "linux":
    pytest.skip("Linux evdev tests", allow_module_level=True)

import fcntl  # noqa: E402

from cleverswitch.swipeswitch.linux import evdev_loop, libevdev  # noqa: E402

CTRL, RIGHTCTRL, ALT, BTN = 29, 97, 56, 0x110


class FakeEvdev:
    def __init__(self, *, keys=(), relative=False, held=()):
        self.keys = set(keys)
        self.relative = relative
        self.pressed = set(held)
        self.events = deque()
        self.sync_count = 0
        self.closed = False

    def supports(self, kind, code):
        return (kind == libevdev.EV_KEY and code in self.keys) or (kind == libevdev.EV_REL and self.relative)

    def held(self, code):
        return code in self.pressed

    def read(self):
        if not self.events:
            return None
        event = self.events.popleft()
        if isinstance(event, OSError):
            raise event
        if event.type == libevdev.EV_KEY and event.value in (0, 1):
            if event.value:
                self.pressed.add(event.code)
            else:
                self.pressed.discard(event.code)
        return event

    def sync(self):
        self.sync_count += 1

    def close(self):
        self.closed = True

    def frame(self, timestamp, *events):
        self.events.extend(libevdev.Event(timestamp, *event) for event in events)
        self.events.append(libevdev.Event(timestamp, libevdev.EV_SYN, libevdev.SYN_REPORT, 0))


class FakeChanges:
    def filenos(self):
        return ()

    def read(self, _readable):
        return evdev_loop.Change.NONE

    def refresh(self):
        pass

    def close(self):
        pass


@pytest.fixture
def make_loop(monkeypatch, tmp_path):
    readers = {}
    loops = []

    def use_device(name, target, reader):
        path = tmp_path / name
        path.symlink_to(target)
        readers[os.stat(target).st_rdev] = reader

    def open_reader(fd):
        assert fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
        assert fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_NONBLOCK
        assert not os.get_inheritable(fd)
        return readers[os.fstat(fd).st_rdev]

    library = Mock(open=Mock(side_effect=open_reader))
    monkeypatch.setattr(evdev_loop, "Libevdev", lambda: library)
    monkeypatch.setattr(evdev_loop, "InputChanges", FakeChanges)
    monkeypatch.setattr(evdev_loop, "INPUT_DIR", str(tmp_path))
    monkeypatch.setattr(evdev_loop.time, "monotonic_ns", lambda: 10_000)

    def make():
        sink = Mock()
        loop = evdev_loop.EvdevLoop(sink, Modifier.CTRL)
        loops.append(loop)
        return loop, sink

    yield make, use_device, library

    for loop in loops:
        loop.close()


def dispatch(loop):
    loop._dispatch({node.fd for node in loop._nodes.values()})


def key(code, value):
    return libevdev.EV_KEY, code, value


def rel(axis, value):
    return libevdev.EV_REL, axis, value


def test_snapshot_discards_bootstrap_events_and_preserves_held_controls(make_loop):
    make, use_device, _ = make_loop
    keyboard = FakeEvdev(keys=(CTRL, ALT), held=(ALT,))
    mouse = FakeEvdev(keys=(BTN,), relative=True, held=(BTN,))
    keyboard.frame(11, key(CTRL, 1))
    keyboard.frame(12, key(CTRL, 0))
    mouse.frame(13, rel(libevdev.REL_X, 300))
    use_device("event0", "/dev/null", keyboard)
    use_device("event1", "/dev/zero", mouse)
    loop, sink = make()

    dispatch(loop)

    assert sink.mock_calls == [
        call.on_snapshot(Modifier.NONE, False, ready=False),
        call.on_snapshot(Modifier.ALT, True, ready=True),
    ]


def test_dispatch_orders_frames_and_delivers_each_control_transition(make_loop):
    make, use_device, _ = make_loop
    keyboard = FakeEvdev(keys=(CTRL,))
    mouse = FakeEvdev(keys=(BTN,), relative=True)
    use_device("event0", "/dev/zero", mouse)
    use_device("event1", "/dev/null", keyboard)
    loop, sink = make()
    dispatch(loop)
    sink.reset_mock()
    mouse.frame(20, rel(libevdev.REL_X, 100))  # equal to the arming press
    mouse.frame(21, rel(libevdev.REL_X, 30), rel(libevdev.REL_Y, -40), rel(8, 1))
    mouse.frame(22, rel(libevdev.REL_X, 500), key(BTN, 1), key(BTN, 0))
    mouse.frame(23, rel(libevdev.REL_Y, 15))
    keyboard.frame(20, key(CTRL, 1))
    keyboard.frame(21, key(CTRL, 2))  # repeat

    dispatch(loop)

    assert sink.mock_calls == [
        call.on_state(Modifier.CTRL, False),
        call.on_motion(0, 30, -40),
        call.on_state(Modifier.CTRL, True),
        call.on_state(Modifier.CTRL, False),
        call.on_motion(0, 0, 15),
    ]


def test_aggregate_keeps_modifier_down_until_both_devices_release(make_loop):
    make, use_device, _ = make_loop
    first = FakeEvdev(keys=(CTRL,), relative=True)
    second = FakeEvdev(keys=(RIGHTCTRL,))
    use_device("event0", "/dev/null", first)
    use_device("event1", "/dev/zero", second)
    loop, sink = make()
    dispatch(loop)
    sink.reset_mock()
    first.frame(20, key(CTRL, 1))
    second.frame(21, key(RIGHTCTRL, 1))
    first.frame(22, key(CTRL, 0))
    second.frame(23, key(RIGHTCTRL, 0))

    dispatch(loop)

    assert sink.mock_calls == [call.on_state(Modifier.CTRL, False), call.on_state(Modifier.NONE, False)]


def test_dropped_events_discard_the_batch_and_resnapshot(make_loop):
    make, use_device, _ = make_loop
    mouse = FakeEvdev(relative=True, keys=(BTN,))
    keyboard = FakeEvdev(keys=(CTRL,))
    use_device("event0", "/dev/zero", mouse)
    use_device("event1", "/dev/null", keyboard)
    loop, sink = make()
    dispatch(loop)
    keyboard.frame(20, key(CTRL, 1))
    dispatch(loop)
    sink.reset_mock()
    mouse.frame(21, rel(libevdev.REL_X, 300))
    mouse.frame(22, key(BTN, 1))
    keyboard.events.append(libevdev.Event(23, libevdev.EV_SYN, libevdev.SYN_DROPPED, 0))

    dispatch(loop)
    dispatch(loop)

    assert keyboard.sync_count == mouse.sync_count == 2
    assert sink.mock_calls == [
        call.on_snapshot(Modifier.NONE, False, ready=False),
        call.on_snapshot(Modifier.CTRL, True, ready=True),
    ]


def test_stale_motion_is_ignored_and_stale_control_reconciles(make_loop):
    make, use_device, _ = make_loop
    device = FakeEvdev(keys=(CTRL,), relative=True)
    use_device("event0", "/dev/null", device)
    loop, sink = make()
    dispatch(loop)
    device.frame(21, key(CTRL, 1))
    dispatch(loop)
    sink.reset_mock()
    device.frame(20, rel(libevdev.REL_X, 300))
    device.frame(20, key(CTRL, 0))

    dispatch(loop)
    dispatch(loop)

    assert sink.mock_calls == [
        call.on_snapshot(Modifier.NONE, False, ready=False),
        call.on_snapshot(Modifier.NONE, False, ready=True),
    ]


def test_earlier_motion_correction_from_another_pointer_after_live_ctrl_press(make_loop):
    make, use_device, _ = make_loop
    keyboard = FakeEvdev(keys=(CTRL,))
    first = FakeEvdev(keys=(BTN,), relative=True)
    second = FakeEvdev(keys=(BTN,), relative=True)
    use_device("event0", "/dev/null", keyboard)
    use_device("event1", "/dev/zero", first)
    use_device("event2", "/dev/full", second)
    loop, sink = make()
    dispatch(loop)
    keyboard.frame(20, key(CTRL, 1))
    dispatch(loop)
    sink.reset_mock()

    first.frame(21, rel(libevdev.REL_X, 150))
    second.frame(23, rel(libevdev.REL_X, 1))
    dispatch(loop)
    first.frame(22, rel(libevdev.REL_X, -100))
    first.frame(24, rel(libevdev.REL_X, 50))
    dispatch(loop)

    assert sink.mock_calls == [
        call.on_motion(1, 150, 0),
        call.on_motion(2, 1, 0),
        call.on_motion(1, -100, 0),
        call.on_motion(1, 50, 0),
    ]


def test_discovery_deduplicates_and_rechecks_permissions(make_loop, monkeypatch):
    make, use_device, library = make_loop
    device = FakeEvdev(keys=(CTRL,), relative=True)
    use_device("event0", "/dev/null", device)
    use_device("event1", "/dev/null", device)
    readable = False
    monkeypatch.setattr(evdev_loop.os, "access", lambda *args, **kwargs: readable)
    loop, sink = make()
    dispatch(loop)
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=False)
    library.open.assert_not_called()

    readable = True
    assert loop._rescan(force=False)
    dispatch(loop)
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=True)
    library.open.assert_called_once()

    readable = False
    assert loop._rescan(force=False)
    dispatch(loop)
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=False)
    assert device.closed


def test_read_error_reopens_without_hotplug_and_requires_a_fresh_snapshot(make_loop):
    make, use_device, library = make_loop
    old = FakeEvdev(keys=(CTRL, BTN), relative=True, held=(BTN,))
    use_device("event0", "/dev/null", old)
    loop, sink = make()
    dispatch(loop)
    sink.reset_mock()
    old.frame(20, rel(libevdev.REL_X, 300))
    old.events.append(OSError(errno.EIO, "transient"))
    recovered = FakeEvdev(keys=(CTRL, BTN), relative=True)
    recovered.frame(21, key(CTRL, 1))
    recovered.frame(22, rel(libevdev.REL_X, 400))
    library.open.side_effect = [recovered, FakeEvdev(keys=(CTRL,), relative=True)]

    dispatch(loop)
    loop._dispatch(set())
    assert old.closed
    assert recovered.sync_count == 1
    assert sink.mock_calls == [
        call.on_snapshot(Modifier.NONE, False, ready=False),
        call.on_snapshot(Modifier.CTRL, False, ready=True),
    ]

    recovered.frame(23, key(CTRL, 0))
    recovered.frame(24, key(CTRL, 1))
    recovered.frame(25, rel(libevdev.REL_X, 30))
    dispatch(loop)
    sink.on_motion.assert_called_once_with(1, 30, 0)
    recovered.events.append(OSError(errno.EIO, "another transient"))
    dispatch(loop)
    loop._dispatch(set())
    assert library.open.call_count == 3
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=True)


def test_persistent_read_errors_stop_after_one_retry_per_node_until_external_change(make_loop):
    make, use_device, library = make_loop
    keyboard = FakeEvdev(keys=(CTRL,))
    mouse = FakeEvdev(relative=True)
    use_device("event0", "/dev/null", keyboard)
    use_device("event1", "/dev/zero", mouse)
    loop, sink = make()
    dispatch(loop)
    retry_keyboard = FakeEvdev(keys=(CTRL,))
    retry_mouse = FakeEvdev(relative=True)
    library.open.side_effect = [retry_keyboard, retry_mouse]
    keyboard.events.append(OSError(errno.EIO, "failed"))
    dispatch(loop)
    loop._dispatch(set())  # An empty bootstrap drain must not replenish the retry.
    retry_keyboard.events.append(OSError(errno.EIO, "still failed"))
    dispatch(loop)
    mouse.events.append(OSError(errno.EIO, "failed"))
    retry_mouse.events.append(OSError(errno.EIO, "failed during bootstrap"))
    dispatch(loop)
    loop._dispatch(set())
    loop._dispatch(set())

    assert library.open.call_count == 4
    assert retry_keyboard.closed and retry_mouse.closed
    assert not loop._nodes and not loop._pending and not loop._reconciling
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=False)

    library.open.side_effect = [FakeEvdev(keys=(CTRL,)), FakeEvdev(relative=True)]
    assert loop._rescan(force=False)
    loop._dispatch(set())
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=True)


def test_unplug_waits_for_hotplug_and_reopens_with_new_identity(make_loop, tmp_path):
    make, use_device, library = make_loop
    old = FakeEvdev(keys=(CTRL,), relative=True, held=(CTRL,))
    use_device("event0", "/dev/null", old)
    loop, sink = make()
    dispatch(loop)
    sink.on_snapshot.assert_called_with(Modifier.CTRL, False, ready=True)
    old.frame(20, rel(libevdev.REL_X, 1))
    dispatch(loop)
    old_id = sink.on_motion.call_args.args[0]
    old.events.append(OSError(errno.ENODEV, "removed"))

    dispatch(loop)
    dispatch(loop)
    assert old.closed
    library.open.assert_called_once()
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=False)

    (tmp_path / "event0").unlink()
    replacement = FakeEvdev(keys=(CTRL,), relative=True)
    use_device("event0", "/dev/zero", replacement)
    assert loop._rescan(force=False)
    dispatch(loop)
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=True)
    replacement.frame(21, rel(libevdev.REL_Y, 3))
    dispatch(loop)
    assert sink.on_motion.call_args.args[0] != old_id


def test_buffered_events_are_revisited_and_partial_frames_are_preserved(make_loop, monkeypatch):
    make, use_device, _ = make_loop
    device = FakeEvdev(keys=(CTRL,), relative=True)
    use_device("event0", "/dev/null", device)
    loop, sink = make()
    dispatch(loop)
    monkeypatch.setattr(evdev_loop, "_EVENT_LIMIT", 2)
    device.frame(22, rel(libevdev.REL_X, 45), rel(libevdev.REL_Y, 60))

    dispatch(loop)
    sink.on_motion.assert_not_called()
    loop._dispatch(set())
    sink.on_motion.assert_called_once_with(0, 45, 60)


def fail_sync(reader, code=errno.EIO):
    def sync():
        reader.sync_count += 1
        raise OSError(code, "sync failed")

    reader.sync = sync


def test_startup_sync_errors_retry_once_and_wait_for_external_change(make_loop):
    make, use_device, library = make_loop
    keyboard = FakeEvdev(keys=(CTRL,))
    mouse = FakeEvdev(relative=True)
    retry_keyboard = FakeEvdev(keys=(CTRL,))
    retry_mouse = FakeEvdev(relative=True)
    for reader in (keyboard, mouse, retry_keyboard, retry_mouse):
        fail_sync(reader)
    use_device("event0", "/dev/null", keyboard)
    use_device("event1", "/dev/zero", mouse)
    library.open.side_effect = [keyboard, mouse, retry_keyboard, retry_mouse]

    loop, sink = make()

    assert library.open.call_count == 4
    assert keyboard.closed and mouse.closed and retry_keyboard.closed and retry_mouse.closed
    assert not loop._nodes and not loop._pending and loop._reconciling
    assert sink.mock_calls == [call.on_snapshot(Modifier.NONE, False, ready=False)]

    replacement_keyboard = FakeEvdev(keys=(CTRL,))
    replacement_mouse = FakeEvdev(relative=True)
    library.open.side_effect = [replacement_keyboard, replacement_mouse]
    assert loop._rescan(force=False)
    loop._dispatch(set())

    assert library.open.call_count == 6
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=True)


def test_sync_error_after_syn_dropped_retries_once_with_new_generation(make_loop):
    make, use_device, library = make_loop
    keyboard = FakeEvdev(keys=(CTRL,))
    mouse = FakeEvdev(relative=True)
    use_device("event0", "/dev/null", keyboard)
    use_device("event1", "/dev/zero", mouse)
    loop, sink = make()
    dispatch(loop)
    sink.reset_mock()
    fail_sync(keyboard)
    retry_keyboard = FakeEvdev(keys=(CTRL,))
    library.open.side_effect = [retry_keyboard]
    mouse.events.append(libevdev.Event(23, libevdev.EV_SYN, libevdev.SYN_DROPPED, 0))

    dispatch(loop)

    assert library.open.call_count == 3
    assert keyboard.closed and not retry_keyboard.closed
    assert retry_keyboard.sync_count == 1
    assert loop._reconciling and loop._pending
    loop._dispatch(set())
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=True)


def test_sync_enodev_waits_for_external_change_before_reopening(make_loop):
    make, use_device, library = make_loop
    keyboard = FakeEvdev(keys=(CTRL,))
    mouse = FakeEvdev(relative=True)
    use_device("event0", "/dev/null", keyboard)
    use_device("event1", "/dev/zero", mouse)
    loop, sink = make()
    dispatch(loop)
    fail_sync(keyboard, errno.ENODEV)
    mouse.events.append(libevdev.Event(23, libevdev.EV_SYN, libevdev.SYN_DROPPED, 0))

    dispatch(loop)
    loop._dispatch(set())

    assert library.open.call_count == 2
    assert keyboard.closed
    assert sink.on_snapshot.call_args.args == (Modifier.NONE, False)
    assert sink.on_snapshot.call_args.kwargs == {"ready": False}

    replacement = FakeEvdev(keys=(CTRL,))
    library.open.side_effect = [replacement]
    assert loop._rescan(force=False)
    loop._dispatch(set())
    assert library.open.call_count == 3
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=True)


def test_hotplugged_node_sync_error_retries_once(make_loop):
    make, use_device, library = make_loop
    mouse = FakeEvdev(relative=True)
    use_device("event0", "/dev/zero", mouse)
    loop, sink = make()
    dispatch(loop)
    assert sink.on_snapshot.call_args.kwargs == {"ready": False}
    keyboard = FakeEvdev(keys=(CTRL,))
    fail_sync(keyboard)
    retry_keyboard = FakeEvdev(keys=(CTRL,))
    use_device("event1", "/dev/null", keyboard)
    library.open.side_effect = [keyboard, retry_keyboard]

    assert loop._rescan(force=False)
    loop._dispatch(set())

    assert library.open.call_count == 3
    assert keyboard.closed and not retry_keyboard.closed
    assert retry_keyboard.sync_count == 1
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=True)


@pytest.mark.parametrize("live_events", [(rel(8, 1),), (key(30, 1), key(30, 0))])
def test_live_complete_report_replenishes_retry_including_scroll_and_typing(make_loop, live_events):
    make, use_device, library = make_loop
    keyboard = FakeEvdev(keys=(CTRL,))
    mouse = FakeEvdev(relative=True)
    use_device("event0", "/dev/null", keyboard)
    use_device("event1", "/dev/zero", mouse)
    loop, sink = make()
    dispatch(loop)
    retry_keyboard = FakeEvdev(keys=(CTRL,))
    library.open.side_effect = [retry_keyboard]
    keyboard.events.append(OSError(errno.EIO, "failed"))
    dispatch(loop)
    loop._dispatch(set())
    assert library.open.call_count == 3

    retry_keyboard.frame(20, *live_events)
    dispatch(loop)
    assert library.open.call_count == 3

    replacement = FakeEvdev(keys=(CTRL,))
    library.open.side_effect = [replacement]
    retry_keyboard.events.append(OSError(errno.EIO, "failed again"))
    dispatch(loop)

    assert library.open.call_count == 4
    assert retry_keyboard.closed
    assert replacement.sync_count == 1
    loop._dispatch(set())
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=True)


def test_bootstrap_complete_report_does_not_replenish_retry(make_loop):
    make, use_device, library = make_loop
    keyboard = FakeEvdev(keys=(CTRL,))
    mouse = FakeEvdev(relative=True)
    use_device("event0", "/dev/null", keyboard)
    use_device("event1", "/dev/zero", mouse)
    loop, sink = make()
    dispatch(loop)
    retry_keyboard = FakeEvdev(keys=(CTRL,))
    retry_keyboard.frame(15, rel(8, 1))
    library.open.side_effect = [retry_keyboard]
    keyboard.events.append(OSError(errno.EIO, "failed"))
    dispatch(loop)
    loop._dispatch(set())
    assert library.open.call_count == 3

    retry_keyboard.events.append(OSError(errno.EIO, "failed again"))
    dispatch(loop)

    assert library.open.call_count == 3
    assert retry_keyboard.closed
    loop._dispatch(set())


@pytest.mark.parametrize("all_nodes_readable", [True, False])
def test_release_arriving_during_mouse_collection_is_ordered_before_later_motion(make_loop, all_nodes_readable):
    make, use_device, _ = make_loop
    keyboard = FakeEvdev(keys=(CTRL,), held=(CTRL,))
    mouse = FakeEvdev(relative=True)
    use_device("event0", "/dev/null", keyboard)
    use_device("event1", "/dev/zero", mouse)
    loop, sink = make()
    dispatch(loop)
    sink.reset_mock()
    mouse.frame(21, rel(libevdev.REL_X, 100))
    mouse.frame(23, rel(libevdev.REL_X, 110))
    read = mouse.read

    def read_and_release():
        event = read()
        if not released:
            released.append(True)
            keyboard.frame(22, key(CTRL, 0))
        return event

    released = []
    mouse.read = read_and_release
    if all_nodes_readable:
        dispatch(loop)
    else:
        mouse_fd = next(node.fd for node in loop._nodes.values() if node.reader is mouse)
        loop._dispatch({mouse_fd})

    assert sink.mock_calls == [
        call.on_motion(1, 100, 0),
        call.on_state(Modifier.NONE, False),
        call.on_motion(1, 110, 0),
    ]


def test_empty_startup_reports_unready_and_blocking_poll_is_interruptible(make_loop):
    make, _, _ = make_loop
    loop, sink = make()
    initialized = threading.Event()
    sink.on_snapshot.side_effect = lambda *args, **kwargs: initialized.set()
    thread = threading.Thread(target=loop.run, daemon=True)
    thread.start()
    try:
        assert initialized.wait(1)
    finally:
        loop.interrupt()
        loop.interrupt()
        thread.join(1)
    assert not thread.is_alive()
    sink.on_snapshot.assert_called_with(Modifier.NONE, False, ready=False)
