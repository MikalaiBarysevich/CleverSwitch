from unittest.mock import MagicMock

import pytest

from cleverswitch.edgeswitch.edge_detector import EdgeDetector
from cleverswitch.edgeswitch.edge_sink import EdgeSink
from cleverswitch.edgeswitch.windows.raw_input_loop import RawInputLoop
from cleverswitch.edgeswitch.windows.user32 import (
    MOUSE_MOVE_ABSOLUTE,
    RI_KEY_BREAK,
    RI_KEY_E0,
    WM_INPUT,
    WM_INPUT_DEVICE_CHANGE,
    WM_WTSSESSION_CHANGE,
    RawKeyboard,
    RawMouse,
)
from cleverswitch.model.config.edge import Edge
from cleverswitch.model.config.modifier import Modifier
from cleverswitch.model.config.swipe_direction import SwipeDirection
from cleverswitch.model.config.swipe_switch_config import SwipeSwitchConfig
from cleverswitch.swipeswitch.swipe_detector import SwipeDetector
from cleverswitch.swipeswitch.swipe_sink import SwipeSink

WM_TIMER = 0x0113
CTRL = 0x11
SHIFT = 0x10
LEFT_DOWN = 0x0001
LEFT_UP = 0x0002
X2_DOWN = 0x0100
X2_UP = 0x0200
DESKTOP_SWITCH = object()


class FakeUser32:
    """Replays (result, message, pending_after, keys, cursor, payload) steps."""

    def __init__(self, steps=(), screen=(0, 0, 1920, 1080), fail_open=None, *, keys=(), pending=False):
        self.steps = list(steps)
        self.screen = screen
        self.fail_open = fail_open
        self.calls = []
        self.keys = set(keys)
        self.cursor = (900, 500)
        self._pending = pending
        self._payload = None
        self.cursor_reads = 0
        self.device_notifications = False
        self.transition_handler = None

    def use_per_monitor_dpi(self):
        self.calls.append("dpi")

    def current_thread_id(self):
        return 77

    def open_sink_window(self, *, device_notifications=False, transition_handler=None):
        self.calls.append("open")
        self.device_notifications = device_notifications
        self.transition_handler = transition_handler
        if self.fail_open:
            raise self.fail_open

    def close_sink_window(self):
        self.calls.append("close")

    def next_message(self):
        while self.steps:
            result, message, pending, keys, cursor, self._payload = self.steps.pop(0)
            self._pending = pending
            self.keys = set(keys)
            self.cursor = cursor
            if message is DESKTOP_SWITCH:
                assert self.transition_handler is not None
                self.transition_handler()
                continue
            return result, message
        return 0, 0

    def read_raw_input(self):
        self.calls.append(("read", self._payload))
        if isinstance(self._payload, OSError):
            raise self._payload
        return self._payload

    def removed_device(self):
        return self._payload

    def dispatch(self):
        self.calls.append("dispatch")

    def raw_input_pending(self):
        return self._pending

    def post_quit(self, thread_id):
        self.calls.append(("quit", thread_id))

    def cursor_pos(self):
        self.cursor_reads += 1
        return self.cursor

    def key_down(self, vk):
        return vk in self.keys

    def input_desktop_active(self):
        return True

    def virtual_screen(self):
        return self.screen


def _loop(fake):
    detector = EdgeDetector(frozenset({Edge.LEFT}), Modifier.CTRL, 0, clock=lambda: 0.0)
    publish = MagicMock()
    build = RawInputLoop.factory(lambda: fake, lambda: detector)
    return build(publish, lambda: False), publish


def _input(keys=(), cursor=(900, 500), pending=False, report=None):
    return (1, WM_INPUT, pending, keys, cursor, report)


def test_sets_dpi_awareness_before_opening_the_window():
    fake = FakeUser32()
    _loop(fake)
    assert fake.calls == ["dpi", "open"]
    assert not fake.device_notifications


def test_window_failure_propagates():
    with pytest.raises(OSError, match="denied"):
        _loop(FakeUser32(fail_open=OSError("denied")))


def test_ctrl_and_move_onto_the_edge_publishes():
    fake = FakeUser32([_input({CTRL}, (900, 500)), _input({CTRL}, (0, 500))])
    loop, publish = _loop(fake)

    loop.run()

    publish.assert_called_once_with(Edge.LEFT)


def test_a_burst_is_evaluated_once_when_the_queue_drains():
    fake = FakeUser32([_input({CTRL}, (900, 500), pending=True), _input({CTRL}, (0, 500), pending=True)])
    loop, publish = _loop(fake)

    loop.run()

    assert fake.cursor_reads == 0
    publish.assert_not_called()


