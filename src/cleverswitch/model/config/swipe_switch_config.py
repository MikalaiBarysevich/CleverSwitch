import dataclasses

from .modifier import Modifier
from .swipe_direction import SwipeDirection


@dataclasses.dataclass(frozen=True)
class SwipeSwitchConfig:
    enabled: bool = False
    modifiers: Modifier = Modifier.NONE
    distance_counts: int = 0
    cooldown_ms: int = 1000
    directions: dict[SwipeDirection, int] = dataclasses.field(default_factory=dict)  # direction → 0-based host
