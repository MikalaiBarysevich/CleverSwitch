import logging

from ..event.device_connected_event import DeviceConnectedEvent
from ..event.transport_connected_event import TransportConnectedEvent
from ..event.transport_disconnected_event import TransportDisconnectedEvent
from ..hidpp.constants import ALL_RECEIVER_PIDS, CONNECTION_BLUETOOTH
from ..model.logi_device import LogiDevice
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
    cannot leave a stale connected state. A Bluetooth disconnect is emitted directly from the
    transport event (no registry lookup), while a receiver disconnect fans out only to the
    registered devices on that receiver's pid. The two paths are exclusive, so a Bluetooth
    device already in the registry is never also fanned out as a receiver device.
    """

    def __init__(self, device_registry: LogiDeviceRegistry, topics: Topics) -> None:
        self._device_registry = device_registry
        self._topics = topics
        self._direct_pids: set[int] = set()
        topics.hid_event.subscribe(self)

    def notify(self, event) -> None:
        if isinstance(event, TransportConnectedEvent):
            if event.connection_type != CONNECTION_BLUETOOTH:
                return
            self._direct_pids.add(event.pid)
            self._publish_direct(event.pid, link_established=True)
            return

        if not isinstance(event, TransportDisconnectedEvent):
            return

        matching = [device for device in self._device_registry.all_entries() if device.pid == event.pid]
        if self._is_direct_disconnect(event, matching):
            self._direct_pids.discard(event.pid)
            self._publish_direct(event.pid, link_established=False)
            return

        for device in matching:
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

    def _is_direct_disconnect(self, event: TransportDisconnectedEvent, matching: list[LogiDevice]) -> bool:
        if event.connection_type == CONNECTION_BLUETOOTH or event.pid in self._direct_pids:
            return True
        if matching:
            return False
        # Legacy events that did not carry a connection type: a receiver pid with nothing
        # registered is a no-op, while any other pid can only be a directly connected device.
        return event.pid not in ALL_RECEIVER_PIDS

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
