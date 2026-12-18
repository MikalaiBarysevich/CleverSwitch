from __future__ import annotations

import errno
import glob
import heapq
import itertools
import logging
import os
import select
import stat
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Protocol

from ...edgeswitch.linux.seat_state import BUTTONS, MODIFIER_KEYS
from ...model.config.modifier import Modifier
from .input_changes import INPUT_DIR, Change, InputChanges
from .libevdev import EV_KEY, EV_REL, EV_SYN, REL_X, REL_Y, SYN_DROPPED, SYN_REPORT, Evdev, Libevdev

log = logging.getLogger(__name__)

_OPEN_FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
_EVENT_LIMIT = 128
_BUTTON_CODES = BUTTONS | {0x117}  # BTN_TASK
_KEY_CODES = MODIFIER_KEYS.keys() | _BUTTON_CODES

_Identity = tuple[int, int, int]  # filesystem device, inode, character device


class _Sink(Protocol):
    def on_snapshot(self, modifiers: Modifier, buttons_held: bool, *, ready: bool) -> None: ...

    def on_state(self, modifiers: Modifier, buttons_held: bool) -> None: ...

    def on_motion(self, device: int, dx: int, dy: int) -> None: ...


@dataclass
class _Node:
    fd: int
    reader: Evdev
    generation: int
    path: str
    keys: set[int]
    relative: bool
    held: set[int] = field(default_factory=set)
    controls: list[tuple[int, bool]] = field(default_factory=list)
    dx: int = 0
    dy: int = 0

    def clear_frame(self) -> None:
        self.controls = []
        self.dx = self.dy = 0

    def close(self) -> None:
        try:
            self.reader.close()
        finally:
            os.close(self.fd)


@dataclass
class _Frame:
    node: _Node
    timestamp: int
    controls: list[tuple[int, bool]]
    dx: int
    dy: int

    @property
    def order(self) -> tuple[int, bool, int]:
        return self.timestamp, not self.controls, self.node.generation


class _SyncLost(Exception):
    pass


