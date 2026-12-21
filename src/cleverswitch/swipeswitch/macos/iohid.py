"""Passive IOHID value delivery on the swipe thread's Core Foundation run loop."""

import ctypes
import plistlib
from typing import NamedTuple

from ...edgeswitch.macos.event_tap_loop import MODIFIER_FLAGS, MOUSE_BUTTONS, PERMISSION_HINT
from ...edgeswitch.macos.quartz import Quartz
from ...model.config.modifier import Modifier

_P = ctypes.c_void_p
_Callback = ctypes.CFUNCTYPE(None, _P, ctypes.c_int32, _P, _P)
_DISPATCH_LIMIT = 32
_RUN_HANDLED_SOURCE = 4  # kCFRunLoopRunHandledSource
DESKTOP, KEYBOARD, BUTTON = 1, 7, 9
X, Y = 0x30, 0x31
MODIFIER_USAGES = range(0xE0, 0xE8)


class Value(NamedTuple):
    device: int
    timestamp: int
    report: int
    page: int
    usage: int
    relative: bool
    amount: int


class IOHID:
    def __init__(self):
        self._quartz = Quartz()
        if not self._quartz.listen_access_granted():
            raise PermissionError(PERMISSION_HINT)
        cf = self._cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        io = self._io = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        mach = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        mach.mach_absolute_time.argtypes = []
        mach.mach_absolute_time.restype = ctypes.c_uint64
        self._mach_absolute_time = mach.mach_absolute_time
        u32 = ctypes.c_uint32
        cf.CFDataCreate.argtypes = [_P, ctypes.c_char_p, ctypes.c_long]
        cf.CFDataCreate.restype = _P
        cf.CFPropertyListCreateWithData.argtypes = [_P, _P, ctypes.c_ulong, _P, _P]
        cf.CFPropertyListCreateWithData.restype = _P
        cf.CFRelease.argtypes = [_P]
        cf.CFRelease.restype = None
        cf.CFRunLoopRunInMode.argtypes = [_P, ctypes.c_double, ctypes.c_bool]
        cf.CFRunLoopRunInMode.restype = ctypes.c_int32
        io.IOHIDManagerCreate.argtypes = [_P, u32]
        io.IOHIDManagerCreate.restype = _P
        for fn in (io.IOHIDManagerOpen, io.IOHIDManagerClose):
            fn.argtypes = [_P, u32]
            fn.restype = ctypes.c_int32
        for fn in (io.IOHIDManagerScheduleWithRunLoop, io.IOHIDManagerUnscheduleFromRunLoop):
            fn.argtypes = [_P, _P, _P]
            fn.restype = None
        for fn in (io.IOHIDManagerSetDeviceMatchingMultiple, io.IOHIDManagerSetInputValueMatchingMultiple):
            fn.argtypes = [_P, _P]
            fn.restype = None
        for fn in (
            io.IOHIDManagerRegisterInputValueCallback,
            io.IOHIDManagerRegisterDeviceMatchingCallback,
            io.IOHIDManagerRegisterDeviceRemovalCallback,
        ):
            fn.argtypes = [_P, _Callback, _P]
            fn.restype = None
        for fn, result in (
            (io.IOHIDValueGetElement, _P),
            (io.IOHIDValueGetTimeStamp, ctypes.c_uint64),
            (io.IOHIDValueGetIntegerValue, ctypes.c_long),
            (io.IOHIDElementGetDevice, _P),
            (io.IOHIDElementGetReportID, u32),
            (io.IOHIDElementGetUsagePage, u32),
            (io.IOHIDElementGetUsage, u32),
            (io.IOHIDElementIsRelative, ctypes.c_bool),
        ):
            fn.argtypes = [_P]
            fn.restype = result

        self._values: list[Value] = []
        self._error: Exception | None = None
        self._changed = True
        self._input = _Callback(self._on_value)
        self._devices = _Callback(self._on_change)
        self._manager = io.IOHIDManagerCreate(None, 0)
        if not self._manager:
            raise OSError("IOHIDManagerCreate failed")
        self._loop = None
        try:
            # One matching dictionary per manager: separate rules can deliver a composite
            # device once for each matching usage, with a separate input queue for each.
            pairs = [{"DeviceUsagePage": DESKTOP, "DeviceUsage": usage} for usage in (1, 2, 6, 7)]
            self._match(
                io.IOHIDManagerSetDeviceMatchingMultiple,
                [{"DeviceUsagePairs": pairs}],
            )
            self._match(
                io.IOHIDManagerSetInputValueMatchingMultiple,
                [{"UsagePage": KEYBOARD, "Usage": key} for key in MODIFIER_USAGES]
                + [{"UsagePage": BUTTON}, {"UsagePage": DESKTOP, "Usage": X}, {"UsagePage": DESKTOP, "Usage": Y}],
            )
            io.IOHIDManagerRegisterInputValueCallback(self._manager, self._input, None)
            io.IOHIDManagerRegisterDeviceMatchingCallback(self._manager, self._devices, None)
            io.IOHIDManagerRegisterDeviceRemovalCallback(self._manager, self._devices, None)
            self._loop = self._quartz.open_run_loop()
            io.IOHIDManagerScheduleWithRunLoop(self._manager, *self._loop)
            status = io.IOHIDManagerOpen(self._manager, 0)  # No seize option.
            if status:
                raise OSError(f"IOHIDManagerOpen failed ({status}); {PERMISSION_HINT}")
        except Exception:
            self.close()
            raise

    def _match(self, setter, rules: list[dict]) -> None:
        # A property list gives Core Foundation an array of retained CFDictionary/CFNumber pairs.
        raw = plistlib.dumps(rules, fmt=plistlib.FMT_BINARY)
        data = self._cf.CFDataCreate(None, raw, len(raw))
        if not data:
            raise MemoryError
        try:
            array = self._cf.CFPropertyListCreateWithData(None, data, 0, None, None)
            if not array:
                raise OSError("cannot create IOHID matching rules")
            try:
                setter(self._manager, array)
            finally:
                self._cf.CFRelease(array)
        finally:
            self._cf.CFRelease(data)

    def _on_change(self, _context, status, _sender, _device):
        self._changed = True
        self._values.clear()
        if status:
            self._error = OSError(f"IOHID device unavailable ({status}); {PERMISSION_HINT}")

    def _on_value(self, _context, status, _sender, value):
        # Copy scalar values before returning; the IOHIDValueRef is borrowed.
        try:
            if status or not value:
                raise OSError(f"IOHID input unavailable ({status}); {PERMISSION_HINT}")
            io = self._io
            element = io.IOHIDValueGetElement(value)
            self._values.append(
                Value(
                    io.IOHIDElementGetDevice(element),
                    io.IOHIDValueGetTimeStamp(value),
                    io.IOHIDElementGetReportID(element),
                    io.IOHIDElementGetUsagePage(element),
                    io.IOHIDElementGetUsage(element),
                    io.IOHIDElementIsRelative(element),
                    io.IOHIDValueGetIntegerValue(value),
                )
            )
        except Exception as e:
            self._error = e

    def snapshot(self) -> tuple[Modifier, bool]:
        flags = self._quartz.held_flags()
        held = Modifier.NONE
        for mask, modifier in MODIFIER_FLAGS.items():
            if flags & mask:
                held |= modifier
        return held, any(self._quartz.button_down(button) for button in MOUSE_BUTTONS)

    def now(self) -> int:
        # IOHIDValueGetTimeStamp uses OS AbsoluteTime, the same clock as mach_absolute_time().
        return self._mach_absolute_time()

    def read(self) -> list[Value] | None:
        if not self._changed:
            self._quartz.run(single_source=True)
            # Collect other device sources that are already ready, but leave a fair share of
            # work for the next loop so an input flood cannot starve shutdown or reconciliation.
            for _ in range(_DISPATCH_LIMIT):
                if self._changed or self._error:
                    break
                if self._cf.CFRunLoopRunInMode(self._loop[1], 0, True) != _RUN_HANDLED_SOURCE:
                    break
        if self._error:
            raise self._error
        if self._changed:
            if not self._quartz.listen_access_granted():
                raise PermissionError(PERMISSION_HINT)
            self._changed = False
            self._values.clear()
            return None
        values, self._values = self._values, []
        return values

    def interrupt(self) -> None:
        self._quartz.wake_stop()

    def close(self) -> None:
        if self._loop:
            self._io.IOHIDManagerUnscheduleFromRunLoop(self._manager, *self._loop)
            self._io.IOHIDManagerClose(self._manager, 0)
            self._quartz.close_run_loop()
        self._cf.CFRelease(self._manager)
