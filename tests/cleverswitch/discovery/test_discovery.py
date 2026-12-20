"""Unit tests for discovery.py — background device discovery loop."""

from __future__ import annotations

import logging
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from cleverswitch.discovery.discovery import _undivert_all, discover
from cleverswitch.discovery.link_manager import LinkManager
from cleverswitch.errors.errors import HotplugError
from cleverswitch.event.hotplug_resync_event import HotplugResyncEvent
from cleverswitch.event.set_report_flag_event import SetReportFlagEvent
from cleverswitch.gateway.device_link import DeviceLink
from cleverswitch.gateway.gatt_channel import GattChannel
from cleverswitch.gateway.hid_channel import HidChannel
from cleverswitch.gateway.write_router import WriteRouter
from cleverswitch.hidpp.constants import (
    BOLT_PID,
    CONNECTION_RECEIVER,
    FEATURE_CHANGE_HOST,
    FEATURE_REPROG_CONTROLS_V4,
    HOST_SWITCH_CIDS,
    KEY_FLAG_ANALYTICS,
    KEY_FLAG_DIVERTABLE,
)
from cleverswitch.hidpp.transport import HidDeviceInfo
from cleverswitch.listener.event_listener import EventListener
from cleverswitch.model.context.app_context import AppContext
from cleverswitch.model.logi_device import ROLE_KEYBOARD, ROLE_MOUSE, LogiDevice
from cleverswitch.registry.logi_device_registry import LogiDeviceRegistry
from cleverswitch.subscriber.set_report_flag_subscriber import SetReportFlagSubscriber
from cleverswitch.topic.topic import Topic
from cleverswitch.topic.topics import Topics

BT_PID = 0xB35B


def _make_topics(flags=None, write=None):
    return Topics(
        hid_event=MagicMock(spec=Topic),
        write=write if write is not None else MagicMock(spec=Topic),
        device_info=MagicMock(spec=Topic),
        flags=flags if flags is not None else MagicMock(spec=Topic),
        info_progress=MagicMock(spec=Topic),
    )


def _make_device(*, wpid=0x407B, pid=BOLT_PID, slot=1, role=ROLE_KEYBOARD, features=None, supported_flags=None):
    if features is None:
        features = {FEATURE_REPROG_CONTROLS_V4: 8, FEATURE_CHANGE_HOST: 9}
    if supported_flags is None:
        supported_flags = {KEY_FLAG_DIVERTABLE}
    return LogiDevice(
        wpid=wpid,
        pid=pid,
        slot=slot,
        role=role,
        available_features=features,
        supported_flags=set(supported_flags),
    )


def _active_link(topics, pid=BOLT_PID, gatt=None, connected=True):
    listener = MagicMock(spec=EventListener)
    link = DeviceLink(pid, CONNECTION_RECEIVER, topics, listener, WriteRouter())
    channel = MagicMock(spec=HidChannel)
    channel.connected = connected
    link.attach(lambda _info: channel, gatt)
    info = HidDeviceInfo(
        path=b"/dev/hidraw0",
        vid=0x046D,
        pid=pid,
        usage_page=0xFF00,
        usage=0x0002,
        connection_type=CONNECTION_RECEIVER,
    )
    link.update([info])
    link.on_hid_state_changed()
    return link, channel


def _manager_for(links):
    manager = MagicMock(spec=LinkManager)
    manager.link_for.side_effect = lambda pid: links.get(pid)
    return manager


def _make_app_context(shutdown=None, registry=None, topics=None):
    if shutdown is None:
        shutdown = threading.Event()
    if registry is None:
        registry = LogiDeviceRegistry()
    if topics is None:
        topics = _make_topics()
    config = MagicMock()
    config.arguments_settings.verbose_extra = False
    return AppContext(device_registry=registry, topics=topics, config=config, shutdown=shutdown)


def _patch_wiring(mocker):
    mocker.patch("cleverswitch.discovery.discovery.get_system", return_value="Linux")
    manager_cls = mocker.patch("cleverswitch.discovery.discovery.LinkManager")
    create_backend = mocker.patch("cleverswitch.discovery.discovery.create_backend")
    undivert = mocker.patch("cleverswitch.discovery.discovery._undivert_all")
    start_edge = mocker.patch("cleverswitch.discovery.discovery.start_edge_switch")
    mocker.patch("cleverswitch.discovery.discovery.start_swipe_switch", return_value=None)
    order = MagicMock()
    order.attach_mock(create_backend.return_value.start, "backend_start")
    order.attach_mock(start_edge, "edge_start")
    order.attach_mock(start_edge.return_value.stop, "edge_stop")
    order.attach_mock(create_backend.return_value.stop, "backend_stop")
    order.attach_mock(undivert, "undivert")
    order.attach_mock(manager_cls.return_value.close_all, "close_all")
    return manager_cls, create_backend, undivert, order


