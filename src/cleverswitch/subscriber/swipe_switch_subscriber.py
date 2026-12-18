import logging
from collections.abc import Callable

from ..event.host_change_event import HostChangeEvent, SwitchSource
from ..event.swipe_event import SwipeEvent
from ..model.config.swipe_switch_config import SwipeSwitchConfig
from ..topic.topics import Topics
from .subscriber import Subscriber

log = logging.getLogger(__name__)


class SwipeSwitchSubscriber(Subscriber):
    def __init__(self, config: SwipeSwitchConfig, topics: Topics, stopping: Callable[[], bool]):
        self._directions = config.directions
        self._topics = topics
        self._stopping = stopping
        topics.swipe.subscribe(self)

    def notify(self, event) -> None:
        if not isinstance(event, SwipeEvent) or self._stopping():
            return
        host = self._directions.get(event.direction)
        if host is None:
            return
        log.info(f"Swipe '{event.direction}' detected → host {host + 1}")
        self._topics.hid_event.publish(HostChangeEvent(slot=0, pid=0, target_host=host, source=SwitchSource.SWIPE))
