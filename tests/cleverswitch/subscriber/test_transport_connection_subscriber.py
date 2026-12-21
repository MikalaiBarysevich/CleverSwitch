"""Unit tests for subscriber/transport_connection_subscriber.py."""

from __future__ import annotations

import queue
from unittest.mock import MagicMock

from cleverswitch.event.device_connected_event import DeviceConnectedEvent
from cleverswitch.event.transport_connected_event import TransportConnectedEvent
from cleverswitch.event.transport_disconnected_event import TransportDisconnectedEvent
from cleverswitch.hidpp.constants import BOLT_PID, CONNECTION_BLUETOOTH, CONNECTION_RECEIVER
from cleverswitch.model.logi_device import ROLE_KEYBOARD, ROLE_MOUSE, LogiDevice
from cleverswitch.parser.parser import parse
from cleverswitch.registry.logi_device_registry import LogiDeviceRegistry
from cleverswitch.subscriber.subscriber import Subscriber
from cleverswitch.subscriber.transport_connection_subscriber import TransportConnectionSubscriber
from cleverswitch.topic.topic import Topic
from cleverswitch.topic.topics import Topics

BT_PID = 0xB023
WPID_KB = 0x407B
WPID_MOUSE = 0xB012
OTHER_PID = 0xC52B


def _make_topics(hid_event=None):
    return Topics(
        hid_event=hid_event or MagicMock(spec=Topic),
        write=MagicMock(spec=Topic),
        device_info=MagicMock(spec=Topic),
        flags=MagicMock(spec=Topic),
        info_progress=MagicMock(spec=Topic),
    )


def _make_device(wpid: int, pid: int = BOLT_PID, slot: int = 1, role: str = ROLE_KEYBOARD) -> LogiDevice:
    return LogiDevice(wpid=wpid, pid=pid, slot=slot, role=role, available_features={})


# ── Subscriptions / Bluetooth connect ────────────────────────────────────────


def test_subscribes_once_to_hid_event():
    topics = _make_topics()
    subscriber = TransportConnectionSubscriber(LogiDeviceRegistry(), topics)
    topics.hid_event.subscribe.assert_called_once_with(subscriber)


def test_bluetooth_connect_publishes_device_connected():
    topics = _make_topics()
    TransportConnectionSubscriber(LogiDeviceRegistry(), topics).notify(
        TransportConnectedEvent(slot=0, pid=BT_PID, connection_type=CONNECTION_BLUETOOTH)
    )

    topics.hid_event.publish.assert_called_once_with(
        DeviceConnectedEvent(slot=0xFF, pid=BT_PID, wpid=BT_PID, link_established=True, device_type=None)
    )


def test_bluetooth_connect_matches_the_event_the_forged_0x41_used_to_produce():
    """Downstream subscribers must see exactly what the old synthesized connection report parsed to."""
    topics = _make_topics()
    forged = bytes([0x10, 0xFF, 0x41, 0x00, 0x00, BT_PID & 0xFF, BT_PID >> 8])

    TransportConnectionSubscriber(LogiDeviceRegistry(), topics).notify(
        TransportConnectedEvent(slot=0, pid=BT_PID, connection_type=CONNECTION_BLUETOOTH)
    )

    assert topics.hid_event.publish.call_args.args[0] == parse(BT_PID, forged)


def test_receiver_connect_is_ignored():
    topics = _make_topics()
    TransportConnectionSubscriber(LogiDeviceRegistry(), topics).notify(
        TransportConnectedEvent(slot=0, pid=BOLT_PID, connection_type=CONNECTION_RECEIVER)
    )
    topics.hid_event.publish.assert_not_called()


# ── Bluetooth disconnect: direct, independent of registry ────────────────────


def test_bluetooth_disconnect_emits_direct_disconnect_with_empty_registry():
    topics = _make_topics()
    TransportConnectionSubscriber(LogiDeviceRegistry(), topics).notify(
        TransportDisconnectedEvent(slot=0, pid=BT_PID, connection_type=CONNECTION_BLUETOOTH)
    )

    topics.hid_event.publish.assert_called_once_with(
        DeviceConnectedEvent(slot=0xFF, pid=BT_PID, wpid=BT_PID, link_established=False, device_type=None)
    )


def test_bluetooth_disconnect_does_not_consult_the_registry():
    registry = MagicMock(spec=LogiDeviceRegistry)
    topics = _make_topics()

    TransportConnectionSubscriber(registry, topics).notify(
        TransportDisconnectedEvent(slot=0, pid=BT_PID, connection_type=CONNECTION_BLUETOOTH)
    )

    registry.all_entries.assert_not_called()
    topics.hid_event.publish.assert_called_once_with(
        DeviceConnectedEvent(slot=0xFF, pid=BT_PID, wpid=BT_PID, link_established=False, device_type=None)
    )


