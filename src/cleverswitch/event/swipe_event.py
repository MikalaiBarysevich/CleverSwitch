import dataclasses

from ..model.config.swipe_direction import SwipeDirection
from .event import Event


@dataclasses.dataclass
class SwipeEvent(Event):
    direction: SwipeDirection