def test_cursor_is_not_read_without_the_modifier():
    fake = FakeUser32([_input((), (900, 500)), _input((), (0, 500))])
    loop, publish = _loop(fake)

    loop.run()

    assert fake.cursor_reads == 0
    publish.assert_not_called()


def test_non_input_messages_are_dispatched_only():
    fake = FakeUser32([(1, WM_TIMER, False, {CTRL}, (900, 500), None)])
    loop, _ = _loop(fake)

    loop.run()

    assert fake.calls.count("dispatch") == 1
    assert fake.cursor_reads == 0


def test_held_button_blocks():
    fake = FakeUser32([_input({CTRL, 0x01}, (900, 500)), _input({CTRL, 0x01}, (0, 500))])
    loop, publish = _loop(fake)
    loop.run()
    publish.assert_not_called()


def test_secure_desktop_or_empty_screen_is_skipped():
    fake = FakeUser32([_input({CTRL}, None), _input({CTRL}, (900, 500))], screen=(0, 0, 0, 0))
    loop, publish = _loop(fake)
    loop.run()
    publish.assert_not_called()


def test_get_message_error_raises():
    loop, _ = _loop(FakeUser32([(-1, 0, False, (), None, None)]))
    with pytest.raises(OSError, match="GetMessageW"):
        loop.run()


def test_interrupt_posts_quit_to_the_loop_thread_and_close_destroys_the_window():
    fake = FakeUser32()
    loop, _ = _loop(fake)
    loop.interrupt()
    loop.close()
    assert ("quit", 77) in fake.calls
    assert fake.calls[-1] == "close"


def test_two_builds_do_not_share_detector_state():
    from cleverswitch.edgeswitch.backend_factory import _detector_factory
    from cleverswitch.model.config.edge_switch_config import EdgeSwitchConfig

    factory = RawInputLoop.factory(lambda: FakeUser32(), _detector_factory(EdgeSwitchConfig(edges={Edge.LEFT: 0})))
    first, second = factory(MagicMock(), lambda: False), factory(MagicMock(), lambda: False)
    assert first._sink._detector is not second._sink._detector


def _swipe_fake(steps, *, modifiers=Modifier.CTRL, keys=(), pending=False):
    fake = FakeUser32(steps, keys=keys, pending=pending)
    cfg = SwipeSwitchConfig(
        modifiers=modifiers, distance_counts=100, cooldown_ms=0, directions={SwipeDirection.LEFT: 1}
    )
    sink = SwipeSink(SwipeDetector(cfg), lambda direction: fake.calls.append(direction), lambda: False)
    return fake, sink


def _ctrl(device=1, flags=0, *, keys=(CTRL,), pending=False):
    return _input(keys, (0, 500), pending, RawKeyboard(device, CTRL, 0x1D, flags))


def _move(dx, *, dy=0, device=2, flags=0, buttons=0, keys=(CTRL,), pending=False):
    return _input(keys, (0, 500), pending, RawMouse(device, flags, buttons, dx, dy))


def _removed(device, *, keys=(CTRL,), pending=False):
    return (1, WM_INPUT_DEVICE_CHANGE, pending, keys, (0, 500), device)


def _session_transition(*, keys=(), cursor=(900, 500), pending=False):
    return (1, WM_WTSSESSION_CHANGE, pending, keys, cursor, None)


def _desktop_transition(*, keys=(), cursor=(900, 500), pending=False):
    return (None, DESKTOP_SWITCH, pending, keys, cursor, None)


def _transition(source, *, keys=(), cursor=(900, 500), pending=False):
    make = _session_transition if source == "session" else _desktop_transition
    return make(keys=keys, cursor=cursor, pending=pending)


def _swipe_reports(steps, **kwargs):
    fake, sink = _swipe_fake(steps, **kwargs)
    RawInputLoop(fake, None, sink).run()
    return [fake.calls[i - 1][1] for i, call in enumerate(fake.calls) if call is SwipeDirection.LEFT]


def test_swipe_reads_before_dispatch_and_edge_samples_at_burst_end_on_the_same_window():
    ctrl = RawKeyboard(1, CTRL, 0x1D, 0)
    mouse = RawMouse(2, 0, 0, -100, 0)
    stop = RawMouse(2, 0, 0, 0, 0)
    fake, swipe_sink = _swipe_fake(
        [
            _input({CTRL}, (100, 500), report=ctrl),
            _input({CTRL}, (0, 500), pending=True, report=mouse),
            _input({CTRL}, (0, 500), report=stop),
        ]
    )
    edge = EdgeSink(
        EdgeDetector(frozenset({Edge.LEFT}), Modifier.CTRL, 0),
        lambda direction: fake.calls.append(("edge", direction)),
        lambda: False,
    )
    RawInputLoop(fake, edge, swipe_sink).run()

    assert fake.device_notifications
    assert fake.cursor_reads == 2
    assert fake.calls == [
        "dpi",
        "open",
        ("read", ctrl),
        "dispatch",
        ("read", mouse),
        SwipeDirection.LEFT,
        "dispatch",
        ("read", stop),
        "dispatch",
        ("edge", Edge.LEFT),
    ]


