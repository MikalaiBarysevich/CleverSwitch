from __future__ import annotations

from collections.abc import Callable

from ...model.config.modifier import Modifier
from ...swipeswitch.swipe_sink import SwipeSink
from ..edge_detector import EdgeDetector
from ..edge_sink import EdgeSink, Location
from ..geometry import Rect
from ..loop_backend import LoopFactory
from .user32 import (
    MOUSE_MOVE_ABSOLUTE,
    RI_KEY_BREAK,
    RI_KEY_E0,
    RI_KEY_E1,
    WM_INPUT,
    WM_INPUT_DEVICE_CHANGE,
    WM_WTSSESSION_CHANGE,
    RawKeyboard,
    RawMouse,
    User32,
)

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
# VK_CONTROL, VK_SHIFT and VK_MENU already cover the left and right keys.
MODIFIER_KEYS = {
    VK_CONTROL: Modifier.CTRL,
    VK_SHIFT: Modifier.SHIFT,
    VK_MENU: Modifier.ALT,
    VK_LWIN: Modifier.META,
    VK_RWIN: Modifier.META,
}
BUTTON_KEYS = (0x01, 0x02, 0x04, 0x05, 0x06)  # left, right, middle, X1, X2
RAW_MODIFIER_KEYS = {
    VK_LSHIFT: Modifier.SHIFT,
    VK_RSHIFT: Modifier.SHIFT,
    VK_LCONTROL: Modifier.CTRL,
    VK_RCONTROL: Modifier.CTRL,
    VK_LMENU: Modifier.ALT,
    VK_RMENU: Modifier.ALT,
    VK_LWIN: Modifier.META,
    VK_RWIN: Modifier.META,
}
# The five mouse button down flags alternate with their corresponding up flags.
RAW_BUTTON_DOWN = 0x0155
KEYBOARD_OVERRUN_MAKE_CODE = 0xFF


def _sample_state(user32: User32) -> tuple[Modifier, bool]:
    modifiers = Modifier.NONE
    for vk, modifier in MODIFIER_KEYS.items():
        if user32.key_down(vk):
            modifiers |= modifier
    return modifiers, any(user32.key_down(vk) for vk in BUTTON_KEYS)


def _physical_modifier(report: RawKeyboard) -> int:
    vk = report.virtual_key
    if vk in (VK_SHIFT, VK_LSHIFT, VK_RSHIFT) and report.flags & (RI_KEY_E0 | RI_KEY_E1):
        return 0  # Extended Shift reports can be synthetic companions to other keys.
    if vk == VK_SHIFT:
        return {0x2A: VK_LSHIFT, 0x36: VK_RSHIFT}.get(report.make_code, 0)
    if vk == VK_CONTROL:
        return VK_RCONTROL if report.flags & RI_KEY_E0 else VK_LCONTROL
    if vk == VK_MENU:
        return VK_RMENU if report.flags & RI_KEY_E0 else VK_LMENU
    return vk


class _SwipeInput:
    def __init__(self, user32: User32, sink: SwipeSink):
        self._user32 = user32
        self._sink = sink
        self._modifiers: set[tuple[int, int]] = set()
        self._buttons: dict[int, int] = {}
        self.ready = False

    def reconcile(self) -> None:
        # Async state has no device identity and may be ahead of queued WM_INPUT. Only start tracking
        # from a neutral sample with no backlog. Nothing received before this point can arm a swipe.
        if self._user32.raw_input_pending() or not self._user32.input_desktop_active():
            return
        modifiers, buttons_held = _sample_state(self._user32)
        ready = (
            not modifiers
            and not buttons_held
            and self._user32.input_desktop_active()
            and not self._user32.raw_input_pending()
        )
        self.ready = ready
        if not ready:
            self._modifiers.clear()
            self._buttons.clear()
        self._sink.on_snapshot(modifiers, buttons_held, ready=ready)

    def on_input(self) -> None:
        try:
            report = self._user32.read_raw_input()
        except OSError:
            self.invalidate()
            return
        if not self.ready:
            return
        if isinstance(report, RawKeyboard):
            self._on_keyboard(report)
        elif isinstance(report, RawMouse):
            self._on_mouse(report)

    def on_device_change(self) -> None:
        device = self._user32.removed_device()
        if device is None or not self.ready:
            return
        self._modifiers = {key for key in self._modifiers if key[0] != device}
        self._buttons.pop(device, None)
        # Reset displacement and require a fresh chord if other devices still hold modifiers.
        self._sink.on_snapshot(self._held_modifiers(), bool(self._buttons), ready=True)

    def _on_keyboard(self, report: RawKeyboard) -> None:
        if report.make_code == KEYBOARD_OVERRUN_MAKE_CODE:
            self.invalidate()
            return
        vk = _physical_modifier(report)
        if not report.device or vk not in RAW_MODIFIER_KEYS:
            return
        key = (report.device, vk)
        if report.flags & RI_KEY_BREAK:
            if key not in self._modifiers:
                return
            self._modifiers.remove(key)
        else:
            if key in self._modifiers:  # Autorepeat.
                return
            self._modifiers.add(key)
        self._update_state()

    def _on_mouse(self, report: RawMouse) -> None:
        pressed = report.button_flags & RAW_BUTTON_DOWN
        released = (report.button_flags >> 1) & RAW_BUTTON_DOWN
        if pressed or released:
            if pressed:
                self._buttons[report.device] = self._buttons.get(report.device, 0) | pressed
                self._update_state()
            if released:
                held = self._buttons.get(report.device, 0) & ~released
                if held:
                    self._buttons[report.device] = held
                else:
                    self._buttons.pop(report.device, None)
                self._update_state()
            return  # Button-transition reports contribute no motion.

        # A null hDevice (e.g. precision touchpad input) cannot identify an independent pointer.
        if report.device and not report.flags & MOUSE_MOVE_ABSOLUTE and (report.dx or report.dy):
            self._sink.on_motion(report.device, report.dx, report.dy)

    def _held_modifiers(self) -> Modifier:
        modifiers = Modifier.NONE
        for _, vk in self._modifiers:
            modifiers |= RAW_MODIFIER_KEYS[vk]
        return modifiers

    def _update_state(self) -> None:
        self._sink.on_state(self._held_modifiers(), bool(self._buttons))

    def invalidate(self) -> None:
        # Lost breaks across a desktop/session transition cannot be reconstructed: forget every held
        # control and wait for reconcile() to verify a neutral, active desktop before arming again.
        self._modifiers.clear()
        self._buttons.clear()
        self.ready = False
        self._sink.on_snapshot(Modifier.NONE, False, ready=False)