def _stopped_context():
    shutdown = threading.Event()
    shutdown.set()
    return _make_app_context(shutdown=shutdown)


def test_discover_builds_the_link_manager_on_the_hotplug_topic(mocker):
    manager_cls, _, _, _ = _patch_wiring(mocker)
    ctx = _stopped_context()

    discover(ctx)

    manager_cls.assert_called_once_with(ctx.topics, verbose_extra=False)


def test_discover_resyncs_after_the_backend_is_registered(mocker):
    _, create_backend, _, _ = _patch_wiring(mocker)
    ctx = _stopped_context()
    ctx.topics.hotplug = MagicMock(spec=Topic)
    ctx.topics.hotplug.publish.side_effect = lambda _e: create_backend.return_value.start.assert_called_once()

    discover(ctx)

    create_backend.assert_called_once_with(ctx.topics)
    ctx.topics.hotplug.publish.assert_called_once_with(HotplugResyncEvent(slot=0, pid=0))


def test_discover_tears_down_in_order_on_shutdown(mocker):
    manager_cls, _, undivert, order = _patch_wiring(mocker)
    ctx = _stopped_context()

    discover(ctx)

    assert [c[0] for c in order.mock_calls] == [
        "backend_start",
        "edge_start",
        "edge_stop",
        "backend_stop",
        "undivert",
        "close_all",
    ]
    undivert.assert_called_once_with(ctx.device_registry, ctx.topics, manager_cls.return_value)


def test_discover_starts_edge_switch_from_config(mocker):
    _patch_wiring(mocker)
    start_edge = mocker.patch("cleverswitch.discovery.discovery.start_edge_switch")
    ctx = _stopped_context()

    discover(ctx)

    start_edge.assert_called_once_with(ctx.config.edge_switch, ctx.topics)


def test_discover_starts_revives_and_stops_swipe_switch(mocker):
    _, backend, _, order = _patch_wiring(mocker)
    swipe = mocker.patch("cleverswitch.discovery.discovery.start_swipe_switch")
    reviver = mocker.patch("cleverswitch.discovery.discovery.BackendReviveSubscriber")
    order.attach_mock(swipe.return_value.stop, "swipe_stop")
    ctx = _stopped_context()
    ctx.topics.hotplug = MagicMock(spec=Topic)

    def start_swipe(*_, shared_edge):
        assert shared_edge is None
        ctx.topics.hotplug.publish.assert_called_once_with(HotplugResyncEvent(slot=0, pid=0))
        return swipe.return_value

    swipe.side_effect = start_swipe

    discover(ctx)

    swipe.assert_called_once_with(ctx.config.swipe_switch, ctx.topics, shared_edge=None)
    reviver.assert_any_call(swipe.return_value, ctx.topics)
    assert order.mock_calls.index(mocker.call.swipe_stop()) < order.mock_calls.index(mocker.call.backend_stop())
    backend.return_value.stop.assert_called_once()


def test_windows_registers_and_revives_a_single_reader_for_both_gestures(mocker):
    _patch_wiring(mocker)
    mocker.patch("cleverswitch.discovery.discovery.get_system", return_value="Windows")
    edge = mocker.patch("cleverswitch.discovery.discovery.start_edge_switch")
    swipe = mocker.patch("cleverswitch.discovery.discovery.start_swipe_switch")
    reviver = mocker.patch("cleverswitch.discovery.discovery.BackendReviveSubscriber")
    ctx = _stopped_context()
    ctx.config.edge_switch.enabled = ctx.config.swipe_switch.enabled = True

    discover(ctx)

    edge.assert_not_called()
    swipe.assert_called_once_with(ctx.config.swipe_switch, ctx.topics, shared_edge=ctx.config.edge_switch)
    reviver.assert_called_once_with(swipe.return_value, ctx.topics)
    swipe.return_value.stop.assert_called_once()


