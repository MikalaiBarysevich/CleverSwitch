from ..edgeswitch.backend import InputSwitchBackend
from ..event.device_connected_event import DeviceConnectedEvent
from ..subscriber.subscriber import Subscriber
from ..topic.topics import Topics


class BackendReviveSubscriber(Subscriber):
    """Restart a lost gesture input reader on a device connection instead of retrying on a timer."""

    def __init__(self, backend: InputSwitchBackend, topics: Topics):
        self._backend = backend
        topics.hid_event.subscribe(self)

    def notify(self, event) -> None:
        if isinstance(event, DeviceConnectedEvent) and event.link_established:
            self._backend.revive()


EdgeBackendReviveSubscriber = BackendReviveSubscriber
