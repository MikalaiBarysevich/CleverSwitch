"""Unit tests for subscriber/event_hook_subscriber.py."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from cleverswitch.event.device_connected_event import DeviceConnectedEvent
from cleverswitch.event.host_change_event import HostChangeEvent, SwitchSource
from cleverswitch.event.info_task_progress_event import InfoTaskProgressEvent
from cleverswitch.hidpp.constants import BOLT_PID, FEATURE_CHANGE_HOST
from cleverswitch.model.config.hooks_config import HooksConfig
from cleverswitch.model.logi_device import ROLE_KEYBOARD, ROLE_MOUSE, LogiDevice
from cleverswitch.registry.logi_device_registry import LogiDeviceRegistry
from cleverswitch.subscriber.event_hook_subscriber import EventHookSubscriber
from cleverswitch.topic.topic import Topic
from cleverswitch.topic.topics import Topics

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


def _make_device(wpid=WPID, slot=1, role=ROLE_KEYBOARD, name="MX Keys", features=None):
    features = {FEATURE_CHANGE_HOST: 5} if features is None else features
    return LogiDevice(wpid=wpid, pid=PID, slot=slot, role=role, available_features=features, name=name)


def _hooks_cfg():
    return HooksConfig()


def _empty_cache():
    cache = MagicMock()
    cache.find_by_wpid.return_value = None
    return cache


def _progress(device, success=True):
    return InfoTaskProgressEvent(slot=device.slot, pid=PID, step_name="get-device-name", success=success, device=device)


# ── Connect ──────────────────────────────────────────────────────────────────


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_connect_fires_for_known_device(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(WPID, device)

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))

    mock_hooks.fire_connect.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD)


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_connect_skipped_for_unknown_device(mock_hooks):
    sub = EventHookSubscriber(_hooks_cfg(), LogiDeviceRegistry(), _make_topics(), _empty_cache())
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))

    mock_hooks.fire_connect.assert_not_called()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_connect_skipped_when_name_is_none(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device(name=None)
    registry.register(WPID, device)

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))

    mock_hooks.fire_connect.assert_not_called()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_connect_skipped_when_role_is_none(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device(role=None)
    registry.register(WPID, device)

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))

    mock_hooks.fire_connect.assert_not_called()


# ── Disconnect ───────────────────────────────────────────────────────────────


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_disconnect_fires_for_known_device(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(WPID, device)

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID))

    mock_hooks.fire_disconnect.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD)


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_disconnect_skipped_for_device_never_connected_this_session(mock_hooks):
    cache = MagicMock()
    cache.find_by_wpid.return_value = _make_device()

    sub = EventHookSubscriber(_hooks_cfg(), LogiDeviceRegistry(), _make_topics(), cache)
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID))

    mock_hooks.fire_disconnect.assert_not_called()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_connect_fires_after_startup_disconnect_of_never_connected_device(mock_hooks):
    registry = LogiDeviceRegistry()
    registry.register(WPID, _make_device())

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID))
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))

    mock_hooks.fire_disconnect.assert_not_called()
    mock_hooks.fire_connect.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD)


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_disconnect_skipped_for_unknown_device(mock_hooks):
    sub = EventHookSubscriber(_hooks_cfg(), LogiDeviceRegistry(), _make_topics(), _empty_cache())
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID))

    mock_hooks.fire_disconnect.assert_not_called()


# ── Host Change ──────────────────────────────────────────────────────────────


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_host_change_fires_for_known_device(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(WPID, device)

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    sub.notify(HostChangeEvent(slot=1, pid=PID, target_host=2))

    mock_hooks.fire_switch.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD, 2, source="device")


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_host_change_skipped_for_unknown_device(mock_hooks):
    sub = EventHookSubscriber(_hooks_cfg(), LogiDeviceRegistry(), _make_topics(), _empty_cache())
    sub.notify(HostChangeEvent(slot=1, pid=PID, target_host=0))

    mock_hooks.fire_switch.assert_not_called()


# ── Irrelevant events ───────────────────────────────────────────────────────


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_ignores_non_relevant_events(mock_hooks):
    sub = EventHookSubscriber(_hooks_cfg(), LogiDeviceRegistry(), _make_topics(), _empty_cache())
    sub.notify("some other event")

    mock_hooks.fire_connect.assert_not_called()
    mock_hooks.fire_disconnect.assert_not_called()
    mock_hooks.fire_switch.assert_not_called()


# ── Idempotence (per-wpid state dedup) ───────────────────────────────────────


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_duplicate_connect_fires_hook_only_once(mock_hooks):
    """Sending two connect events for the same wpid fires fire_connect exactly once."""
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(WPID, device)

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    event = DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID)
    sub.notify(event)
    sub.notify(event)

    mock_hooks.fire_connect.assert_called_once()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_connect_disconnect_connect_fires_connect_hook_twice(mock_hooks):
    """Connect → disconnect → connect sequence fires connect-hook twice (once per transition)."""
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(WPID, device)

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID))
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))

    assert mock_hooks.fire_connect.call_count == 2
    assert mock_hooks.fire_disconnect.call_count == 1


# ── Friendly name preference ────────────────────────────────────────────────


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_connect_passes_friendly_name_when_set(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device(name="Wireless Keyboard MX Keys")
    device.friendly_name = "MX Keys"
    registry.register(WPID, device)

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))

    mock_hooks.fire_connect.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD)


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_host_change_passes_friendly_name_when_set(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device(name="Wireless Keyboard MX Keys")
    device.friendly_name = "MX Keys"
    registry.register(WPID, device)

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    sub.notify(HostChangeEvent(slot=1, pid=PID, target_host=2))

    mock_hooks.fire_switch.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD, 2, source="device")


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_per_wpid_isolation(mock_hooks):
    """Dedup state is tracked per wpid — event for wpid A does not dedupe wpid B."""
    wpid_b = 0x1234
    registry = LogiDeviceRegistry()
    registry.register(WPID, _make_device(wpid=WPID, name="Device A"))
    registry.register(wpid_b, _make_device(wpid=wpid_b, name="Device B"))

    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))
    sub.notify(DeviceConnectedEvent(slot=2, pid=PID, link_established=True, wpid=wpid_b))

    assert mock_hooks.fire_connect.call_count == 2


# ── Connect for devices not known at their connect event ─────────────────────


def test_subscribes_to_hid_events_and_task_progress():
    topics = _make_topics()
    EventHookSubscriber(_hooks_cfg(), LogiDeviceRegistry(), topics, _empty_cache())

    topics.hid_event.subscribe.assert_called_once()
    topics.info_progress.subscribe.assert_called_once()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_connect_fires_for_cached_device_not_yet_in_registry(mock_hooks):
    cache = MagicMock()
    cache.find_by_wpid.return_value = _make_device()

    sub = EventHookSubscriber(_hooks_cfg(), LogiDeviceRegistry(), _make_topics(), cache)
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))

    mock_hooks.fire_connect.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD)


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_connect_fires_once_discovery_gives_a_new_device_its_name(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device(name=None)
    registry.register(WPID, device)
    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())

    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))
    mock_hooks.fire_connect.assert_not_called()

    device.name = "MX Keys"
    sub.notify(_progress(device))
    sub.notify(_progress(device))

    mock_hooks.fire_connect.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD)


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_progress_does_not_repeat_connect_already_fired(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(WPID, device)
    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())

    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))
    sub.notify(_progress(device))

    mock_hooks.fire_connect.assert_called_once()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_progress_skipped_for_disconnected_device_or_failed_step(mock_hooks):
    sub = EventHookSubscriber(_hooks_cfg(), LogiDeviceRegistry(), _make_topics(), _empty_cache())
    disconnected = _make_device()
    disconnected.connected = False

    sub.notify(_progress(disconnected))
    sub.notify(_progress(_make_device(), success=False))

    mock_hooks.fire_connect.assert_not_called()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_progress_skipped_while_role_is_unknown(mock_hooks):
    sub = EventHookSubscriber(_hooks_cfg(), LogiDeviceRegistry(), _make_topics(), _empty_cache())

    sub.notify(_progress(_make_device(role=None)))

    mock_hooks.fire_connect.assert_not_called()


# ── Edge switch ──────────────────────────────────────────────────────────────


def _edge_switch(target_host=1):
    return HostChangeEvent(slot=0, pid=0, target_host=target_host, source=SwitchSource.EDGE)


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_edge_switch_reports_the_connected_keyboard(mock_hooks):
    registry = LogiDeviceRegistry()
    registry.register(0x4082, _make_device(wpid=0x4082, slot=2, role=ROLE_MOUSE, name="MX Master"))
    registry.register(WPID, _make_device())

    EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache()).notify(_edge_switch())

    mock_hooks.fire_switch.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD, 1, source="edge")


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_swipe_switch_reports_the_representative_device_with_swipe_source(mock_hooks):
    registry = LogiDeviceRegistry()
    registry.register(WPID, _make_device())
    event = HostChangeEvent(slot=0, pid=0, target_host=1, source=SwitchSource.SWIPE)

    EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache()).notify(event)

    mock_hooks.fire_switch.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD, 1, source="swipe")


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_queued_swipe_does_not_run_a_switch_hook_after_shutdown(mock_hooks):
    registry = LogiDeviceRegistry()
    registry.register(WPID, _make_device())
    subscriber = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache(), lambda: True)

    subscriber.notify(HostChangeEvent(slot=0, pid=0, target_host=1, source=SwitchSource.SWIPE))

    mock_hooks.fire_switch.assert_not_called()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_edge_switch_prefers_a_disconnected_keyboard_over_the_mouse(mock_hooks):
    registry = LogiDeviceRegistry()
    keyboard = _make_device()
    keyboard.connected = False
    registry.register(0x4082, _make_device(wpid=0x4082, slot=2, role=ROLE_MOUSE, name="MX Master"))
    registry.register(WPID, keyboard)

    EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache()).notify(_edge_switch())

    mock_hooks.fire_switch.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD, 1, source="edge")


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_edge_switch_prefers_a_connected_device_among_non_keyboards(mock_hooks):
    registry = LogiDeviceRegistry()
    away = _make_device(wpid=0x4083, slot=3, role=ROLE_MOUSE, name="MX Anywhere")
    away.connected = False
    registry.register(0x4083, away)
    registry.register(0x4082, _make_device(wpid=0x4082, slot=2, role=ROLE_MOUSE, name="MX Master"))

    EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache()).notify(_edge_switch())

    mock_hooks.fire_switch.assert_called_once_with(_hooks_cfg(), "MX Master", ROLE_MOUSE, 1, source="edge")


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_edge_switch_without_named_devices_fires_nothing(mock_hooks):
    registry = LogiDeviceRegistry()
    registry.register(WPID, _make_device(name=None))

    EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache()).notify(_edge_switch())

    mock_hooks.fire_switch.assert_not_called()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_edge_switch_without_a_change_host_device_fires_nothing(mock_hooks):
    """No device was switched, so a SWITCH hook would report something that did not happen."""
    registry = LogiDeviceRegistry()
    registry.register(WPID, _make_device(features={0x1B04: 9}))

    EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache()).notify(_edge_switch())

    mock_hooks.fire_switch.assert_not_called()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_device_switch_does_not_need_the_eligibility_check(mock_hooks):
    registry = LogiDeviceRegistry()
    registry.register(WPID, _make_device(features={}))

    EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache()).notify(
        HostChangeEvent(slot=1, pid=PID, target_host=2)
    )

    mock_hooks.fire_switch.assert_called_once()


# ── Delayed old-address disconnects ──────────────────────────────────────────


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_old_address_disconnect_after_move_does_not_fire_disconnect_hook(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device(slot=1)
    registry.register(WPID, device)
    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())

    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))
    device.slot = 2
    sub.notify(DeviceConnectedEvent(slot=2, pid=PID, link_established=True, wpid=WPID))
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID))

    mock_hooks.fire_connect.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD)
    mock_hooks.fire_disconnect.assert_not_called()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_cached_device_move_ignores_old_address_disconnect_hook(mock_hooks):
    cache = MagicMock()
    cached = _make_device(slot=1)
    cache.find_by_wpid.return_value = cached
    sub = EventHookSubscriber(_hooks_cfg(), LogiDeviceRegistry(), _make_topics(), cache)

    sub.notify(DeviceConnectedEvent(slot=2, pid=PID, link_established=True, wpid=WPID))
    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=False, wpid=WPID))

    mock_hooks.fire_connect.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD)
    mock_hooks.fire_disconnect.assert_not_called()


@patch("cleverswitch.subscriber.event_hook_subscriber.hooks")
def test_current_address_disconnect_after_move_still_fires_disconnect_hook(mock_hooks):
    registry = LogiDeviceRegistry()
    device = _make_device(slot=1)
    registry.register(WPID, device)
    sub = EventHookSubscriber(_hooks_cfg(), registry, _make_topics(), _empty_cache())

    sub.notify(DeviceConnectedEvent(slot=1, pid=PID, link_established=True, wpid=WPID))
    device.slot = 2
    sub.notify(DeviceConnectedEvent(slot=2, pid=PID, link_established=True, wpid=WPID))
    sub.notify(DeviceConnectedEvent(slot=2, pid=PID, link_established=False, wpid=WPID))

    mock_hooks.fire_connect.assert_called_once()
    mock_hooks.fire_disconnect.assert_called_once_with(_hooks_cfg(), "MX Keys", ROLE_KEYBOARD)
