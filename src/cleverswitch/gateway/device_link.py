import logging
import threading
from collections.abc import Callable

from ..event.link_channel_changed_event import CHANNEL_GATT, LinkChannelChangedEvent
from ..event.transport_connected_event import TransportConnectedEvent
from ..event.transport_disconnected_event import TransportDisconnectedEvent
from ..event.write_event import WriteEvent
from ..gateway.gatt_channel import GattChannel
from ..gateway.hid_channel import HidChannel
from ..gateway.write_router import WriteRouter
from ..hidpp.transport import HidDeviceInfo
from ..listener.event_listener import EventListener
from ..subscriber.subscriber import Subscriber
from ..topic.topics import Topics

log = logging.getLogger(__name__)


class DeviceLink(Subscriber):
    """Everything CleverSwitch holds open for one HID product id.

    Owns the device's HID collection channels, the optional macOS GATT channel and their shared
    EventListener, and is the only write-topic subscriber for that pid. update() tells it which
    collections the OS currently lists; it creates a channel the first time a collection is seen
    and never removes one, so a device that leaves is parked rather than torn down.

    The device is present while every HID collection is open, and every required collection has been
    listed at least once. Only changes in presence are
    emitted, so a device with several collections connects and disconnects once. The GATT
    channel runs while the device is present; its own up/down is published as a
    LinkChannelChangedEvent and never affects presence.

    Writes go over GATT while it is subscribed (responses then come back on the GATT notify
    channel), otherwise to the HID collection the WriteRouter selects. `has_write_channel` is
    broader than presence: it stays true while any HID collection is open or GATT is subscribed.
    """

    def __init__(
        self,
        pid: int,
        connection_type: str,
        topics: Topics,
        listener: EventListener,
        router: WriteRouter,
        required_collections: frozenset[tuple[int, int]] = frozenset(),
    ) -> None:
        self._pid = pid
        self._required_collections = required_collections
        self._connection_type = connection_type
        self._listener = listener
        self._router = router
        self._channel_factory: Callable[[HidDeviceInfo], HidChannel] | None = None
        self._channels_by_collection: dict[tuple[int, int], HidChannel] = {}
        self._hid_channels: tuple[HidChannel, ...] = ()
        self._gatt: GattChannel | None = None
        self._present = False
        self._started = False
        self._duplicates_warned = False
        self._lock = threading.Lock()
        topics.write.subscribe(self)

    def attach(self, channel_factory: Callable[[HidDeviceInfo], HidChannel], gatt: GattChannel | None = None) -> None:
        self._channel_factory = channel_factory
        self._gatt = gatt

    def update(self, collections: list[HidDeviceInfo]) -> None:
        with self._lock:
            listed: dict[tuple[int, int], bytes] = {}
            ignored = []
            for info in collections:
                key = (info.usage_page, info.usage)
                if key in listed:
                    ignored.append(listed[key])
                listed[key] = info.path
                hid_channel = self._channels_by_collection.get(key)
                if hid_channel is None:
                    hid_channel = self._channel_factory(info)
                    self._channels_by_collection[key] = hid_channel
                    self._hid_channels = tuple(self._channels_by_collection.values())
                    if self._started:
                        hid_channel.start()
                hid_channel.attach(info.path)
            for key, hid_channel in self._channels_by_collection.items():
                if key not in listed:
                    hid_channel.detach()
            if ignored and not self._duplicates_warned:
                log.warning(
                    f"More than one device with pid=0x{self._pid:04X} is connected; CleverSwitch supports one per "
                    f"product id and uses only the last one listed. Ignored: "
                    f"{', '.join(p.decode(errors='replace') for p in ignored)}"
                )
            self._duplicates_warned = bool(ignored)

    # Runs on an HID channel's reader thread, so it must never block.
    def on_hid_state_changed(self) -> None:
        with self._lock:
            present = (
                bool(self._hid_channels)
                and self._required_collections <= self._channels_by_collection.keys()
                and all(hid_channel.connected for hid_channel in self._hid_channels)
            )
            if present == self._present:
                return
            self._present = present
            if present:
                self._listener.emit(
                    TransportConnectedEvent(slot=0, pid=self._pid, connection_type=self._connection_type)
                )
            else:
                self._listener.emit(
                    TransportDisconnectedEvent(
                        slot=0,
                        pid=self._pid,
                        connection_type=self._connection_type,
                    )
                )
            if self._gatt is not None:
                if present:
                    self._gatt.activate()
                else:
                    self._gatt.deactivate()

    @property
    def present(self) -> bool:
        with self._lock:
            return self._present

    @property
    def has_write_channel(self) -> bool:
        with self._lock:
            hid_channels = self._hid_channels
            gatt = self._gatt
        if any(hid_channel.connected for hid_channel in hid_channels):
            return True
        return gatt is not None and gatt.subscribed.is_set()

    def on_gatt_state(self, up: bool) -> None:
        self._listener.emit(LinkChannelChangedEvent(slot=0, pid=self._pid, channel=CHANNEL_GATT, up=up))

    def notify(self, event) -> None:
        if not isinstance(event, WriteEvent) or event.pid != self._pid:
            return
        try:
            self._attempt_write(event.hid_message)
        finally:
            if event.on_attempted is not None:
                event.on_attempted()

    def _attempt_write(self, msg: bytes) -> None:
        if self._gatt is not None and self._gatt.write(msg):
            return
        hid_channel = self._router.select(msg, list(self._hid_channels))
        if hid_channel is None:
            log.debug(f"No collection accepts report 0x{msg[0]:02X} for pid=0x{self._pid:04X}")
            return
        hid_channel.submit(msg)

    def start(self) -> None:
        with self._lock:
            self._started = True
            hid_channels = self._hid_channels
        if self._gatt is not None:
            self._gatt.start()
        for hid_channel in hid_channels:
            hid_channel.start()
        self._listener.start()

    def close(self) -> None:
        if self._gatt is not None:
            self._gatt.close()
        for hid_channel in self._hid_channels:
            hid_channel.close()
