import logging
import threading
from collections.abc import Callable

from ..cache.device_cache import DeviceCache
from ..event.device_connected_event import DeviceConnectedEvent
from ..event.host_change_event import HostChangeEvent, SwitchSource
from ..event.info_task_progress_event import InfoTaskProgressEvent
from ..hidpp.constants import FEATURE_CHANGE_HOST
from ..hook import hooks
from ..model.config.hooks_config import HooksConfig
from ..model.logi_device import ROLE_KEYBOARD, LogiDevice
from ..registry.logi_device_registry import LogiDeviceRegistry
from ..subscriber.subscriber import Subscriber
from ..topic.topics import Topics

log = logging.getLogger(__name__)


class EventHookSubscriber(Subscriber):
    def __init__(
        self,
        hooks_config: HooksConfig,
        device_registry: LogiDeviceRegistry,
        topics: Topics,
        cache: DeviceCache,
        stopping: Callable[[], bool] = lambda: False,
    ):
        self._hooks_config = hooks_config
        self._device_registry = device_registry
        self._cache = cache
        self._stopping = stopping
        self._last_state: dict[int, bool] = {}
        self._last_address: dict[int, tuple[int, int]] = {}
        self._lock = threading.Lock()
        topics.hid_event.subscribe(self)
        topics.info_progress.subscribe(self)

    def notify(self, event) -> None:
        if isinstance(event, HostChangeEvent):
            self._on_host_change(event)
        elif isinstance(event, DeviceConnectedEvent):
            self._on_device_connected(event)
        elif isinstance(event, InfoTaskProgressEvent):
            self._on_info_progress(event)

    def _on_device_connected(self, event: DeviceConnectedEvent) -> None:
        # wpid uniquely identifies a device across receivers; the address disambiguates a move.
        device = self._device_registry.get_by_wpid(event.wpid) or self._cache.find_by_wpid(event.wpid)
        if device is None:
            return
        if event.link_established:
            with self._lock:
                self._last_address[event.wpid] = (event.slot, event.pid)
        elif not self._is_current_address(event, device):
            label = device.display_name or f"wpid=0x{event.wpid:04X}"
            log.debug(
                f"Ignoring stale-address disconnect hook for '{label}': event slot={event.slot} pid=0x{event.pid:04X}"
            )
            return
        self._fire_on_change(device, event.link_established)

    def _is_current_address(self, event: DeviceConnectedEvent, device: LogiDevice) -> bool:
        with self._lock:
            known = self._last_address.get(event.wpid)
        if known is not None:
            return known == (event.slot, event.pid)
        return (device.slot, device.pid) == (event.slot, event.pid)

    # A device first seen without a name or role gets them during discovery, after its connect event.
    def _on_info_progress(self, event: InfoTaskProgressEvent) -> None:
        if event.success and event.device.connected:
            self._fire_on_change(event.device, True)

    def _fire_on_change(self, device: LogiDevice, connected: bool) -> None:
        if device.name is None or device.role is None:
            return
        with self._lock:
            if connected and device.wpid not in self._last_address:
                self._last_address[device.wpid] = (device.slot, device.pid)
            if self._last_state.get(device.wpid, False) == connected:
                return
            self._last_state[device.wpid] = connected
        if connected:
            hooks.fire_connect(self._hooks_config, device.display_name, device.role)
        else:
            hooks.fire_disconnect(self._hooks_config, device.display_name, device.role)

    def _on_host_change(self, event: HostChangeEvent) -> None:
        if self._stopping():
            return
        pointer_switch = event.source in (SwitchSource.EDGE, SwitchSource.SWIPE)
        if pointer_switch:
            if not self._has_change_host_device():
                # Nothing was sent, so reporting a switch would only mislead a hook.
                log.debug("No device supports CHANGE_HOST; SWITCH hooks are skipped")
                return
            device = self._representative_device()
        else:
            device = next(
                (d for d in self._device_registry.all_entries() if d.pid == event.pid and d.slot == event.slot),
                None,
            )
        if device is None or device.name is None or device.role is None:
            if pointer_switch:
                log.debug(f"No named device to report the {event.source} switch; SWITCH hooks are skipped")
            return
        hooks.fire_switch(
            self._hooks_config, device.display_name, device.role, event.target_host, source=event.source.value
        )

    def _has_change_host_device(self) -> bool:
        return any(FEATURE_CHANGE_HOST in d.available_features for d in self._device_registry.all_entries())

    # A pointer switch has no originating device. Keyboards come first, connected before disconnected, because
    # hooks only fire for keyboards by default: picking a connected mouse over a disconnected keyboard would
    # silently drop the SWITCH hook.
    def _representative_device(self) -> LogiDevice | None:
        named = [d for d in self._device_registry.all_entries() if d.name is not None and d.role is not None]
        ranked = sorted(named, key=lambda d: (d.role != ROLE_KEYBOARD, not d.connected))
        return next(iter(ranked), None)
