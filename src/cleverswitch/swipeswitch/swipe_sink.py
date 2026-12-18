from collections.abc import Callable

from ..model.config.modifier import Modifier
from ..model.config.swipe_direction import SwipeDirection
from .swipe_detector import SwipeDetector


class SwipeSink:
    """Publish a detected direction while the reader is running."""

    def __init__(
        self, detector: SwipeDetector, publish: Callable[[SwipeDirection], None], stopping: Callable[[], bool]
    ):
        self._detector = detector
        self._publish = publish
        self._stopping = stopping

    def on_snapshot(self, modifiers: Modifier, buttons_held: bool, *, ready: bool) -> None:
        # A snapshot cannot arm the detector. The button state is applied on the next live state change.
        self._detector.on_snapshot(modifiers, ready=ready)

    def on_state(self, modifiers: Modifier, buttons_held: bool) -> None:
        self._detector.on_state(modifiers, buttons_held)

    def on_motion(self, device: int, dx: int, dy: int) -> None:
        if self._stopping():
            return
        direction = self._detector.on_motion(device, dx, dy)
        if direction is not None and not self._stopping():
            self._publish(direction)
