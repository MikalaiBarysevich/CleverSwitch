import dataclasses

from ..event.event import Event
from ..hidpp.constants import CONNECTION_RECEIVER


@dataclasses.dataclass
class TransportDisconnectedEvent(Event):
    """Fired by DeviceLink when a receiver or Bluetooth device stops being present.

    `slot` is unused for transport-level events; callers should set it to 0.
    `pid` identifies the HID product whose transport dropped.
    `connection_type` mirrors TransportConnectedEvent so Bluetooth disconnects can be handled
    directly, independently of the device registry. Defaults to the receiver value for legacy
    callers that omit it.
    """

    connection_type: str = CONNECTION_RECEIVER