def test_pinned_cursor_swipes_use_signed_relative_counts_per_pointer():
    fake, sink = _swipe_fake(
        [
            _ctrl(pending=True),
            _move(-60, pending=True),
            _move(-50, device=3, pending=True),
            _move(-200, flags=MOUSE_MOVE_ABSOLUTE, pending=True),
            _move(-200, device=0, pending=True),
            _move(20, pending=True),
            _move(-60, dy=100, flags=0x08, pending=True),  # MOUSE_MOVE_NOCOALESCE; horizontal wins the tie.
            _ctrl(flags=RI_KEY_BREAK, keys=()),
        ]
    )
    RawInputLoop(fake, None, sink).run()

    assert fake.cursor_reads == 0
    assert fake.calls.count(SwipeDirection.LEFT) == 1
    assert fake.calls[fake.calls.index(SwipeDirection.LEFT) - 1] == ("read", RawMouse(2, 0x08, 0, -60, 100))


@pytest.mark.parametrize(("second_device", "second_flags"), [(1, RI_KEY_E0), (3, 0)])
def test_both_ctrl_keys_must_release_even_with_repeat(second_device, second_flags):
    steps = [
        _ctrl(),
        _ctrl(second_device, second_flags),
        _move(-101),
        _ctrl(flags=RI_KEY_BREAK),
        _ctrl(),
        _ctrl(),  # Autorepeat must not arm.
        _move(-100),
        _ctrl(flags=RI_KEY_BREAK),
        _ctrl(second_device, second_flags | RI_KEY_BREAK, keys=()),
        _ctrl(),
        _move(-102),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -101, 0), RawMouse(2, 0, 0, -102, 0)]


def test_shift_uses_scan_code_and_ignores_extended_companion_reports():
    steps = [
        _input(report=RawKeyboard(1, SHIFT, 0x2A, RI_KEY_E0)),
        _move(-100),
        _input(report=RawKeyboard(1, SHIFT, 0x36, 0)),
        _input(report=RawKeyboard(1, SHIFT, 0x2A, RI_KEY_BREAK)),
        _move(-101),
    ]
    assert _swipe_reports(steps, modifiers=Modifier.SHIFT) == [RawMouse(2, 0, 0, -101, 0)]


def test_button_reports_cancel_before_motion_even_if_press_and_release_share_the_report():
    steps = [
        _ctrl(pending=True),
        _move(-100, buttons=X2_DOWN | X2_UP, pending=True),
        _move(-100, pending=True),
        _ctrl(flags=RI_KEY_BREAK, keys=()),
        _ctrl(),
        _move(-101),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -101, 0)]


def test_same_button_held_on_second_mouse_blocks_until_fresh_chord():
    steps = [
        _move(0, buttons=LEFT_DOWN, keys=(0x01,)),
        _move(0, device=3, buttons=LEFT_DOWN, keys=(0x01,)),
        _move(0, buttons=LEFT_UP, keys=(0x01,)),
        _ctrl(),
        _move(-100),
        _move(-100, device=3, buttons=LEFT_UP),
        _move(-100),
        _ctrl(flags=RI_KEY_BREAK, keys=()),
        _ctrl(),
        _move(-101),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -101, 0)]


@pytest.mark.parametrize("held", [(CTRL,), (0x01,), ()], ids=["modifier", "button", "queued-press"])
def test_startup_discards_held_state_and_queued_press_release_before_a_new_chord(held):
    steps = [
        _ctrl(keys=(CTRL, *held), pending=True),
        _move(-100, keys=(CTRL, *held), pending=True),
        _move(0, buttons=LEFT_UP, pending=True),
        _ctrl(flags=RI_KEY_BREAK, keys=()),
        _ctrl(),
        _move(-101),
    ]
    assert _swipe_reports(steps, keys=held, pending=not held) == [RawMouse(2, 0, 0, -101, 0)]


def test_inactive_desktop_does_not_supply_a_trusted_empty_startup_snapshot():
    fake, sink = _swipe_fake(
        [
            _ctrl(pending=True),
            _move(-100, pending=True),
            _ctrl(flags=RI_KEY_BREAK, keys=()),
            _ctrl(),
            _move(-101),
        ]
    )
    fake.input_desktop_active = MagicMock(side_effect=[False, True, True])
    RawInputLoop(fake, None, sink).run()

    assert fake.calls.count(SwipeDirection.LEFT) == 1
    assert fake.calls[fake.calls.index(SwipeDirection.LEFT) - 1] == ("read", RawMouse(2, 0, 0, -101, 0))


