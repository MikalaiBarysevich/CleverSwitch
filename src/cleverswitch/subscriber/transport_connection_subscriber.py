import logging

from ..event.device_connected_event import DeviceConnectedEvent
from ..event.transport_connected_event import TransportConnectedEvent
from ..event.transport_disconnected_event import TransportDisconnectedEvent
from ..hidpp.constants import CONNECTION_BLUETOOTH, CONNECTION_RECEIVER
from ..registry.logi_device_registry import LogiDeviceRegistry
from ..subscriber.subscriber import Subscriber
from ..topic.topics import Topics

log = logging.getLogger(__name__)

# A directly connected (Bluetooth) device has no receiver slot.
DIRECT_DEVICE_SLOT = 0xFF


class TransportConnectionSubscriber(Subscriber):
    """Turns transport connect/disconnect events into per-device DeviceConnectedEvents.

    Bluetooth and receiver disconnect handling live in one subscriber so both share one topic
    queue: a rapid Bluetooth connect followed by a disconnect is always processed in order and
    cannot leave a stale connected state. Bluetooth events are handled directly from their
    explicit connection_type (no registry lookup), while receiver disconnects fan out only to
    the registered devices on that receiver's pid.
    """

    def __init__(self, device_registry: LogiDeviceRegistry, topics: Topics) -> None:
        self._device_registry = device_registry
        self._topics = topics
        topics.hid_event.subscribe(self)

    def notify(self, event) -> None:
        if isinstance(event, TransportConnectedEvent):
            if event.connection_type != CONNECTION_BLUETOOTH:
                return
            self._publish_direct(event.pid, link_established=True)
            return

        if not isinstance(event, TransportDisconnectedEvent):
            return

        if event.connection_type == CONNECTION_BLUETOOTH:
            self._publish_direct(event.pid, link_established=False)
            return

        if event.connection_type != CONNECTION_RECEIVER:
            return

        for device in self._device_registry.all_entries():
            if device.pid != event.pid:
                continue
            log.debug(
                f"Transport disconnected pid=0x{event.pid:04X}: marking device wpid=0x{device.wpid:04X} disconnected"
            )
            self._topics.hid_event.publish(
                DeviceConnectedEvent(
                    slot=device.slot,
                    pid=device.pid,
                    wpid=device.wpid,
                    link_established=False,
                    device_type=None,
                )
            )

    def _publish_direct(self, pid: int, link_established: bool) -> None:
        self._topics.hid_event.publish(
            DeviceConnectedEvent(
                slot=DIRECT_DEVICE_SLOT,
                pid=pid,
                wpid=pid,
                link_established=link_established,
                device_type=None,
            )
        )
