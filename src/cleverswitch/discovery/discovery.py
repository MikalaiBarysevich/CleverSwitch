"""Device discovery across all connection types.

Finds receivers (Bolt / Unifying — several Logitech devices behind one HID device) and Bluetooth
devices (one HID device each) from OS hotplug notifications. LinkManager keeps one DeviceLink per
HID product id (see link_factory.py), which owns an HID channel thread per HID collection and the
pid's EventListener.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from ..edgeswitch.backend_factory import start_edge_switch
from ..event.hotplug_resync_event import HotplugResyncEvent
from ..event.set_report_flag_event import SetReportFlagEvent
from ..hidpp.constants import (
    FEATURE_REPROG_CONTROLS_V4,
    HOST_SWITCH_CIDS,
    KEY_FLAG_ANALYTICS,
    KEY_FLAG_DIVERTABLE,
)
from ..hotplug.backend_factory import create_backend
from ..model.context.app_context import AppContext
from ..model.logi_device import LogiDevice
from ..registry.logi_device_registry import LogiDeviceRegistry
from ..subscriber.edge_backend_revive_subscriber import BackendReviveSubscriber
from ..swipeswitch.backend_factory import start_swipe_switch
from ..topic.topics import Topics
from ..util.util import SYSTEM_WINDOWS, get_system
from .link_manager import LinkManager

log = logging.getLogger(__name__)

# Bound on shutdown waiting for every un-divert write to be attempted by its DeviceLink.
_UNDIVERT_TIMEOUT = 2.0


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
        # Teardown can also start because startup failed rather than because the shutdown event
        # was set. Mark shutdown before cleanup so stopping guards block re-divert/re-arm traffic.
        app_context.shutdown.set()
        # Stop both gesture readers before the keys are un-diverted. Each step is isolated so
        # one failure cannot leave keys diverted or links open.
        if edge_backend is not None:
            _run_quietly("stop edge switch", edge_backend.stop)
        if swipe_backend is not None:
            _run_quietly("stop swipe switch", swipe_backend.stop)
        _run_quietly("stop hotplug", backend.stop)
        _run_quietly("un-divert keys", lambda: _undivert_all(app_context.device_registry, topics, manager))
        manager.close_all()


def _run_quietly(step: str, action: Callable[[], None]) -> None:
    try:
        action()
    except Exception:
        log.exception(f"Shutdown step failed: {step}")


def _needs_undivert(device: LogiDevice) -> bool:
    if KEY_FLAG_ANALYTICS in device.supported_flags:
        return False
    if device.available_features.get(FEATURE_REPROG_CONTROLS_V4) is None:
        return False
    return KEY_FLAG_DIVERTABLE in device.supported_flags


def _undivert_all(
    device_registry: LogiDeviceRegistry,
    topics: Topics,
    manager: LinkManager,
    timeout: float = _UNDIVERT_TIMEOUT,
) -> None:
    targets = []
    for device in device_registry.all_entries():
        if not _needs_undivert(device):
            continue
        link = manager.link_for(device.pid)
        if link is None or not link.has_write_channel:
            log.debug(
                f"Skipping un-divert for wpid=0x{device.wpid:04X}: no usable write channel for pid=0x{device.pid:04X}"
            )
            continue
        targets.append(device)
    if not targets:
        return

    cids = set(HOST_SWITCH_CIDS)
    remaining = len(targets) * len(cids)
    total = remaining
    attempted = threading.Event()
    lock = threading.Lock()

    def on_attempted() -> None:
        nonlocal remaining
        with lock:
            if remaining == 0:
                return
            remaining -= 1
            if remaining == 0:
                attempted.set()

    for device in targets:
        topics.flags.publish(
            SetReportFlagEvent(
                slot=device.slot,
                pid=device.pid,
                wpid=device.wpid,
                cids=cids,
                enable=False,
                on_write_attempted=on_attempted,
            )
        )
    if not attempted.wait(timeout):
        with lock:
            outstanding = remaining
        log.warning(f"Timed out waiting for un-divert writes: {outstanding} of {total} incomplete")