def test_removing_held_keyboard_preserves_other_keyboard_state_and_allows_handle_reuse():
    steps = [
        _ctrl(),
        _ctrl(3),
        _move(-75),
        _removed(1),
        _ctrl(),
        _move(-100),
        _ctrl(flags=RI_KEY_BREAK),
        _removed(3, keys=()),
        _ctrl(3),
        _move(-25),
        _move(-75),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -75, 0)]


def test_removing_pointer_clears_its_held_button_and_displacement():
    steps = [
        _move(0, buttons=LEFT_DOWN, keys=(0x01,)),
        _removed(2, keys=()),
        _ctrl(),
        _move(-75),
        _removed(2),
        _move(-100),
        _ctrl(flags=RI_KEY_BREAK, keys=()),
        _ctrl(),
        _move(-25),
        _move(-75),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -75, 0)]


@pytest.mark.parametrize("lost_report", [OSError("GetRawInputData"), RawKeyboard(1, 0xFF, 0xFF, 0)])
def test_report_loss_discards_motion_until_the_queue_drains_and_a_fresh_press_arrives(lost_report):
    steps = [
        _ctrl(),
        _move(-75),
        _input((CTRL,), pending=True, report=lost_report),
        _move(-30),
        _ctrl(),
        _move(-100),
        _ctrl(flags=RI_KEY_BREAK, keys=()),
        _ctrl(),
        _move(-101),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -101, 0)]


@pytest.mark.parametrize("source", ["session", "desktop"])
def test_lost_ctrl_release_across_transition_requires_neutral_reconciliation_and_a_fresh_hold(source):
    steps = [
        _ctrl(),
        _move(-75),
        _transition(source, keys=()),
        _move(-100, keys=()),
        _move(-80, keys=()),
        _ctrl(),
        _move(-101),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -101, 0)]


@pytest.mark.parametrize("source", ["session", "desktop"])
def test_transition_with_neutral_state_reconciles_before_accepting_a_new_hold(source):
    steps = [
        _ctrl(),
        _move(-75),
        _transition(source, keys=()),
        _ctrl(),
        _move(-50),
        _move(-51),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -51, 0)]


@pytest.mark.parametrize("source", ["session", "desktop"])
def test_lost_button_release_across_transition_does_not_block_a_new_hold(source):
    steps = [
        _move(0, buttons=LEFT_DOWN, keys=(0x01,)),
        _transition(source, keys=()),
        _move(-100, keys=()),
        _ctrl(),
        _move(-101),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -101, 0)]


@pytest.mark.parametrize("source", ["session", "desktop"])
def test_transition_does_not_arm_from_events_received_before_neutral_reconciliation(source):
    steps = [
        _ctrl(),
        _move(-75),
        _transition(source, keys=(CTRL,)),
        _ctrl(),
        _move(-100),
        _ctrl(flags=RI_KEY_BREAK, keys=()),
        _ctrl(),
        _move(-101),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -101, 0)]


@pytest.mark.parametrize("source", ["session", "desktop"])
def test_transition_discards_queued_press_and_release_backlog_until_the_queue_drains(source):
    steps = [
        _ctrl(),
        _move(-75),
        _transition(source, keys=(), pending=True),
        _ctrl(keys=(CTRL,), pending=True),
        _ctrl(flags=RI_KEY_BREAK, keys=(), pending=True),
        _move(-100, keys=(), pending=False),
        _ctrl(),
        _move(-101),
    ]
    assert _swipe_reports(steps) == [RawMouse(2, 0, 0, -101, 0)]


def test_swipe_loop_registers_transition_invalidation_but_edge_only_loop_does_not():
    swipe_fake, _ = _swipe_fake([])
    RawInputLoop(swipe_fake, None, MagicMock())
    assert swipe_fake.transition_handler is not None

    edge_fake = FakeUser32()
    _loop(edge_fake)
    assert edge_fake.transition_handler is None


def test_transition_drops_a_stale_pending_edge_burst_without_breaking_later_edge_input():
    fake, swipe_sink = _swipe_fake(
        [
            _input({CTRL}, (900, 500)),
            _input({CTRL}, (900, 500), pending=True),
            _session_transition(keys=(CTRL,), cursor=(0, 500)),
            _input({CTRL}, (900, 500)),
            _input({CTRL}, (0, 500)),
        ]
    )
    edge = EdgeSink(
        EdgeDetector(frozenset({Edge.LEFT}), Modifier.CTRL, 0),
        lambda direction: fake.calls.append(("edge", direction)),
        lambda: False,
    )
    RawInputLoop(fake, edge, swipe_sink).run()

    assert fake.cursor_reads == 3
    assert [call for call in fake.calls if isinstance(call, tuple) and call[0] == "edge"] == [("edge", Edge.LEFT)]