class EvdevLoop:
    """Follow readable input nodes and deliver complete, unaccelerated relative reports."""

    def __init__(self, sink: _Sink, modifiers: Modifier) -> None:
        self._sink = sink
        self._required = modifiers
        self._libevdev = Libevdev()
        self._nodes: dict[_Identity, _Node] = {}
        self._ignored: set[_Identity] = set()
        self._retry_used: set[_Identity] = set()
        self._generations = itertools.count()
        self._poller = select.poll()
        self._pending: set[int] = set()
        self._reconciling = False
        self._ready = False
        self._last_frame = self._motion_after = 0
        self._pointer_frames: dict[int, int] = {}
        self._warning: str | None = None
        self._stop_lock = threading.Lock()
        self._interrupted = False
        self._changes: InputChanges | None = None
        self._wake_read, self._wake_write = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            self._changes = InputChanges()
            for fd in (self._wake_read, *self._changes.filenos()):
                self._poller.register(fd, select.POLLIN)
            self._rescan(force=True)
        except BaseException:
            self.close()
            raise

    def run(self) -> None:
        while not self._interrupted:
            readable = {fd for fd, _ in self._poller.poll(0 if self._pending or self._reconciling else None)}
            if self._interrupted:
                return
            changes = self._changes.read(readable)
            if changes and self._rescan(force=bool(changes & Change.LOST)):
                # The poll result predates the new device generations. Reconciliation reads every current node.
                readable = set()
            self._dispatch(readable)

    def interrupt(self) -> None:
        with self._stop_lock:
            if self._interrupted:
                return
            self._interrupted = True
            os.write(self._wake_write, b"x")

    def close(self) -> None:
        with self._stop_lock:
            if self._wake_write is None:
                return
            self._interrupted = True
            os.close(self._wake_write)
            os.close(self._wake_read)
            self._wake_read = self._wake_write = None
        for identity in tuple(self._nodes):
            self._remove(identity)
        if self._changes is not None:
            self._changes.close()
            self._changes = None

    def _rescan(self, *, force: bool, failed: _Identity | None = None) -> bool:
        failed_set = None if failed is None else {failed}
        changed = self._update_candidates(self._scan_candidates(), force=force, failed=failed_set)
        if changed:
            self._begin_reconciliation()
        return changed

    def _scan_candidates(self) -> dict[_Identity, str]:
        self._changes.refresh()
        candidates: dict[_Identity, str] = {}
        for path in sorted(glob.glob(f"{INPUT_DIR}/event[0-9]*")):
            try:
                info = os.stat(path)
            except OSError:
                continue
            if stat.S_ISCHR(info.st_mode) and os.access(path, os.R_OK, effective_ids=True):
                candidates.setdefault(_identity(info), path)
        return candidates

    def _update_candidates(
        self, candidates: dict[_Identity, str], *, force: bool, failed: set[_Identity] | None
    ) -> bool:
        self._ignored.intersection_update(candidates)
        if failed is None:
            self._retry_used.clear()
        else:
            self._retry_used.intersection_update(candidates)

        changed = force
        for identity in self._nodes.keys() - candidates:
            self._remove(identity)
            changed = True
        for identity, path in candidates.items():
            if identity in self._nodes or identity in self._ignored or identity in self._retry_used:
                continue
            if failed is not None and identity in failed:
                self._retry_used.add(identity)
            changed |= self._open(path, identity)
        return changed

    def _open(self, path: str, identity: _Identity) -> bool:
        fd = None
        reader = None
        try:
            fd = os.open(path, _OPEN_FLAGS)
            if _identity(os.fstat(fd)) != identity:
                return False
            reader = self._libevdev.open(fd)
            keys = {code for code in _KEY_CODES if reader.supports(EV_KEY, code)}
            relative = reader.supports(EV_REL, REL_X) or reader.supports(EV_REL, REL_Y)
            if not (keys or relative):
                self._ignored.add(identity)
                return False
            self._poller.register(fd, select.POLLIN)
            self._nodes[identity] = _Node(fd, reader, next(self._generations), path, keys, relative)
            fd = reader = None
            return True
        except OSError as e:
            log.debug(f"Swipe switch cannot open {path}: {e}")
            return False
        finally:
            if reader is not None:
                reader.close()
            if fd is not None:
                os.close(fd)

    def _remove(self, identity: _Identity) -> None:
        node = self._nodes.pop(identity)
        self._pointer_frames.pop(node.generation, None)
        self._pending.discard(node.fd)
        self._poller.unregister(node.fd)
        node.close()

    def _begin_reconciliation(self) -> None:
        if not self._reconciling:
            self._sink.on_snapshot(Modifier.NONE, False, ready=False)
        self._reconciling = True
        self._ready = False
        self._pending.clear()
        to_sync = list(self._nodes)
        while to_sync:
            failed: set[_Identity] = set()
            for identity in to_sync:
                node = self._nodes.get(identity)
                if node is None:
                    continue
                node.clear_frame()
                try:
                    node.reader.sync()
                except OSError as e:
                    log.debug(f"Swipe switch lost {node.path} during state sync: {e}")
                    self._remove(identity)
                    if e.errno == errno.ENODEV:
                        self._retry_used.add(identity)
                    failed.add(identity)
                else:
                    self._pending.add(node.fd)
            if not failed:
                break
            before = set(self._nodes)
            self._update_candidates(self._scan_candidates(), force=False, failed=failed)
            to_sync = [identity for identity in self._nodes if identity not in before]

    def _dispatch(self, readable: set[int]) -> None:
        pending = self._pending | readable
        self._pending.clear()
        collected: dict[_Identity, deque[_Frame]] = {}
        for identity, node in self._nodes.items():
            if self._interrupted:
                return
            if node.fd not in pending:
                continue
            frames = self._collect_node(identity, node)
            if frames is None:
                return
            if frames:
                collected[identity] = frames

        if self._reconciling:
            if not self._pending:
                self._finish_reconciliation()
            return

        if collected and not self._interrupted:
            if not self._refresh_control_sources(collected):
                return

        queues = [(frames[0].order, frames) for frames in collected.values() if frames]
        # Merge only available frame heads so reports from each device retain their original order.
        heapq.heapify(queues)
        while queues and not self._interrupted:
            _, frames = heapq.heappop(queues)
            frame = frames.popleft()
            if frame.controls and frame.timestamp < self._last_frame:
                self._begin_reconciliation()
                return
            if frame.timestamp >= self._pointer_frames.get(frame.node.generation, 0):
                self._pointer_frames[frame.node.generation] = frame.timestamp
                self._last_frame = max(self._last_frame, frame.timestamp)
                self._deliver(frame)
            if frames:
                heapq.heappush(queues, (frames[0].order, frames))

    def _refresh_control_sources(self, collected: dict[_Identity, deque[_Frame]]) -> bool:
        # One nonblocking refresh so a control transition that arrived while a pointer was drained
        # is ordered before later collected motion. Nodes already pending a continuation keep their turn.
        ready = {fd for fd, _ in self._poller.poll(0)}
        if self._interrupted:
            return False
        for identity, node in self._nodes.items():
            if self._interrupted:
                return False
            if node.fd in self._pending or node.fd not in ready or not node.keys:
                continue
            frames = self._collect_node(identity, node)
            if frames is None:
                return False
            if frames:
                collected.setdefault(identity, deque()).extend(frames)
        return True

    def _collect_node(self, identity: _Identity, node: _Node) -> deque[_Frame] | None:
        try:
            return self._collect(identity, node)
        except _SyncLost:
            self._begin_reconciliation()
            return None
        except OSError as e:
            log.debug(f"Swipe switch lost {node.path}: {e}")
            self._remove(identity)
            if e.errno == errno.ENODEV:
                self._retry_used.add(identity)
            self._rescan(force=True, failed=identity)
            return None

    def _collect(self, identity: _Identity, node: _Node) -> deque[_Frame]:
        frames = deque()
        for _ in range(_EVENT_LIMIT):
            event = node.reader.read()
            if event is None:
                break
            if event.type == EV_SYN and event.code == SYN_DROPPED:
                raise _SyncLost
            if self._reconciling:
                continue
            if event.type == EV_SYN and event.code == SYN_REPORT:
                self._retry_used.discard(identity)
                if node.controls or node.dx or node.dy:
                    frames.append(_Frame(node, event.timestamp, node.controls, node.dx, node.dy))
                node.clear_frame()
            elif event.type == EV_KEY and event.code in node.keys and event.value in (0, 1):
                node.controls.append((event.code, bool(event.value)))
            elif event.type == EV_REL and node.relative:
                if event.code == REL_X:
                    node.dx += event.value
                elif event.code == REL_Y:
                    node.dy += event.value
        else:
            # libevdev can still have buffered events even if the kernel fd no longer polls readable.
            self._pending.add(node.fd)
        return frames

    def _deliver(self, frame: _Frame) -> None:
        if frame.controls:
            held = frame.node.held
            state = self._state()
            for code, down in frame.controls:
                if down:
                    held.add(code)
                else:
                    held.discard(code)
                new_state = self._state()
                if state != new_state:
                    self._motion_after = frame.timestamp
                    if self._ready:
                        self._sink.on_state(*new_state)
                    state = new_state
        elif self._ready and frame.timestamp > self._motion_after:
            self._sink.on_motion(frame.node.generation, frame.dx, frame.dy)

    def _state(self) -> tuple[Modifier, bool]:
        modifiers = Modifier.NONE
        buttons_held = False
        for node in self._nodes.values():
            buttons_held |= not _BUTTON_CODES.isdisjoint(node.held)
            for code in node.held:
                modifiers |= MODIFIER_KEYS.get(code, Modifier.NONE)
        return modifiers, buttons_held

    def _finish_reconciliation(self) -> None:
        self._reconciling = False
        supplied = Modifier.NONE
        relative = False
        for node in self._nodes.values():
            node.held = {code for code in node.keys if node.reader.held(code)}
            relative |= node.relative
            for code in node.keys:
                supplied |= MODIFIER_KEYS.get(code, Modifier.NONE)
        # A report queued while taking the snapshot must not count as fresh motion.
        timestamp = time.monotonic_ns() // 1000
        self._last_frame = self._motion_after = timestamp
        self._pointer_frames = {node.generation: timestamp for node in self._nodes.values()}
        missing = []
        if missing_modifiers := self._required & ~supplied:
            missing.append(f"missing readable modifier keys: {missing_modifiers.name.lower()}")
        if not relative:
            missing.append("no readable relative pointer")
        self._ready = not missing
        warning = "; ".join(missing) or None
        if warning and warning != self._warning:
            log.warning(f"Swipe switch waiting for input: {warning}; check readable evdev nodes under {INPUT_DIR}")
        self._warning = warning
        self._sink.on_snapshot(*self._state(), ready=self._ready)


def _identity(info: os.stat_result) -> _Identity:
    return info.st_dev, info.st_ino, info.st_rdev
