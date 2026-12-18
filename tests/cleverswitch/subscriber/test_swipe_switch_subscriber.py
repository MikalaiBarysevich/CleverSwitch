from unittest.mock import MagicMock

from cleverswitch.event.host_change_event import HostChangeEvent, SwitchSource
from cleverswitch.event.swipe_event import SwipeEvent
from cleverswitch.model.config.swipe_direction import SwipeDirection
from cleverswitch.model.config.swipe_switch_config import SwipeSwitchConfig
from cleverswitch.subscriber.swipe_switch_subscriber import SwipeSwitchSubscriber
from cleverswitch.topic.topic import Topic
from cleverswitch.topic.topics import Topics


def test_only_mapped_swipes_reach_host_change_before_shutdown():
    topics = Topics(
        hid_event=MagicMock(spec=Topic),
        write=MagicMock(spec=Topic),
        device_info=MagicMock(spec=Topic),
        flags=MagicMock(spec=Topic),
        info_progress=MagicMock(spec=Topic),
        swipe=MagicMock(spec=Topic),
    )
    stopping = False
    config = SwipeSwitchConfig(enabled=True, directions={SwipeDirection.RIGHT: 0})
    subscriber = SwipeSwitchSubscriber(config, topics, lambda: stopping)
    right = SwipeEvent(slot=0, pid=0, direction=SwipeDirection.RIGHT)

    topics.swipe.subscribe.assert_called_once_with(subscriber)
    subscriber.notify(SwipeEvent(slot=0, pid=0, direction=SwipeDirection.LEFT))
    subscriber.notify(object())
    subscriber.notify(right)
    stopping = True
    subscriber.notify(right)

    topics.hid_event.publish.assert_called_once_with(
        HostChangeEvent(slot=0, pid=0, target_host=0, source=SwitchSource.SWIPE)
    )
