import logging
from collections.abc import Callable

from ..edgeswitch.backend import InputSwitchBackend
from ..edgeswitch.backend_factory import create_edge_detector
from ..edgeswitch.edge_sink import EdgeSink
from ..edgeswitch.loop_backend import InputLoop, LoopBackend
from ..errors.errors import InputSwitchError
from ..event.edge_touched_event import EdgeTouchedEvent
from ..event.swipe_event import SwipeEvent
from ..model.config.edge_switch_config import EdgeSwitchConfig
from ..model.config.swipe_direction import SwipeDirection
from ..model.config.swipe_switch_config import SwipeSwitchConfig
from ..topic.topics import Topics
from ..util.util import SYSTEM_LINUX, SYSTEM_MACOS, SYSTEM_WINDOWS, get_system
from .swipe_detector import SwipeDetector
from .swipe_sink import SwipeSink

log = logging.getLogger(__name__)


def start_swipe_switch(
    config: SwipeSwitchConfig, topics: Topics, *, shared_edge: EdgeSwitchConfig | None = None
) -> InputSwitchBackend | None:
    if not config.enabled:
        return None
    system = get_system()
    names = {SYSTEM_LINUX: "linux", SYSTEM_WINDOWS: "windows", SYSTEM_MACOS: "macos"}
    if system not in names:
        log.warning(f"Swipe switch is not supported on {system} yet")
        return None

    def build(publish: Callable[[SwipeDirection], None], stopping: Callable[[], bool]) -> InputLoop:
        sink = SwipeSink(SwipeDetector(config), publish, stopping)
        if system == SYSTEM_WINDOWS:
            from ..edgeswitch.windows.raw_input_loop import RawInputLoop
            from ..edgeswitch.windows.user32 import User32

            edge = None
            if shared_edge is not None:
                edge = EdgeSink(
                    create_edge_detector(shared_edge),
                    lambda direction: topics.edge.publish(EdgeTouchedEvent(slot=0, pid=0, edge=direction)),
                    stopping,
                )
            return RawInputLoop(User32(), edge, sink)
        if system == SYSTEM_MACOS:
            from .macos.hid_loop import HidLoop
            from .macos.iohid import IOHID

            return HidLoop(IOHID(), sink)
        from .linux.evdev_loop import EvdevLoop

        return EvdevLoop(sink, config.modifiers)

    label = "Edge and swipe switches" if shared_edge else "Swipe switch"
    backend = LoopBackend(
        f"swipe-{names[system]}",
        build,
        lambda direction: topics.swipe.publish(SwipeEvent(slot=0, pid=0, direction=direction)),
        label=label,
        watching="Watching screen edges and relative mouse motion" if shared_edge else "Watching relative mouse motion",
    )
    try:
        backend.start()
    except InputSwitchError as e:
        log.warning(f"{label} unavailable: {e}; retrying when a device connects")
    except Exception as e:
        log.warning(f"{label} disabled after an unexpected error: {e!r}")
        backend.stop()
        return None
    return backend
