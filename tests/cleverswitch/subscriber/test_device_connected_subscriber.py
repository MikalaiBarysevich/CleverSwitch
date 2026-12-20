"""Unit tests for subscriber/device_connected_subscriber.py."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

from cleverswitch.model.logi_device import ROLE_KEYBOARD, ROLE_MOUSE
from src.cleverswitch.event.device_connected_event import DeviceConnectedEvent
from src.cleverswitch.event.device_info_request_event import DeviceInfoRequestEvent
from src.cleverswitch.event.set_report_flag_event import SetReportFlagEvent
from src.cleverswitch.hidpp.constants import BOLT_PID, FEATURE_CHANGE_HOST, FEATURE_REPROG_CONTROLS_V4
from src.cleverswitch.model.logi_device import LogiDevice
from src.cleverswitch.registry.logi_device_registry import LogiDeviceRegistry
from src.cleverswitch.subscriber.device_connected_subscriber import DeviceConnectionSubscriber
from src.cleverswitch.subscriber.task.constants import Task
from src.cleverswitch.topic.topic import Topic
from src.cleverswitch.topic.topics import Topics

PID = BOLT_PID
WPID = 0x407B


def _make_topics():
    return Topics(
        hid_event=MagicMock(spec=Topic),
        write=MagicMock(spec=Topic),
        device_info=MagicMock(spec=Topic),
        flags=MagicMock(spec=Topic),
        info_progress=MagicMock(spec=Topic),
    )


def _make_cache():
    cache = MagicMock()
    cache.find_by_wpid.return_value = None
    return cache


def _make_device(role=ROLE_KEYBOARD, pending_steps=None):
    device = LogiDevice(
        wpid=WPID,
        pid=PID,
        slot=1,
        role=role,
        available_features={FEATURE_REPROG_CONTROLS_V4: 8, FEATURE_CHANGE_HOST: 9},
    )
    if pending_steps is not None:
        device.pending_steps = pending_steps
    return device


# ── New connection ───────────────────────────────────────────────────────────


def test_new_connection_registers_device():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    device = registry.get_by_wpid(WPID)
    assert device is not None
    assert device.role == ROLE_KEYBOARD


def test_new_connection_publishes_device_info_request():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=None)
    sub.notify(event)

    topics.device_info.publish.assert_called_once()
    info_event = topics.device_info.publish.call_args[0][0]
    assert isinstance(info_event, DeviceInfoRequestEvent)
    assert info_event.type is True  # device_type unknown


def test_new_connection_with_known_type_sets_type_false():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    info_event = topics.device_info.publish.call_args[0][0]
    assert info_event.type is False


def test_new_connection_device_type_not_1_is_mouse():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    event = DeviceConnectedEvent(slot=2, pid=PID, link_established=True, wpid=0x1234, device_type=3)
    sub.notify(event)

    device = registry.get_by_wpid(0x1234)
    assert device.role == ROLE_MOUSE


# ── Reconnection ─────────────────────────────────────────────────────────────


def test_reconnection_publishes_set_report_flag_event_when_reprog_available():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    device.connected = False
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    topics.flags.publish.assert_called_once()
    published = topics.flags.publish.call_args[0][0]
    assert isinstance(published, SetReportFlagEvent)


def test_reconnection_does_not_divert_on_disconnect():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID, device_type=1)
    sub.notify(event)

    topics.flags.publish.assert_not_called()


def test_reconnection_does_not_publish_when_no_reprog_feature():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = LogiDevice(
        wpid=WPID,
        pid=PID,
        slot=1,
        role=ROLE_KEYBOARD,
        available_features={FEATURE_CHANGE_HOST: 9},
    )
    device.pending_steps = set()
    device.connected = False
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    topics.flags.publish.assert_not_called()


def _reconnect_without_reprog(role, pending_steps, caplog):
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())
    device = LogiDevice(wpid=WPID, pid=PID, slot=1, role=role, available_features={FEATURE_CHANGE_HOST: 9})
    device.pending_steps = pending_steps
    device.connected = False
    registry.register(WPID, device)

    with caplog.at_level(logging.WARNING):
        sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1))
    return topics


def test_reconnection_warns_when_keyboard_lacks_reprog_feature(caplog):
    topics = _reconnect_without_reprog(ROLE_KEYBOARD, set(), caplog)

    topics.flags.publish.assert_not_called()
    assert "Not arming" in caplog.text


def test_reconnection_does_not_warn_while_keyboard_reprog_discovery_pending(caplog):
    _reconnect_without_reprog(ROLE_KEYBOARD, {Task.Feature.Name.CID_REPORTING}, caplog)

    assert "Not arming" not in caplog.text


def test_reconnection_does_not_warn_for_mouse_without_reprog_feature(caplog):
    _reconnect_without_reprog(ROLE_MOUSE, set(), caplog)

    assert "Not arming" not in caplog.text


def test_reconnection_requests_info_if_pending_steps():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps={Task.Feature.Name.CID_REPORTING})
    device.connected = False
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    topics.device_info.publish.assert_called_once()


def test_reconnection_does_not_request_info_if_setup_complete():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    device.connected = False
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    topics.device_info.publish.assert_not_called()


# ── Stale entries ────────────────────────────────────────────────────────────


def test_new_link_in_slot_evicts_disconnected_entry_it_replaces():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    stale = LogiDevice(wpid=0x4000, pid=PID, slot=1, role=ROLE_MOUSE, available_features={})
    stale.connected = False
    registry.register(0x4000, stale)

    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1))

    assert registry.get_by_wpid(0x4000) is None
    assert registry.get_by_wpid(WPID) is not None


def test_reconnection_evicts_stale_entry_in_same_slot():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    device.connected = False
    registry.register(WPID, device)
    stale = LogiDevice(wpid=0x4000, pid=PID, slot=1, role=ROLE_MOUSE, available_features={})
    stale.connected = False
    registry.register(0x4000, stale)

    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1))

    assert registry.get_by_wpid(0x4000) is None
    assert registry.get_by_wpid(WPID) is device


def test_eviction_leaves_entries_in_other_slots_untouched():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    other = LogiDevice(wpid=0x4000, pid=PID, slot=2, role=ROLE_MOUSE, available_features={})
    other.connected = False
    registry.register(0x4000, other)

    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1))

    assert registry.get_by_wpid(0x4000) is other


def test_same_wpid_re_registering_keeps_its_entry():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    device.connected = False
    registry.register(WPID, device)

    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1))

    assert registry.get_by_wpid(WPID) is device


# ── connected flag ───────────────────────────────────────────────────────────


def test_sets_connected_false_on_disconnect():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device()
    device.connected = True
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID, device_type=1)
    sub.notify(event)

    assert device.connected is False


def test_sets_connected_true_on_reconnect():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    device.connected = False
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    assert device.connected is True


# ── Idempotence ──────────────────────────────────────────────────────────────


def test_same_state_connect_event_is_ignored():
    """Duplicate connect event (device already connected) produces no side effects."""
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    device.connected = True  # already connected
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    topics.flags.publish.assert_not_called()
    topics.device_info.publish.assert_not_called()


def test_same_state_disconnect_event_is_ignored():
    """Duplicate disconnect event (device already disconnected) produces no side effects."""
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    device.connected = False  # already disconnected
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID, device_type=1)
    sub.notify(event)

    topics.flags.publish.assert_not_called()
    topics.device_info.publish.assert_not_called()


def test_opposite_state_connect_event_triggers_flag_publish():
    """Connect event after disconnect (state transition) still triggers flag publish."""
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    device.connected = False
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    topics.flags.publish.assert_called_once()
    assert isinstance(topics.flags.publish.call_args[0][0], SetReportFlagEvent)


def test_opposite_state_disconnect_event_updates_connected_flag():
    """Disconnect event after connect (state transition) updates the device connected flag."""
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    device.connected = True
    registry.register(WPID, device)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID, device_type=1)
    sub.notify(event)

    assert device.connected is False


def test_connected_device_reporting_new_slot_takes_the_new_address():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    registry.register(WPID, device)

    sub.notify(DeviceConnectedEvent(slot=2, pid=PID, link_established=True, wpid=WPID, device_type=1))

    assert (device.slot, device.pid) == (2, PID)
    topics.flags.publish.assert_called_once()
    flag_event = topics.flags.publish.call_args[0][0]
    assert (flag_event.slot, flag_event.pid) == (2, PID)


def test_duplicate_connect_with_same_address_publishes_nothing():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    device = _make_device(pending_steps=set())
    registry.register(WPID, device)

    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1))

    topics.flags.publish.assert_not_called()
    topics.device_info.publish.assert_not_called()


# ── Ignored events ───────────────────────────────────────────────────────────


def test_non_device_connected_event_ignored():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())
    sub.notify("not an event")  # must not raise


# ── Cache hit ────────────────────────────────────────────────────────────────


def test_cache_hit_registers_device_and_arms_flags_without_discovery():
    """A fully-cached device (not yet in the registry) is registered from cache and
    reconnected: config (SetReportFlagEvent) fires but no info request is issued."""
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    cache = _make_cache()

    cached = _make_device(pending_steps=set())
    cached.connected = False
    cache.find_by_wpid.return_value = cached

    sub = DeviceConnectionSubscriber(registry, topics, cache)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    assert registry.get_by_wpid(WPID) is cached
    assert cached.connected is True
    topics.flags.publish.assert_called_once()
    topics.device_info.publish.assert_not_called()


def test_cache_hit_requests_info_for_missing_steps():
    """A partially-cached device still requests discovery for its remaining steps."""
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    cache = _make_cache()

    cached = _make_device(pending_steps={Task.Name.GET_DEVICE_NAME})
    cached.connected = False
    cache.find_by_wpid.return_value = cached

    sub = DeviceConnectionSubscriber(registry, topics, cache)

    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1)
    sub.notify(event)

    assert registry.get_by_wpid(WPID) is cached
    topics.device_info.publish.assert_called_once()


def test_cache_hit_takes_slot_and_pid_from_connection_event():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    cache = _make_cache()

    cached = _make_device(pending_steps=set())
    cached.connected = False
    cache.find_by_wpid.return_value = cached

    sub = DeviceConnectionSubscriber(registry, topics, cache)

    sub.notify(DeviceConnectedEvent(slot=3, pid=0xC52B, link_established=True, wpid=WPID, device_type=1))

    device = registry.get_by_wpid(WPID)
    assert (device.slot, device.pid) == (3, 0xC52B)
    flag_event = topics.flags.publish.call_args[0][0]
    assert (flag_event.slot, flag_event.pid) == (3, 0xC52B)


def test_reconnect_in_new_slot_updates_registered_device():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    device = _make_device(pending_steps=set())
    device.connected = False
    registry.register(WPID, device)

    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    sub.notify(DeviceConnectedEvent(slot=4, pid=PID, link_established=True, wpid=WPID, device_type=1))

    assert device.slot == 4


def test_disconnect_does_not_change_slot():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    device = _make_device(pending_steps=set())
    registry.register(WPID, device)

    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())

    sub.notify(DeviceConnectedEvent(slot=4, pid=PID, link_established=False, wpid=WPID, device_type=1))

    assert device.slot == 1


# ── Cached offline notifications and single address owner ────────────────────


def test_cached_offline_notification_does_not_register_device():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    cache = _make_cache()
    cached = _make_device(pending_steps=set())
    cached.slot = 2
    cache.find_by_wpid.return_value = cached

    sub = DeviceConnectionSubscriber(registry, topics, cache)
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID, device_type=1))

    assert registry.get_by_wpid(WPID) is None
    topics.flags.publish.assert_not_called()
    topics.device_info.publish.assert_not_called()


def test_cached_offline_notification_does_not_register_stale_address_over_live_owner():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    cache = _make_cache()
    live = LogiDevice(wpid=0x4000, pid=PID, slot=1, role=ROLE_MOUSE, available_features={}, connected=True)
    registry.register(0x4000, live)
    cached = _make_device(pending_steps=set())
    cached.slot = 1  # stale cached slot, now owned by live
    cache.find_by_wpid.return_value = cached

    sub = DeviceConnectionSubscriber(registry, topics, cache)
    sub.notify(DeviceConnectedEvent(slot=4, pid=PID, link_established=False, wpid=WPID, device_type=1))

    assert registry.get_by_wpid(WPID) is None
    assert registry.get_by_wpid(0x4000) is live
    assert [d.wpid for d in registry.all_entries()] == [0x4000]


def test_new_connection_evicts_connected_entry_owning_same_address():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())
    stale = LogiDevice(wpid=0x4000, pid=PID, slot=1, role=ROLE_MOUSE, available_features={}, connected=True)
    registry.register(0x4000, stale)

    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID, device_type=1))

    assert registry.get_by_wpid(0x4000) is None
    assert registry.get_by_wpid(WPID) is not None
    assert [d.wpid for d in registry.all_entries()] == [WPID]
    assert stale.connected is False


def test_cached_connect_evicts_connected_entry_at_new_address():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    cache = _make_cache()
    stale = LogiDevice(wpid=0x4000, pid=PID, slot=3, role=ROLE_MOUSE, available_features={}, connected=True)
    registry.register(0x4000, stale)
    cached = _make_device(pending_steps=set())
    cached.pid = 0xC52B
    cached.slot = 1
    cached.connected = False
    cache.find_by_wpid.return_value = cached

    sub = DeviceConnectionSubscriber(registry, topics, cache)
    sub.notify(DeviceConnectedEvent(slot=3, pid=PID, link_established=True, wpid=WPID, device_type=1))

    assert registry.get_by_wpid(0x4000) is None
    assert registry.get_by_wpid(WPID) is cached
    assert (cached.slot, cached.pid) == (3, PID)
    assert stale.connected is False
    topics.flags.publish.assert_called_once()


def test_cached_device_has_current_address_before_registry_publication(mocker):
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    cache = _make_cache()
    cached = _make_device(pending_steps=set())
    cached.pid = 0xC52B
    cached.slot = 1
    cached.connected = False
    cache.find_by_wpid.return_value = cached
    original_register = registry.register
    observed = []

    def observing_register(wpid, entry):
        observed.append((wpid, entry.slot, entry.pid))
        original_register(wpid, entry)

    mocker.patch.object(registry, "register", side_effect=observing_register)
    sub = DeviceConnectionSubscriber(registry, topics, cache)

    sub.notify(DeviceConnectedEvent(slot=3, pid=PID, link_established=True, wpid=WPID, device_type=1))

    assert observed == [(WPID, 3, PID)]


def test_cached_connect_evicts_stale_owner_once(mocker):
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    cache = _make_cache()
    stale = LogiDevice(wpid=0x4000, pid=PID, slot=3, role=ROLE_MOUSE, available_features={}, connected=True)
    registry.register(0x4000, stale)
    cached = _make_device(pending_steps=set())
    cached.pid = 0xC52B
    cached.slot = 1
    cached.connected = False
    cache.find_by_wpid.return_value = cached
    sub = DeviceConnectionSubscriber(registry, topics, cache)
    evict = mocker.spy(sub, "_evict_stale")

    sub.notify(DeviceConnectedEvent(slot=3, pid=PID, link_established=True, wpid=WPID, device_type=1))

    evict.assert_called_once_with(PID, 3, WPID)


# ── Delayed old-address disconnects ──────────────────────────────────────────


def test_stale_slot_disconnect_does_not_clear_moved_device():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())
    device = _make_device(pending_steps=set())
    registry.register(WPID, device)

    sub.notify(DeviceConnectedEvent(slot=2, pid=PID, link_established=True, wpid=WPID, device_type=1))
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID, device_type=1))

    assert device.connected is True
    assert (device.slot, device.pid) == (2, PID)
    topics.flags.publish.assert_called_once()


def test_stale_pid_disconnect_does_not_clear_moved_device():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())
    device = _make_device(pending_steps=set())
    device.pid = 0xC52B
    device.slot = 1
    registry.register(WPID, device)

    sub.notify(DeviceConnectedEvent(slot=1, pid=0xC52B, link_established=True, wpid=WPID, device_type=1))
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID, device_type=1))

    assert device.connected is True
    assert (device.slot, device.pid) == (1, 0xC52B)


def test_matching_current_address_disconnect_still_clears_device():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    sub = DeviceConnectionSubscriber(registry, topics, _make_cache())
    device = _make_device(pending_steps=set())
    registry.register(WPID, device)

    sub.notify(DeviceConnectedEvent(slot=2, pid=PID, link_established=True, wpid=WPID, device_type=1))
    sub.notify(DeviceConnectedEvent(slot=2, pid=PID, link_established=False, wpid=WPID, device_type=1))

    assert device.connected is False
