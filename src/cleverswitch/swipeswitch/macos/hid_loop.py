import heapq
from collections import deque
from collections.abc import Iterable, Iterator
from itertools import groupby
from typing import NamedTuple

from ...model.config.modifier import Modifier
from ..swipe_sink import SwipeSink
from .iohid import BUTTON, DESKTOP, IOHID, KEYBOARD, MODIFIER_USAGES, Value, X, Y

_MODIFIERS = (Modifier.CTRL, Modifier.SHIFT, Modifier.ALT, Modifier.META) * 2


class _Report(NamedTuple):
    device: int
    timestamp: int
    controls: tuple[tuple[bool, int, bool], ...]  # (is_button, usage, down)
    dx: int
    dy: int


class HidLoop:
    """Merge complete reports across IOHID sources without reordering any device's queue."""

    def __init__(self, source: IOHID, sink: SwipeSink):
        self._source = source
        self._sink = sink
        self._keys: set[tuple[int, int]] = set()
        self._buttons: set[tuple[int, int]] = set()
        self._ready = False
        self._last_control = 0
        self._last_report = 0
        self._last_reports: dict[int, int] = {}
        self._since = 0
        self._interrupted = False

    def run(self) -> None:
        while not self._interrupted:
            values = self._source.read()
            if self._interrupted:
                return
            if values is None or not self._ready:
                self._snapshot()
                continue
            self._deliver(self._reports(values))

    def _snapshot(self) -> None:
        # Quartz's physical snapshot has no device identities. After startup, hotplug or a stale
        # control transition, discard queued input and wait for neutral controls before tracking.
        self._keys.clear()
        self._buttons.clear()
        self._last_reports.clear()
        self._last_control = 0
        held, buttons = self._source.snapshot()
        ready = not held and not buttons
        if ready:
            # Capture the cutoff after the neutral sample using the same OS AbsoluteTime clock as
            # IOHIDValueGetTimeStamp, so historical queued input cannot arm a fresh gesture.
            self._since = self._source.now()
            self._last_report = self._since
        self._ready = ready
        self._sink.on_snapshot(held, buttons, ready=ready)

    def _reports(self, values: Iterable[Value]) -> Iterator[_Report]:
        by_device: dict[int, list[Value]] = {}
        for value in values:
            by_device.setdefault(value.device, []).append(value)

        queues: dict[int, deque[_Report]] = {}
        for device, device_values in by_device.items():
            reports: deque[_Report] = deque()
            for (timestamp, _), report_values in groupby(
                device_values, key=lambda value: (value.timestamp, value.report)
            ):
                controls = []
                dx = dy = 0
                for value in report_values:
                    if value.page == DESKTOP and value.relative:
                        if value.usage == X:
                            dx += value.amount
                        elif value.usage == Y:
                            dy += value.amount
                    elif value.page == KEYBOARD and value.usage in MODIFIER_USAGES:
                        controls.append((False, value.usage, bool(value.amount)))
                    elif value.page == BUTTON:
                        controls.append((True, value.usage, bool(value.amount)))
                if controls or dx or dy:
                    reports.append(_Report(device, timestamp, tuple(controls), dx, dy))
            if reports:
                queues[device] = reports

        heap: list[tuple[int, bool, int, deque[_Report]]] = []
        for order, reports in enumerate(queues.values()):
            head = reports[0]
            heapq.heappush(heap, (head.timestamp, not bool(head.controls), order, reports))
        while heap:
            _, _, order, reports = heapq.heappop(heap)
            report = reports.popleft()
            yield report
            if reports:
                head = reports[0]
                heapq.heappush(heap, (head.timestamp, not bool(head.controls), order, reports))

    def _deliver(self, reports: Iterable[_Report]) -> None:
        for report in reports:
            if report.timestamp <= self._since:
                continue
            if report.controls:
                if report.timestamp < self._last_report:
                    self._snapshot()
                    return
            elif report.timestamp < self._last_reports.get(report.device, self._since):
                continue
            self._last_reports[report.device] = report.timestamp
            if report.timestamp > self._last_report:
                self._last_report = report.timestamp
            if report.controls:
                self._apply_controls(report)
            # A separate pointer queue can still contain motion from before the arming press.
            elif (report.dx or report.dy) and report.timestamp > self._last_control:
                self._sink.on_motion(report.device, report.dx, report.dy)

    def _apply_controls(self, report: _Report) -> None:
        changed = False
        for is_button, usage, down in report.controls:
            controls = self._buttons if is_button else self._keys
            control = report.device, usage
            if down != (control in controls):
                changed = True
                if down:
                    controls.add(control)
                else:
                    controls.discard(control)
        if not changed:
            return
        self._last_control = max(self._last_control, report.timestamp)
        held = Modifier.NONE
        for _, usage in self._keys:
            held |= _MODIFIERS[usage - MODIFIER_USAGES.start]
        self._sink.on_state(held, bool(self._buttons))

    def interrupt(self) -> None:
        self._interrupted = True
        self._source.interrupt()

    def close(self) -> None:
        self._source.close()