def test_discover_finishes_teardown_when_a_step_fails(mocker, caplog):
    manager_cls, create_backend, undivert, _ = _patch_wiring(mocker)
    edge = mocker.patch("cleverswitch.discovery.discovery.start_edge_switch").return_value
    edge.stop.side_effect = OSError("bad fd")
    create_backend.return_value.stop.side_effect = RuntimeError("netlink")

    discover(_stopped_context())

    undivert.assert_called_once()
    manager_cls.return_value.close_all.assert_called_once()
    assert "stop edge switch" in caplog.text
    assert "stop hotplug" in caplog.text


def test_discover_sets_shutdown_before_cleanup_when_an_exception_starts_teardown(mocker):
    _, backend, undivert, _ = _patch_wiring(mocker)
    ctx = _make_app_context()
    assert not ctx.shutdown.is_set()
    edge = mocker.patch("cleverswitch.discovery.discovery.start_edge_switch").return_value
    saw_shutdown = []
    edge.stop.side_effect = lambda: saw_shutdown.append(ctx.shutdown.is_set())
    ctx.topics.hotplug = MagicMock(spec=Topic)
    ctx.topics.hotplug.publish.side_effect = RuntimeError("resync failed")

    with pytest.raises(RuntimeError, match="resync failed"):
        discover(ctx)

    assert ctx.shutdown.is_set()
    assert saw_shutdown == [True], "shutdown guard must be active before any cleanup step runs"
    backend.return_value.stop.assert_called_once()
    undivert.assert_called_once()


def test_discover_tolerates_edge_switch_not_started(mocker):
    _, create_backend, undivert, _ = _patch_wiring(mocker)
    mocker.patch("cleverswitch.discovery.discovery.start_edge_switch", return_value=None)

    discover(_stopped_context())

    create_backend.return_value.stop.assert_called_once()
    undivert.assert_called_once()


def test_discover_waits_for_shutdown(mocker):
    _patch_wiring(mocker)
    ctx = _make_app_context()
    worker = threading.Thread(target=discover, args=(ctx,), daemon=True)
    worker.start()
    worker.join(timeout=0.2)
    assert worker.is_alive()

    ctx.shutdown.set()
    worker.join(timeout=2.0)

    assert not worker.is_alive()


def test_discover_propagates_a_backend_that_cannot_start(mocker):
    manager_cls, create_backend, undivert, _ = _patch_wiring(mocker)
    create_backend.return_value.start.side_effect = HotplugError("no netlink")
    ctx = _stopped_context()
    ctx.topics.hotplug = MagicMock(spec=Topic)

    with pytest.raises(HotplugError):
        discover(ctx)

    ctx.topics.hotplug.publish.assert_not_called()
    undivert.assert_not_called()


# ── _undivert_all ─────────────────────────────────────────────────────────────


def _pipeline(registry):
    flags = Topic()
    write = Topic()
    topics = _make_topics(flags=flags, write=write)
    SetReportFlagSubscriber(registry, topics)
    return topics, flags, write


def _start_worker(registry, topics, manager, timeout=5.0):
    worker = threading.Thread(
        target=_undivert_all,
        args=(registry, topics, manager),
        kwargs={"timeout": timeout},
        daemon=True,
    )
    worker.start()
    return worker


def test_undivert_all_publishes_set_report_flag_event_with_enable_false():
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(device.wpid, device)
    divert_topic = MagicMock(spec=Topic)
    topics = _make_topics(flags=divert_topic)
    manager = MagicMock(spec=LinkManager)
    manager.link_for.return_value = SimpleNamespace(has_write_channel=True)

    def publish(event):
        assert isinstance(event, SetReportFlagEvent)
        assert event.enable is False
        for _ in event.cids:
            event.on_write_attempted()

    divert_topic.publish.side_effect = publish

    _undivert_all(registry, topics, manager, timeout=0.1)

    divert_topic.publish.assert_called_once()
    event = divert_topic.publish.call_args[0][0]
    assert event.cids == set(HOST_SWITCH_CIDS)
    assert event.on_write_attempted is not None


def test_undivert_all_waits_for_actual_link_write_attempts_before_returning():
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(device.wpid, device)
    topics, _, _ = _pipeline(registry)
    link, channel = _active_link(topics)
    first_attempt = threading.Event()
    release = threading.Event()
    written = []

    def submit(msg):
        written.append(msg)
        if len(written) == 1:
            first_attempt.set()
            release.wait(1.0)

    channel.submit.side_effect = submit
    worker = _start_worker(registry, topics, _manager_for({device.pid: link}), timeout=1.0)
    try:
        assert first_attempt.wait(1.0)
        worker.join(timeout=0.1)
        assert worker.is_alive(), "shutdown must wait until the in-flight write attempt returns"
    finally:
        release.set()
        worker.join(timeout=1.0)

    assert not worker.is_alive()
    assert len(written) == len(HOST_SWITCH_CIDS)


