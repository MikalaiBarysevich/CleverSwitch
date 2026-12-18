import sys
import threading
from queue import Queue
from types import ModuleType
from unittest.mock import MagicMock

import pytest

from cleverswitch.edgeswitch.edge_detector import EdgeDetector
from cleverswitch.edgeswitch.edge_sink import EdgeSink
from cleverswitch.edgeswitch.geometry import Rect
from cleverswitch.event.edge_touched_event import EdgeTouchedEvent
from cleverswitch.event.host_change_event import SwitchSource
from cleverswitch.event.swipe_event import SwipeEvent
from cleverswitch.hidpp.constants import BOLT_PID, FEATURE_CHANGE_HOST
from cleverswitch.model.config.edge import Edge
from cleverswitch.model.config.edge_switch_config import EdgeSwitchConfig
from cleverswitch.model.config.modifier import Modifier
from cleverswitch.model.config.swipe_direction import SwipeDirection
from cleverswitch.model.config.swipe_switch_config import SwipeSwitchConfig
from cleverswitch.model.logi_device import ROLE_MOUSE, LogiDevice
from cleverswitch.registry.logi_device_registry import LogiDeviceRegistry
from cleverswitch.subscriber.edge_switch_subscriber import EdgeSwitchSubscriber
from cleverswitch.subscriber.host_change_subscriber import HostChangeSubscriber
from cleverswitch.subscriber.swipe_switch_subscriber import SwipeSwitchSubscriber
from cleverswitch.swipeswitch.backend_factory import start_swipe_switch
from cleverswitch.swipeswitch.swipe_detector import SwipeDetector
from cleverswitch.swipeswitch.swipe_sink import SwipeSink
from cleverswitch.topic.topic import Topic
from cleverswitch.topic.topics import Topics


def _topics():
    return Topics(
        hid_event=Topic(), write=MagicMock(spec=Topic), device_info=Topic(), flags=Topic(), info_progress=Topic()
    )


def _config():
    return SwipeSwitchConfig(
        enabled=True, modifiers=Modifier.CTRL, distance_counts=200, directions={SwipeDirection.RIGHT: 1}
    )


def test_disabled_and_unsupported_backends_do_not_start(mocker, caplog):
    get_system = mocker.patch("cleverswitch.swipeswitch.backend_factory.get_system", return_value="Plan9")
    assert start_swipe_switch(SwipeSwitchConfig(), _topics()) is None
    get_system.assert_not_called()
    assert start_swipe_switch(_config(), _topics()) is None
    assert "not supported on Plan9" in caplog.text


@pytest.mark.parametrize("with_edge", [False, True])
def test_windows_uses_one_loop_and_publishes_to_each_enabled_topic(mocker, with_edge):
    mocker.patch("cleverswitch.swipeswitch.backend_factory.get_system", return_value="Windows")
    user32 = mocker.patch("cleverswitch.edgeswitch.windows.user32.User32")
    loop = mocker.patch("cleverswitch.edgeswitch.windows.raw_input_loop.RawInputLoop")
    stop = threading.Event()
    loop.return_value.run.side_effect = lambda: stop.wait(2)
    loop.return_value.interrupt.side_effect = stop.set
    topics = _topics()
    topics.edge, topics.swipe = MagicMock(), MagicMock()
    config = EdgeSwitchConfig(enabled=True, edges={Edge.LEFT: 0}) if with_edge else None
    backend = start_swipe_switch(_config(), topics, shared_edge=config)
    try:
        user32.assert_called_once()
        native, edge, swipe = loop.call_args.args
        assert native is user32.return_value
        swipe.on_snapshot(Modifier.NONE, False, ready=True)
        swipe.on_state(Modifier.CTRL, False)
        swipe.on_motion(1, 200, 0)
        topics.swipe.publish.assert_called_once_with(SwipeEvent(slot=0, pid=0, direction=SwipeDirection.RIGHT))
        if with_edge:
            edge.on_state(Modifier.CTRL, False)
            edge.on_edges(frozenset())
            edge.on_edges(frozenset({Edge.LEFT}))
            topics.edge.publish.assert_called_once_with(EdgeTouchedEvent(slot=0, pid=0, edge=Edge.LEFT))
        else:
            assert edge is None
    finally:
        backend.stop()
    loop.return_value.close.assert_called_once()


def test_mac_permission_failure_can_be_revived_without_opening_a_tap(mocker, caplog):
    mocker.patch("cleverswitch.swipeswitch.backend_factory.get_system", return_value="Darwin")
    quartz = mocker.patch("cleverswitch.swipeswitch.macos.iohid.Quartz")
    quartz.return_value.listen_access_granted.return_value = False
    backend = start_swipe_switch(_config(), _topics())
    assert "Input Monitoring" in caplog.text
    backend.revive()
    backend.stop()
    assert quartz.call_count == 2
    quartz.return_value.open_tap.assert_not_called()


