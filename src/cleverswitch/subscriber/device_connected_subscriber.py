import logging

from ..cache.device_cache import DeviceCache
from ..event.device_connected_event import DeviceConnectedEvent
from ..event.device_info_request_event import DeviceInfoRequestEvent
from ..event.set_report_flag_event import SetReportFlagEvent
from ..hidpp.constants import FEATURE_REPROG_CONTROLS_V4
from ..model.logi_device import ROLE_KEYBOARD, ROLE_MOUSE, LogiDevice
from ..registry.logi_device_registry import LogiDeviceRegistry
from ..subscriber.subscriber import Subscriber
from ..topic.topics import Topics
from .task.constants import Task

log = logging.getLogger(__name__)


class DeviceConnectionSubscriber(Subscriber):
    def __init__(self, device_registry: LogiDeviceRegistry, topics: Topics, cache: DeviceCache) -> None:
        self._device_registry = device_registry
        self._topics = topics
        self._cache = cache
        topics.hid_event.subscribe(self)

    def notify(self, event) -> None:
        if not isinstance(event, DeviceConnectedEvent):
            return

        logi_device = self._device_registry.get_by_wpid(event.wpid)

        if logi_device is not None:
            same_address = (logi_device.slot, logi_device.pid) == (event.slot, event.pid)
            if not event.link_established and not same_address:
                # A delayed disconnect for the address the device just moved away from must not
                # invalidate the connection that now lives at its new slot/pid.
                log.debug(
                    f"Ignoring stale-address disconnect for '{logi_device.display_name}' "
                    f"wpid=0x{event.wpid:04X}: event slot={event.slot} pid=0x{event.pid:04X}, "
                    f"current slot={logi_device.slot} pid=0x{logi_device.pid:04X}"
                )
                return
            if logi_device.connected == event.link_established and same_address:
                return
            if event.link_established:
                self._evict_stale(event.pid, event.slot, event.wpid)
                self._move_to_event_address(logi_device, event)
            self._reconnection(event, logi_device)
            return

        if not event.link_established:
            # First seen offline (no registry entry). Most likely a stale pairing entry from
            # receiver enumeration, including for a cached device whose stored address may be stale.
            log.debug("Received new connection with link_established=False. Stale pair. Skipping")
            return

        cached_device = self._cache.find_by_wpid(event.wpid)
        if cached_device is not None:
            self._evict_stale(event.pid, event.slot, event.wpid)
            # Update the stale cached address before publishing the entry so concurrent readers
            # never observe the cached device at its old address.
            self._move_to_event_address(cached_device, event)
            self._device_registry.register(event.wpid, cached_device)
            self._reconnection(event, cached_device)
        else:
            self._new_connection(event)

    def _move_to_event_address(self, logi_device: LogiDevice, event: DeviceConnectedEvent) -> None:
        if (logi_device.slot, logi_device.pid) == (event.slot, event.pid):
            return
        label = logi_device.display_name
        name = f"'{label}'" if label is not None else f"Device wpid=0x{event.wpid:04X}"
        log.info(
            f"{name} moved from slot={logi_device.slot} pid=0x{logi_device.pid:04X} "
            f"to slot={event.slot} pid=0x{event.pid:04X}"
        )
        logi_device.slot = event.slot
        logi_device.pid = event.pid

    def _reconnection(self, event: DeviceConnectedEvent, logi_device: LogiDevice) -> None:
        label = logi_device.display_name
        name = f"'{label}'" if label is not None else f"Device wpid=0x{event.wpid:04X}"
        connection = "reconnected" if event.link_established else "disconnected"
        message = f"{name} {connection}"

        log.info(message)

        logi_device.connected = event.link_established
        if not event.link_established:
            return

        if FEATURE_REPROG_CONTROLS_V4 in logi_device.available_features:
            self._topics.flags.publish(
                SetReportFlagEvent(
                    slot=event.slot,
                    pid=logi_device.pid,
                    wpid=logi_device.wpid,
                )
            )
        elif logi_device.role == ROLE_KEYBOARD and Task.Feature.Name.CID_REPORTING not in logi_device.pending_steps:
            log.warning(
                f"Not arming Easy-Switch keys on {name}: feature 0x{FEATURE_REPROG_CONTROLS_V4:04X} unknown. "
                f"Run with --clear-cache to rediscover"
            )

        missing = logi_device.pending_steps

        if missing:
            log.debug(f"Device reconnected with incomplete setup (missing={missing}): wpid=0x{event.wpid:04X}")
            self._topics.device_info.publish(
                DeviceInfoRequestEvent(
                    slot=event.slot,
                    pid=event.pid,
                    wpid=event.wpid,
                    type=logi_device.role is None,
                    name=logi_device.name is None,
                )
            )

    def _new_connection(self, event: DeviceConnectedEvent) -> None:
        role = None
        if not event.link_established:
            # First seen but not active device. Most likely stale connection.
            log.debug("Received new connection with link_established=False. Stale pair. Skipping")
            return

        if event.device_type is not None:
            role = ROLE_KEYBOARD if event.device_type == 1 else ROLE_MOUSE

        device = LogiDevice(
            wpid=event.wpid,
            pid=event.pid,
            slot=event.slot,
            role=role,
            available_features={},
            connected=event.link_established,
        )

        self._evict_stale(event.pid, event.slot, event.wpid)
        self._device_registry.register(event.wpid, device)

        self._topics.device_info.publish(
            DeviceInfoRequestEvent(
                slot=event.slot,
                pid=event.pid,
                wpid=event.wpid,
                type=event.device_type is None,
            )
        )

    def _evict_stale(self, pid: int, slot: int, wpid: int) -> None:
        # A (pid, slot) address has exactly one owner. The previous owner may still carry a stale
        # connected=True from the cache or a missed disconnect, so connected state cannot protect it.
        for entry in self._device_registry.all_entries():
            if entry.pid == pid and entry.slot == slot and entry.wpid != wpid:
                log.debug(f"Evicting '{entry.display_name}' wpid=0x{entry.wpid:04X}: replaced in slot={slot}")
                # A displaced owner must not keep the orchestrator retrying its old tasks.
                entry.connected = False
                self._device_registry.unregister(entry.wpid)