def test_undivert_all_waits_for_every_device_on_shared_and_separate_links():
    registry = LogiDeviceRegistry()
    keyboard = _make_device(wpid=0x407B, pid=BOLT_PID, slot=1)
    mouse = _make_device(wpid=0x4082, pid=BOLT_PID, slot=2, role=ROLE_MOUSE)
    bluetooth = _make_device(wpid=0x408A, pid=BT_PID, slot=0xFF)
    for device in (keyboard, mouse, bluetooth):
        registry.register(device.wpid, device)
    topics, _, _ = _pipeline(registry)
    bolt_link, bolt_channel = _active_link(topics, pid=BOLT_PID)
    bt_link, bt_channel = _active_link(topics, pid=BT_PID)
    bt_attempt = threading.Event()
    release = threading.Event()
    bt_written = []

    def submit_bt(msg):
        bt_written.append(msg)
        if len(bt_written) == 1:
            bt_attempt.set()
            release.wait(1.0)

    bt_channel.submit.side_effect = submit_bt
    manager = _manager_for({BOLT_PID: bolt_link, BT_PID: bt_link})
    worker = _start_worker(registry, topics, manager, timeout=1.0)
    try:
        assert bt_attempt.wait(1.0)
        worker.join(timeout=0.1)
        assert worker.is_alive(), "one slow link must not end the wait while other attempts are pending"
    finally:
        release.set()
        worker.join(timeout=1.0)

    assert not worker.is_alive()
    assert bolt_channel.submit.call_count == 2 * len(HOST_SWITCH_CIDS)
    assert len(bt_written) == len(HOST_SWITCH_CIDS)


def test_undivert_all_completes_when_a_link_write_raises():
    registry = LogiDeviceRegistry()
    device = _make_device(wpid=0x408A, pid=BT_PID, slot=0xFF)
    registry.register(device.wpid, device)
    topics, _, _ = _pipeline(registry)
    gatt = MagicMock(spec=GattChannel)
    gatt.write.side_effect = RuntimeError("BLE stack failed")
    link, channel = _active_link(topics, pid=BT_PID, gatt=gatt)
    worker = _start_worker(registry, topics, _manager_for({device.pid: link}), timeout=5.0)

    worker.join(timeout=1.0)

    assert not worker.is_alive(), "a failed write attempt must still release the shutdown wait"
    assert gatt.write.call_count == len(HOST_SWITCH_CIDS)
    channel.submit.assert_not_called()


def test_undivert_all_wait_is_bounded_and_logs_outstanding_attempts(caplog):
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(device.wpid, device)
    topics, _, _ = _pipeline(registry)
    link, channel = _active_link(topics)
    release = threading.Event()
    started = threading.Event()

    def submit(_msg):
        started.set()
        release.wait(1.0)

    channel.submit.side_effect = submit
    try:
        with caplog.at_level(logging.WARNING):
            begin = time.monotonic()
            _undivert_all(registry, topics, _manager_for({device.pid: link}), timeout=0.1)
            elapsed = time.monotonic() - begin
        assert started.wait(1.0)
        assert 0.09 <= elapsed < 2.0
        assert f"3 of {len(HOST_SWITCH_CIDS)} incomplete" in caplog.text
        assert "not attempted" not in caplog.text
    finally:
        release.set()


def test_undivert_all_skips_missing_link_without_waiting(caplog):
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(device.wpid, device)
    topics = _make_topics()
    manager = MagicMock(spec=LinkManager)
    manager.link_for.return_value = None

    begin = time.monotonic()
    with caplog.at_level(logging.DEBUG):
        _undivert_all(registry, topics, manager, timeout=5.0)

    assert time.monotonic() - begin < 0.5
    topics.flags.publish.assert_not_called()
    assert "Skipping un-divert" in caplog.text


def test_undivert_all_skips_link_without_usable_write_channel_without_waiting():
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(device.wpid, device)
    topics = _make_topics()
    manager = MagicMock(spec=LinkManager)
    manager.link_for.return_value = SimpleNamespace(has_write_channel=False)

    begin = time.monotonic()
    _undivert_all(registry, topics, manager, timeout=5.0)

    assert time.monotonic() - begin < 0.5
    topics.flags.publish.assert_not_called()