def test_mac_swipe_publishes_last_report_and_interrupts_blocked_reader(mocker):
    from cleverswitch.swipeswitch.macos.iohid import DESKTOP, KEYBOARD, Value, X

    mocker.patch("cleverswitch.swipeswitch.backend_factory.get_system", return_value="Darwin")
    source = mocker.patch("cleverswitch.swipeswitch.macos.iohid.IOHID").return_value
    source.snapshot.return_value = Modifier.NONE, False
    source.now.return_value = 0
    inputs = Queue()
    inputs.put(None)
    inputs.put([Value(1, 1, 0, KEYBOARD, 0xE0, False, 1)])
    inputs.put([Value(2, 2, 0, DESKTOP, X, True, 200)])
    source.read.side_effect = lambda: inputs.get(timeout=2)
    source.interrupt.side_effect = lambda: inputs.put([])
    topics = _topics()
    published = Queue()
    topics.swipe = MagicMock(spec=Topic)
    topics.swipe.publish.side_effect = published.put

    backend = start_swipe_switch(_config(), topics)
    try:
        assert published.get(timeout=2) == SwipeEvent(slot=0, pid=0, direction=SwipeDirection.RIGHT)
    finally:
        backend.stop()
    source.interrupt.assert_called_once()
    source.close.assert_called_once()


def test_linux_motion_reaches_the_normal_host_change_pipeline(mocker, monkeypatch):
    mocker.patch("cleverswitch.swipeswitch.backend_factory.get_system", return_value="Linux")
    loop_module = ModuleType("cleverswitch.swipeswitch.linux.evdev_loop")
    monkeypatch.setitem(sys.modules, loop_module.__name__, loop_module)

    class FakeLoop:
        def __init__(self, sink, modifiers):
            self.sink = sink
            self.stopped = threading.Event()

        def run(self):
            self.sink.on_snapshot(Modifier.NONE, False, ready=True)
            self.sink.on_state(Modifier.CTRL, False)
            self.sink.on_motion(1, 200, 0)
            self.stopped.wait(2)

        def interrupt(self):
            self.stopped.set()

        def close(self):
            pass

    loop_module.EvdevLoop = FakeLoop
    topics = _topics()
    wrote = threading.Event()
    topics.write.publish.side_effect = lambda _: wrote.set()
    registry = LogiDeviceRegistry()
    registry.register(
        1, LogiDevice(wpid=1, pid=BOLT_PID, slot=1, role=ROLE_MOUSE, available_features={FEATURE_CHANGE_HOST: 5})
    )
    config = _config()
    SwipeSwitchSubscriber(config, topics, lambda: False)
    HostChangeSubscriber(registry, topics)

    backend = start_swipe_switch(config, topics)
    assert backend is not None
    try:
        assert wrote.wait(2)
    finally:
        backend.stop()
    topics.write.publish.assert_called_once()
    assert topics.write.publish.call_args.args[0].slot == 1


def test_edge_and_swipe_request_their_hosts_during_the_same_ctrl_hold():
    topics = _topics()
    requests = Queue()
    topics.hid_event = MagicMock(spec=Topic)
    topics.hid_event.publish.side_effect = requests.put
    edge_config = EdgeSwitchConfig(enabled=True, modifiers=Modifier.CTRL, edges={Edge.LEFT: 0})
    swipe_config = SwipeSwitchConfig(
        enabled=True, modifiers=Modifier.CTRL, distance_counts=200, directions={SwipeDirection.LEFT: 1}
    )
    EdgeSwitchSubscriber(edge_config, topics)
    SwipeSwitchSubscriber(swipe_config, topics, lambda: False)
    edge = EdgeSink(
        EdgeDetector(frozenset(edge_config.edges), edge_config.modifiers, edge_config.cooldown_ms / 1000),
        lambda direction: topics.edge.publish(EdgeTouchedEvent(slot=0, pid=0, edge=direction)),
        lambda: False,
    )
    swipe = SwipeSink(
        SwipeDetector(swipe_config),
        lambda direction: topics.swipe.publish(SwipeEvent(slot=0, pid=0, direction=direction)),
        lambda: False,
    )
    swipe.on_snapshot(Modifier.NONE, False, ready=True)
    edge.on_state(Modifier.CTRL, False)
    swipe.on_state(Modifier.CTRL, False)

    bounds = Rect(0, 0, 800, 600)
    edge.on_motion(lambda: (200, 300, bounds))
    swipe.on_motion(1, -200, 0)
    edge.on_motion(lambda: (0, 300, bounds))

    # Both requests arrive before either detector sees a release. Their topics run on separate threads.
    received = [requests.get(timeout=2) for _ in range(2)]
    assert {event.source: event.target_host for event in received} == {SwitchSource.EDGE: 0, SwitchSource.SWIPE: 1}


def test_unavailable_linux_reader_remains_revivable(mocker, monkeypatch, caplog):
    mocker.patch("cleverswitch.swipeswitch.backend_factory.get_system", return_value="Linux")
    loop_module = ModuleType("cleverswitch.swipeswitch.linux.evdev_loop")
    loop_module.EvdevLoop = MagicMock(side_effect=OSError("libevdev unavailable"))
    monkeypatch.setitem(sys.modules, loop_module.__name__, loop_module)

    backend = start_swipe_switch(_config(), _topics())
    assert backend is not None
    assert "libevdev unavailable" in caplog.text

    backend.revive()
    backend.stop()
    assert loop_module.EvdevLoop.call_count == 2
