"""Compatibility wrapper for the former Bluetooth-only direct connection subscriber.

Production wiring uses TransportConnectionSubscriber for both Bluetooth and receiver transport
events. This wrapper keeps the old topics-only constructor for tests and imports that still use
the old name.
"""

from ..registry.logi_device_registry import LogiDeviceRegistry
from ..topic.topics import Topics
from .transport_connection_subscriber import DIRECT_DEVICE_SLOT, TransportConnectionSubscriber


class DirectDeviceConnectionSubscriber(TransportConnectionSubscriber):
    def __init__(self, topics: Topics) -> None:
        super().__init__(LogiDeviceRegistry(), topics)


__all__ = ["DIRECT_DEVICE_SLOT", "DirectDeviceConnectionSubscriber", "TransportConnectionSubscriber"]
