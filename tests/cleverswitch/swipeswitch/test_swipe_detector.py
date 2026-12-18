import pytest

from cleverswitch.model.config.modifier import Modifier
from cleverswitch.model.config.swipe_direction import SwipeDirection
from cleverswitch.model.config.swipe_switch_config import SwipeSwitchConfig
from cleverswitch.swipeswitch.swipe_detector import SwipeDetector

CTRL = Modifier.CTRL
ALT = Modifier.ALT
SHIFT = Modifier.SHIFT
NONE = Modifier.NONE


def _detector(modifiers=CTRL, directions=None, clock=lambda: 0.0):
    config = SwipeSwitchConfig(
        enabled=True,
        modifiers=modifiers,
        distance_counts=200,
        cooldown_ms=1000,
        directions={direction: 0 for direction in SwipeDirection} if directions is None else directions,
    )
    detector = SwipeDetector(config, clock)
    detector.on_snapshot(NONE, ready=True)
    return detector


@pytest.mark.parametrize(
    ("dx", "dy", "direction"),
    [
        (200, 190, SwipeDirection.RIGHT),
        (-200, 200, SwipeDirection.LEFT),
        (199, -200, SwipeDirection.UP),
        (0, 200, SwipeDirection.DOWN),
    ],
)
def test_threshold_and_direction(dx, dy, direction):
    detector = _detector()
    assert detector.on_motion(1, dx, dy) is None
    detector.on_state(CTRL, False)
    assert detector.on_motion(1, dx, dy) == direction
    assert detector.on_motion(1, dx, dy) is None


def test_signed_displacement_kept_per_pointer():
    detector = _detector()
    detector.on_state(CTRL, False)

    assert detector.on_motion(1, 150, 0) is None
    assert detector.on_motion(2, 100, 0) is None
    assert detector.on_motion(1, -150, 0) is None
    assert detector.on_motion(1, 199, 0) is None
    assert detector.on_motion(1, 1, 0) == SwipeDirection.RIGHT


def test_unmapped_dominant_direction_does_not_fall_back():
    detector = _detector(directions={SwipeDirection.RIGHT: 1})
    detector.on_state(CTRL, False)

    assert detector.on_motion(1, 200, 300) is None
    assert detector.on_motion(1, 100, 0) == SwipeDirection.RIGHT


def test_snapshot_cancels_stale_motion_and_never_arms():
    detector = _detector()
    detector.on_state(CTRL, False)
    assert detector.on_motion(1, 199, 0) is None

    detector.on_snapshot(CTRL, ready=False)
    detector.on_state(CTRL, False)
    assert detector.on_motion(1, 200, 0) is None
    detector.on_snapshot(CTRL, ready=True)
    detector.on_state(CTRL, False)
    assert detector.on_motion(1, 200, 0) is None
    detector.on_state(NONE, False)
    detector.on_state(CTRL, False)
    assert detector.on_motion(1, 1, 0) is None
    assert detector.on_motion(1, 199, 0) == SwipeDirection.RIGHT


@pytest.mark.parametrize(("keys", "button"), [(CTRL | ALT, True), (CTRL | ALT | SHIFT, False), (CTRL, False)])
def test_cancellation_requires_the_entire_chord_to_be_released(keys, button):
    detector = _detector(CTRL | ALT)
    detector.on_state(CTRL, False)
    detector.on_state(CTRL | ALT, False)
    assert detector.on_motion(1, 150, 0) is None

    detector.on_state(keys, button)
    detector.on_state(CTRL | ALT, False)
    assert detector.on_motion(1, 200, 0) is None
    detector.on_state(NONE, False)
    detector.on_state(CTRL | ALT, False)
    assert detector.on_motion(1, 200, 0) == SwipeDirection.RIGHT


def test_releasing_extra_modifier_is_not_a_fresh_press():
    detector = _detector()
    detector.on_state(CTRL | SHIFT, False)
    detector.on_state(CTRL, False)
    assert detector.on_motion(1, 200, 0) is None


def test_cooldown_hit_consumes_hold_and_does_not_extend_cooldown():
    now = 0.0
    detector = _detector(clock=lambda: now)
    detector.on_state(CTRL, False)
    assert detector.on_motion(1, 200, 0) == SwipeDirection.RIGHT
    detector.on_state(CTRL | SHIFT, False)
    detector.on_state(CTRL, False)
    now = 0.5
    assert detector.on_motion(1, 200, 0) is None

    detector.on_state(NONE, False)
    detector.on_state(CTRL, False)
    assert detector.on_motion(1, 200, 0) is None
    now = 1.0
    assert detector.on_motion(1, 200, 0) is None
    detector.on_state(NONE, False)
    detector.on_state(CTRL, False)
    assert detector.on_motion(1, 200, 0) == SwipeDirection.RIGHT