def test_registered_bluetooth_device_is_not_also_fanned_out_as_receiver():
    registry = LogiDeviceRegistry()
    registry.register(BT_PID, _make_device(BT_PID, pid=BT_PID, slot=0xFF))
    registry.register(WPID_KB, _make_device(WPID_KB, pid=BT_PID, slot=2))
    topics = _make_topics()
    subscriber = TransportConnectionSubscriber(registry, topics)

    subscriber.notify(TransportDisconnectedEvent(slot=0, pid=BT_PID, connection_type=CONNECTION_BLUETOOTH))

    topics.hid_event.publish.assert_called_once_with(
        DeviceConnectedEvent(slot=0xFF, pid=BT_PID, wpid=BT_PID, link_established=False, device_type=None)
    )


def test_bluetooth_connect_then_disconnect_stay_in_order_through_one_subscriber():
    """One subscriber owns one queue, so a rapid connect/disconnect cannot reorder across subscribers."""
    hid_event = Topic()
    topics = Topics(
        hid_event=hid_event,
        write=MagicMock(spec=Topic),
        device_info=MagicMock(spec=Topic),
        flags=MagicMock(spec=Topic),
        info_progress=MagicMock(spec=Topic),
    )
    received: queue.Queue = queue.Queue()

    class _Recorder(Subscriber):
        def __init__(self):
            hid_event.subscribe(self)

        def notify(self, event) -> None:
            if isinstance(event, DeviceConnectedEvent):
                received.put(event)

    TransportConnectionSubscriber(LogiDeviceRegistry(), topics)
    _Recorder()

    hid_event.publish(TransportConnectedEvent(slot=0, pid=BT_PID, connection_type=CONNECTION_BLUETOOTH))
    hid_event.publish(TransportDisconnectedEvent(slot=0, pid=BT_PID, connection_type=CONNECTION_BLUETOOTH))

    events = [received.get(timeout=1.0), received.get(timeout=1.0)]
    assert [event.link_established for event in events] == [True, False]
    assert all(event.slot == 0xFF and event.wpid == BT_PID for event in events)


# ── Receiver fan-out ─────────────────────────────────────────────────────────


def test_receiver_disconnect_fans_out_once_per_registered_device_on_that_pid():
    registry = LogiDeviceRegistry()
    registry.register(WPID_KB, _make_device(WPID_KB, slot=1))
    registry.register(WPID_MOUSE, _make_device(WPID_MOUSE, slot=2, role=ROLE_MOUSE))
    registry.register(0x4082, _make_device(0x4082, pid=OTHER_PID, slot=3, role=ROLE_MOUSE))
    topics = _make_topics()

    TransportConnectionSubscriber(registry, topics).notify(
        TransportDisconnectedEvent(slot=0, pid=BOLT_PID, connection_type=CONNECTION_RECEIVER)
    )

    published = [call.args[0] for call in topics.hid_event.publish.call_args_list]
    assert len(published) == 2
    assert {event.wpid for event in published} == {WPID_KB, WPID_MOUSE}
    assert all(
        isinstance(event, DeviceConnectedEvent)
        and event.link_established is False
        and event.pid == BOLT_PID
        and event.device_type is None
        for event in published
    )
    assert {event.slot for event in published} == {1, 2}


def test_receiver_disconnect_with_empty_registry_is_no_op():
    topics = _make_topics()
    TransportConnectionSubscriber(LogiDeviceRegistry(), topics).notify(
        TransportDisconnectedEvent(slot=0, pid=BOLT_PID, connection_type=CONNECTION_RECEIVER)
    )
    topics.hid_event.publish.assert_not_called()


def test_unknown_connection_type_disconnect_is_ignored():
    topics = _make_topics()
    TransportConnectionSubscriber(LogiDeviceRegistry(), topics).notify(
        TransportDisconnectedEvent(slot=0, pid=BT_PID, connection_type="usb")
    )
    topics.hid_event.publish.assert_not_called()


def test_non_transport_events_are_ignored():
    topics = _make_topics()
    subscriber = TransportConnectionSubscriber(LogiDeviceRegistry(), topics)
    subscriber.notify("not a transport event")
    subscriber.notify(DeviceConnectedEvent(slot=1, pid=BOLT_PID, wpid=WPID_KB, link_established=False))
    topics.hid_event.publish.assert_not_called()