class RawInputLoop:
    """Share a Raw Input window: swipe reads ordered reports, while edge samples once per burst."""

    def __init__(self, user32: User32, edge_sink: EdgeSink | None, swipe_sink: SwipeSink | None = None):
        self._user32 = user32
        self._sink = edge_sink
        self._swipe = _SwipeInput(user32, swipe_sink) if swipe_sink is not None else None
        user32.use_per_monitor_dpi()
        self._thread_id = user32.current_thread_id()
        self._edge_pending = False
        if self._swipe is None:
            user32.open_sink_window()
        else:
            user32.open_sink_window(device_notifications=True, transition_handler=self._on_transition)

    @classmethod
    def factory(cls, user32_factory: Callable[[], User32], detector_factory: Callable[[], EdgeDetector]) -> LoopFactory:
        def build(publish, stopping) -> RawInputLoop:
            return cls(user32_factory(), EdgeSink(detector_factory(), publish, stopping))

        return build

    def run(self) -> None:
        edge_sink = self._sink
        swipe = self._swipe
        if swipe is not None:
            swipe.reconcile()
        while True:
            result, message = self._user32.next_message()
            if result == 0:
                return
            if result == -1:
                raise OSError("GetMessageW failed")
            try:
                if message == WM_WTSSESSION_CHANGE:
                    self._on_transition()
                elif message == WM_INPUT:
                    self._edge_pending = True
                    if swipe is not None:
                        swipe.on_input()
                elif message == WM_INPUT_DEVICE_CHANGE and swipe is not None:
                    swipe.on_device_change()
            finally:
                self._user32.dispatch()
            if swipe is not None and not swipe.ready and message in (WM_INPUT, WM_INPUT_DEVICE_CHANGE):
                swipe.reconcile()
            if edge_sink is not None and self._edge_pending and not self._user32.raw_input_pending():
                self._edge_pending = False
                self._evaluate(edge_sink)

    def _on_transition(self) -> None:
        # A secure desktop or session change can lose key/button breaks. Edge only samples live state per
        # burst, so drop a stale pending burst without resetting its detector; swipe forgets held controls
        # and must reconcile a neutral, active desktop with no queued reports before another press can arm.
        self._edge_pending = False
        if self._swipe is not None:
            self._swipe.invalidate()
            self._swipe.reconcile()

    def interrupt(self) -> None:
        self._user32.post_quit(self._thread_id)

    def close(self) -> None:
        self._user32.close_sink_window()

    def _evaluate(self, sink: EdgeSink) -> None:
        modifiers, buttons_held = _sample_state(self._user32)
        sink.on_state(modifiers, buttons_held)
        sink.on_motion(self._locate)

    def _locate(self) -> Location | None:
        pos = self._user32.cursor_pos()
        if pos is None:
            return None
        x, y, width, height = self._user32.virtual_screen()
        bounds = Rect(x, y, x + width, y + height) if width > 0 and height > 0 else None
        return pos[0], pos[1], bounds
