import logging
from collections.abc import Callable

from ..event.host_change_event import HostChangeEvent
from ..event.write_event import WriteEvent
from ..hidpp.constants import (
    CHANGE_HOST_FN_SET,
    FEATURE_CHANGE_HOST,
    SW_ID_HOST_CHANGE,
)
from ..hidpp.protocol import build_msg, pack_params
from ..registry.logi_device_registry import LogiDeviceRegistry
from ..subscriber.subscriber import Subscriber
from ..topic.topics import Topics

log = logging.getLogger(__name__)


class HostChangeSubscriber(Subscriber):
    def __init__(
        self, device_registry: LogiDeviceRegistry, topics: Topics, stopping: Callable[[], bool] = lambda: False
    ):
        self._device_registry = device_registry
        self._topics = topics
        self._stopping = stopping
        topics.hid_event.subscribe(self)

    def notify(self, event) -> None:
        # Nothing may be sent once shutdown has begun: discovery un-divert keys right after the backend stops.
        if not isinstance(event, HostChangeEvent) or self._stopping():
            return

        seen_addresses: set[tuple[int, int]] = set()
        for device in self._device_registry.all_entries():
            change_host_idx = device.available_features.get(FEATURE_CHANGE_HOST)
            if change_host_idx is None:
                continue
            address = (device.pid, device.slot)
            if address in seen_addresses:
                log.debug(
                    f"Skipping duplicate host change for wpid=0x{device.wpid:04X} at pid=0x{device.pid:04X} "
                    f"slot={device.slot}"
                )
                continue
            seen_addresses.add(address)

            request_id = (change_host_idx << 8) | (CHANGE_HOST_FN_SET & 0xF0) | SW_ID_HOST_CHANGE
            params = pack_params((event.target_host,))
            msg = build_msg(device.slot, request_id, params)
            self._topics.write.publish(WriteEvent(slot=device.slot, pid=device.pid, hid_message=msg))
            log.info(f"Sending host change to '{device.display_name}' -> host {event.target_host + 1}")
