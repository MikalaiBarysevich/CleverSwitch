import time
from collections.abc import Callable
from enum import Enum, auto

from ..model.config.modifier import Modifier
from ..model.config.swipe_direction import SwipeDirection
from ..model.config.swipe_switch_config import SwipeSwitchConfig


class _State(Enum):
    UNREADY = auto()
    READY = auto()
    TRACKING = auto()
    WAITING_FOR_RELEASE = auto()


class SwipeDetector:
    """Track net motion per pointer during a fresh exact modifier hold."""

    def __init__(self, config: SwipeSwitchConfig, clock: Callable[[], float] = time.monotonic):
        self._modifiers = config.modifiers
        self._directions = frozenset(config.directions)
        self._distance = config.distance_counts
        self._cooldown_s = config.cooldown_ms / 1000
        self._clock = clock
        self._cooldown_until = float("-inf")
        self._held = Modifier.NONE
        self._displacement: dict[int, tuple[int, int]] = {}
        self._state = _State.UNREADY

    def on_snapshot(self, modifiers: Modifier, *, ready: bool) -> None:
        self._held = modifiers
        self._displacement.clear()
        if not ready:
            self._state = _State.UNREADY
        elif modifiers & self._modifiers:
            self._state = _State.WAITING_FOR_RELEASE
        else:
            self._state = _State.READY

    def on_state(self, modifiers: Modifier, buttons_held: bool) -> None:
        pressed = modifiers & ~self._held
        self._held = modifiers
        if self._state is _State.UNREADY:
            return
        if not modifiers & self._modifiers:
            self._displacement.clear()
            self._state = _State.READY
            return
        if self._state is _State.WAITING_FOR_RELEASE:
            return
        if buttons_held or modifiers & ~self._modifiers:
            self._end_hold()
        elif self._state is _State.TRACKING and modifiers != self._modifiers:
            self._end_hold()
        elif self._state is _State.READY and modifiers == self._modifiers and pressed:
            self._state = _State.TRACKING

    def on_motion(self, device: int, dx: int, dy: int) -> SwipeDirection | None:
        if self._state is not _State.TRACKING:
            return None
        x, y = self._displacement.get(device, (0, 0))
        x += dx
        y += dy
        self._displacement[device] = (x, y)

        if abs(x) >= abs(y):
            distance = abs(x)
            direction = SwipeDirection.RIGHT if x > 0 else SwipeDirection.LEFT
        else:
            distance = abs(y)
            direction = SwipeDirection.DOWN if y > 0 else SwipeDirection.UP
        if distance < self._distance or direction not in self._directions:
            return None

        self._end_hold()
        now = self._clock()
        if now < self._cooldown_until:
            return None
        self._cooldown_until = now + self._cooldown_s
        return direction

    def _end_hold(self) -> None:
        self._displacement.clear()
        self._state = _State.WAITING_FOR_RELEASE
