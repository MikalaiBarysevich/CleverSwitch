import argparse
import logging
import signal
import sys
import threading

from .. import __version__
from ..cache.device_cache import DeviceCache
from ..config import config as cfg_module
from ..config.config import Config
from ..errors.errors import ConfigError
from ..log.log_setup import configure_logging
from ..model.config.logging_config import LoggingConfig
from ..model.context.app_context import AppContext
from ..registry.logi_device_registry import LogiDeviceRegistry
from ..subscriber.analytics_rejection_subscriber import AnalyticsRejectionSubscriber
from ..subscriber.change_host_notification_subscriber import ChangeHostNotificationSubscriber
from ..subscriber.channel_rearm_subscriber import ChannelRearmSubscriber
from ..subscriber.device_connected_subscriber import DeviceConnectionSubscriber
from ..subscriber.device_info_subscriber import DeviceInfoSubscriber
from ..subscriber.direct_device_connection_subscriber import DirectDeviceConnectionSubscriber
from ..subscriber.easy_switch_key_subscriber import EasySwitchKeySubscriber
from ..subscriber.edge_switch_subscriber import EdgeSwitchSubscriber
from ..subscriber.event_hook_subscriber import EventHookSubscriber
from ..subscriber.external_unset_flag_subscriber import ExternalUnsetFlagSubscriber
from ..subscriber.host_change_subscriber import HostChangeSubscriber
from ..subscriber.info_task_orchestrator import InfoTaskOrchestrator
from ..subscriber.receiver_arming_subscriber import ReceiverArmingSubscriber
from ..subscriber.set_report_flag_subscriber import SetReportFlagSubscriber
from ..subscriber.swipe_switch_subscriber import SwipeSwitchSubscriber
from ..subscriber.transport_disconnection_subscriber import TransportDisconnectionSubscriber
from ..subscriber.wireless_status_subscriber import WirelessStatusSubscriber
from ..topic.topic import Topic
from ..topic.topics import Topics
from .platform_setup import check

log = logging.getLogger(__name__)


def setup_context(args: argparse.Namespace) -> AppContext:
    log.info(f"CleverSwitch {__version__} starting")
    check()
    config = _load_config(args)
    shutdown = _setup_shutdown()
    topics = _setup_topics()
    registry = _setup_logi_device_registry()
    cache = _setup_device_cache(config)
    _init_subscribers(topics, registry, config, cache, shutdown)
    return AppContext(registry, topics, config, shutdown)


def _load_config(args: argparse.Namespace) -> Config:
    verbose = bool(args.verbose or args.verbose_extra)
    try:
        config = cfg_module.load(args)
    except ConfigError as e:
        configure_logging(LoggingConfig(), verbose)
        log.error(f"{e}")
        sys.exit(1)
    configure_logging(config.logging, verbose)
    return config


def _setup_shutdown() -> threading.Event:
    # Graceful shutdown on Ctrl-C / SIGTERM, plus SIGHUP/SIGQUIT where the platform provides them
    shutdown = threading.Event()

    # A PyInstaller onefile build gets each signal twice (directly via the process group, and
    # forwarded by the bootloader). Event.set() holds a non-reentrant lock, so a second handler
    # running inside the first one's set() would deadlock the main thread.
    def _on_signal(*_) -> None:
        if not shutdown.is_set():
            shutdown.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, _on_signal)
    return shutdown


def _setup_topics() -> Topics:
    return Topics(
        hid_event=Topic(),
        write=Topic(),
        device_info=Topic(),
        flags=Topic(),
        info_progress=Topic(),
        hotplug=Topic(),
        edge=Topic(),
    )


def _setup_logi_device_registry() -> LogiDeviceRegistry:
    return LogiDeviceRegistry()


def _setup_device_cache(config: Config) -> DeviceCache:
    cache = DeviceCache(config.cache_path)
    cache.load()
    return cache


def _init_subscribers(
    topics: Topics,
    device_registry: LogiDeviceRegistry,
    config: Config,
    cache: DeviceCache,
    shutdown: threading.Event,
) -> None:
    stopping = shutdown.is_set
    DeviceConnectionSubscriber(device_registry, topics, cache)
    DeviceInfoSubscriber(device_registry, topics)
    InfoTaskOrchestrator(device_registry, topics, cache)
    SetReportFlagSubscriber(device_registry, topics, stopping)
    ExternalUnsetFlagSubscriber(device_registry, topics)
    AnalyticsRejectionSubscriber(device_registry, topics, cache)
    HostChangeSubscriber(device_registry, topics, stopping)
    EasySwitchKeySubscriber(device_registry, topics)
    ChangeHostNotificationSubscriber(device_registry, topics)
    WirelessStatusSubscriber(device_registry, topics)
    TransportDisconnectionSubscriber(device_registry, topics)
    ReceiverArmingSubscriber(topics)
    DirectDeviceConnectionSubscriber(topics)
    ChannelRearmSubscriber(device_registry, topics)
    EventHookSubscriber(config.hooks, device_registry, topics, cache, stopping)
    if config.edge_switch.enabled:
        EdgeSwitchSubscriber(config.edge_switch, topics, stopping)
    if config.swipe_switch.enabled:
        SwipeSwitchSubscriber(config.swipe_switch, topics, stopping)
