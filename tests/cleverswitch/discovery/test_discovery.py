"""Unit tests for discovery.py — background device discovery loop."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

import pytest

from cleverswitch.discovery.discovery import _undivert_all, discover
from cleverswitch.errors.errors import HotplugError
from cleverswitch.event.hotplug_resync_event import HotplugResyncEvent
from cleverswitch.event.set_report_flag_event import SetReportFlagEvent
from cleverswitch.hidpp.constants import (
    BOLT_PID,
    FEATURE_CHANGE_HOST,
    FEATURE_REPROG_CONTROLS_V4,
    KEY_FLAG_ANALYTICS,
)
from cleverswitch.model.context.app_context import AppContext
from cleverswitch.model.logi_device import ROLE_KEYBOARD, ROLE_MOUSE, LogiDevice
from cleverswitch.registry.logi_device_registry import LogiDeviceRegistry
from cleverswitch.topic.topic import Topic
from cleverswitch.topic.topics import Topics


def _make_app_context(shutdown=None, registry=None, topics=None):
    if shutdown is None:
        shutdown = threading.Event()
    if registry is None:
        registry = LogiDeviceRegistry()
    if topics is None:
        topics = Topics(
            hid_event=MagicMock(spec=Topic),
            write=MagicMock(spec=Topic),
            device_info=MagicMock(spec=Topic),
            flags=MagicMock(spec=Topic),
            info_progress=MagicMock(spec=Topic),
        )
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
    _, _, _, order = _patch_wiring(mocker)

    discover(_stopped_context())

    assert [c[0] for c in order.mock_calls] == [
        "backend_start",
        "edge_start",
        "edge_stop",
        "backend_stop",
        "undivert",
        "close_all",
    ]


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


def test_undivert_all_publishes_set_report_flag_event_with_enable_false(mocker):
    mocker.patch("cleverswitch.discovery.discovery.time.sleep")
    registry = LogiDeviceRegistry()
    device = LogiDevice(
        wpid=0x407B,
        pid=BOLT_PID,
        slot=1,
        role=ROLE_KEYBOARD,
        available_features={FEATURE_REPROG_CONTROLS_V4: 8, FEATURE_CHANGE_HOST: 9},
    )
    registry.register(0x407B, device)
    divert_topic = MagicMock()
    topics = Topics(
        hid_event=MagicMock(spec=Topic),
        write=MagicMock(spec=Topic),
        device_info=MagicMock(spec=Topic),
        flags=divert_topic,
        info_progress=MagicMock(spec=Topic),
    )

    _undivert_all(registry, topics)

    divert_topic.publish.assert_called_once()
    event = divert_topic.publish.call_args[0][0]
    assert isinstance(event, SetReportFlagEvent)
    assert event.enable is False


def test_undivert_all_skips_device_without_reprog_feature(mocker):
    mocker.patch("cleverswitch.discovery.discovery.time.sleep")
    registry = LogiDeviceRegistry()
    device = LogiDevice(
        wpid=0x407B,
        pid=BOLT_PID,
        slot=2,
        role=ROLE_MOUSE,
        available_features={FEATURE_CHANGE_HOST: 9},
    )
    registry.register(0x407B, device)
    divert_topic = MagicMock()
    topics = Topics(
        hid_event=MagicMock(spec=Topic),
        write=MagicMock(spec=Topic),
        device_info=MagicMock(spec=Topic),
        flags=divert_topic,
        info_progress=MagicMock(spec=Topic),
    )

    _undivert_all(registry, topics)

    divert_topic.publish.assert_not_called()


def test_undivert_all_skips_device_with_analytics_flag(mocker):
    mocker.patch("cleverswitch.discovery.discovery.time.sleep")
    registry = LogiDeviceRegistry()
    device = LogiDevice(
        wpid=0x407B,
        pid=BOLT_PID,
        slot=1,
        role=ROLE_KEYBOARD,
        available_features={FEATURE_REPROG_CONTROLS_V4: 8, FEATURE_CHANGE_HOST: 9},
    )
    device.supported_flags = {KEY_FLAG_ANALYTICS}
    registry.register(0x407B, device)
    divert_topic = MagicMock()
    topics = Topics(
        hid_event=MagicMock(spec=Topic),
        write=MagicMock(spec=Topic),
        device_info=MagicMock(spec=Topic),
        flags=divert_topic,
        info_progress=MagicMock(spec=Topic),
    )

    _undivert_all(registry, topics)

    divert_topic.publish.assert_not_called()


def test_discover_revives_edge_switch_on_device_connection(mocker):
    _patch_wiring(mocker)
    edge = mocker.patch("cleverswitch.discovery.discovery.start_edge_switch").return_value
    reviver = mocker.patch("cleverswitch.discovery.discovery.BackendReviveSubscriber")
    ctx = _stopped_context()

    discover(ctx)

    reviver.assert_called_once_with(edge, ctx.topics)