def test_undivert_all_cleans_up_a_partially_disconnected_link_with_an_open_collection():
    registry = LogiDeviceRegistry()
    device = _make_device()
    registry.register(device.wpid, device)
    topics, _, _ = _pipeline(registry)
    listener = MagicMock(spec=EventListener)
    link = DeviceLink(
        BOLT_PID,
        CONNECTION_RECEIVER,
        topics,
        listener,
        WriteRouter(),
        frozenset({(0xFF00, 1), (0xFF00, 2)}),
    )
    short = MagicMock(spec=HidChannel)
    short.connected = True
    long = MagicMock(spec=HidChannel)
    long.connected = False
    channels = iter([short, long])
    link.attach(lambda _info: next(channels))
    short_info = HidDeviceInfo(
        path=b"/dev/hidraw0",
        vid=0x046D,
        pid=BOLT_PID,
        usage_page=0xFF00,
        usage=1,
        connection_type=CONNECTION_RECEIVER,
    )
    long_info = HidDeviceInfo(
        path=b"/dev/hidraw1",
        vid=0x046D,
        pid=BOLT_PID,
        usage_page=0xFF00,
        usage=2,
        connection_type=CONNECTION_RECEIVER,
    )
    link.update([short_info, long_info])
    link.on_hid_state_changed()
    assert not link.present

    _undivert_all(registry, topics, _manager_for({device.pid: link}), timeout=5.0)

    assert short.submit.call_count == len(HOST_SWITCH_CIDS)
    long.submit.assert_not_called()


def test_undivert_all_cleans_up_a_link_with_only_a_subscribed_gatt_channel():
    registry = LogiDeviceRegistry()
    device = _make_device(wpid=0x408A, pid=BT_PID, slot=0xFF)
    registry.register(device.wpid, device)
    topics, _, _ = _pipeline(registry)
    gatt = MagicMock(spec=GattChannel)
    gatt.subscribed = threading.Event()
    gatt.subscribed.set()
    link, _ = _active_link(topics, pid=BT_PID, gatt=gatt, connected=False)

    _undivert_all(registry, topics, _manager_for({device.pid: link}), timeout=5.0)

    assert gatt.write.call_count == len(HOST_SWITCH_CIDS)


def test_undivert_all_skips_device_without_reprog_feature():
    registry = LogiDeviceRegistry()
    device = _make_device(slot=2, role=ROLE_MOUSE, features={FEATURE_CHANGE_HOST: 9})
    registry.register(device.wpid, device)
    topics = _make_topics()
    manager = MagicMock(spec=LinkManager)

    _undivert_all(registry, topics, manager, timeout=5.0)

    topics.flags.publish.assert_not_called()
    manager.link_for.assert_not_called()


def test_undivert_all_skips_device_without_divertable_flag():
    registry = LogiDeviceRegistry()
    device = _make_device(supported_flags=set())
    registry.register(device.wpid, device)
    topics = _make_topics()
    manager = MagicMock(spec=LinkManager)

    _undivert_all(registry, topics, manager, timeout=5.0)

    topics.flags.publish.assert_not_called()
    manager.link_for.assert_not_called()


def test_undivert_all_skips_device_with_analytics_flag():
    registry = LogiDeviceRegistry()
    device = _make_device(supported_flags={KEY_FLAG_ANALYTICS, KEY_FLAG_DIVERTABLE})
    registry.register(device.wpid, device)
    topics = _make_topics()
    manager = MagicMock(spec=LinkManager)

    _undivert_all(registry, topics, manager, timeout=5.0)

    topics.flags.publish.assert_not_called()
    manager.link_for.assert_not_called()


def test_undivert_all_with_no_devices_returns_without_waiting():
    registry = LogiDeviceRegistry()
    topics = _make_topics()
    manager = MagicMock(spec=LinkManager)

    begin = time.monotonic()
    _undivert_all(registry, topics, manager, timeout=5.0)

    assert time.monotonic() - begin < 0.5
    topics.flags.publish.assert_not_called()
    manager.link_for.assert_not_called()


def test_discover_revives_edge_switch_on_device_connection(mocker):
    _patch_wiring(mocker)
    edge = mocker.patch("cleverswitch.discovery.discovery.start_edge_switch").return_value
    reviver = mocker.patch("cleverswitch.discovery.discovery.BackendReviveSubscriber")
    ctx = _stopped_context()

    discover(ctx)

    reviver.assert_called_once_with(edge, ctx.topics)
