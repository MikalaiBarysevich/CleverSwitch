"""Device discovery across all connection types.

Finds receivers (Bolt / Unifying — several Logitech devices behind one HID device) and Bluetooth
devices (one HID device each) from OS hotplug notifications. LinkManager keeps one DeviceLink per
HID product id (see link_factory.py), which owns an HID channel thread per HID collection and the
pid's EventListener.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from ..edgeswitch.backend_factory import start_edge_switch
from ..event.hotplug_resync_event import HotplugResyncEvent
from ..event.set_report_flag_event import SetReportFlagEvent
from ..hidpp.constants import FEATURE_REPROG_CONTROLS_V4, KEY_FLAG_ANALYTICS
from ..hotplug.backend_factory import create_backend
from ..model.context.app_context import AppContext
from ..registry.logi_device_registry import LogiDeviceRegistry
from ..subscriber.edge_backend_revive_subscriber import BackendReviveSubscriber
from ..swipeswitch.backend_factory import start_swipe_switch
from ..topic.topics import Topics
from ..util.util import SYSTEM_WINDOWS, get_system
from .link_manager import LinkManager

log = logging.getLogger(__name__)


def discover(app_context: AppContext) -> None:
    topics: Topics = app_context.topics
    manager = LinkManager(topics, verbose_extra=app_context.config.arguments_settings.verbose_extra)
    backend = create_backend(topics)
    backend.start()

    log.info("Starting device discovery…")
    edge_backend = None
    swipe_backend = None
    try:
        edge, swipe = app_context.config.edge_switch, app_context.config.swipe_switch
        # Windows allows just one Raw Input target per device class in this process.
        shared = get_system() == SYSTEM_WINDOWS and edge.enabled and swipe.enabled
        if not shared:
            edge_backend = start_edge_switch(edge, topics)
            if edge_backend is not None:
                BackendReviveSubscriber(edge_backend, topics)
        topics.hotplug.publish(HotplugResyncEvent(slot=0, pid=0))
        swipe_backend = start_swipe_switch(swipe, topics, shared_edge=edge if shared else None)
        if swipe_backend is not None:
            BackendReviveSubscriber(swipe_backend, topics)
        app_context.shutdown.wait()
    finally:
        # Stop both gesture readers before the keys are un-diverted. Each step is isolated so
        # one failure cannot leave keys diverted or links open.
        if edge_backend is not None:
            _run_quietly("stop edge switch", edge_backend.stop)
        if swipe_backend is not None:
            _run_quietly("stop swipe switch", swipe_backend.stop)
        _run_quietly("stop hotplug", backend.stop)
        _run_quietly("un-divert keys", lambda: _undivert_all(app_context.device_registry, topics))
        manager.close_all()


def _run_quietly(step: str, action: Callable[[], None]) -> None:
    try:
        action()
    except Exception:
        log.exception(f"Shutdown step failed: {step}")


def _undivert_all(device_registry: LogiDeviceRegistry, topics: Topics) -> None:
    for device in device_registry.all_entries():
        if KEY_FLAG_ANALYTICS in device.supported_flags:
            continue
        if device.available_features.get(FEATURE_REPROG_CONTROLS_V4) is None:
            continue
        topics.flags.publish(
            SetReportFlagEvent(
                slot=device.slot,
                pid=device.pid,
                wpid=device.wpid,
                enable=False,
            )
        )
    time.sleep(0.1)
