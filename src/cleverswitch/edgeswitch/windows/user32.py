import ctypes
import logging
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger(__name__)

WM_INPUT_DEVICE_CHANGE = 0x00FE
WM_INPUT = 0x00FF
WM_QUIT = 0x0012
WM_WTSSESSION_CHANGE = 0x02B1

RI_KEY_BREAK = 0x01
RI_KEY_E0 = 0x02
RI_KEY_E1 = 0x04
MOUSE_MOVE_ABSOLUTE = 0x01

_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
_KEY_DOWN = 0x8000
_HWND_MESSAGE = -3
_UOI_IO = 6
_QS_RAWINPUT = 0x0400
_RIDEV_REMOVE = 0x00000001
_RIDEV_INPUTSINK = 0x00000100
_RIDEV_DEVNOTIFY = 0x00002000
_RID_INPUT = 0x10000003
_RIM_TYPEMOUSE = 0
_RIM_TYPEKEYBOARD = 1
_GIDC_REMOVAL = 2
_USAGE_PAGE_GENERIC_DESKTOP = 0x01
_USAGE_MOUSE = 0x02
_USAGE_KEYBOARD = 0x06
_NOTIFY_FOR_THIS_SESSION = 0
_RPC_S_INVALID_BINDING = 1702
_EVENT_SYSTEM_DESKTOPSWITCH = 0x0020
_WINEVENT_OUTOFCONTEXT = 0x0000
_WINEVENT_SKIPOWNTHREAD = 0x0001


def _last_error() -> int:
    getter = getattr(ctypes, "get_last_error", None)
    return getter() if getter is not None else 0


def _windows_error(error: int) -> OSError:
    if hasattr(ctypes, "WinError"):
        return ctypes.WinError(error)
    return OSError(error, f"Windows error {error}")


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_ulong),
        ("pt", _POINT),
        ("lPrivate", ctypes.c_ulong),
    ]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("style", ctypes.c_uint),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
        ("hIconSm", ctypes.c_void_p),
    ]


class _RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", ctypes.c_ushort),
        ("usUsage", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("hwndTarget", ctypes.c_void_p),
    ]


class _RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", ctypes.c_uint32),
        ("dwSize", ctypes.c_uint32),
        ("hDevice", ctypes.c_void_p),
        ("wParam", ctypes.c_size_t),
    ]


class _RAWMOUSE(ctypes.Structure):
    _fields_ = [
        ("usFlags", ctypes.c_uint16),
        ("_padding", ctypes.c_uint16),  # The button union starts on a ULONG boundary.
        ("usButtonFlags", ctypes.c_uint16),
        ("usButtonData", ctypes.c_uint16),
        ("ulRawButtons", ctypes.c_uint32),
        ("lLastX", ctypes.c_int32),
        ("lLastY", ctypes.c_int32),
        ("ulExtraInformation", ctypes.c_uint32),
    ]


class _RAWKEYBOARD(ctypes.Structure):
    _fields_ = [
        ("MakeCode", ctypes.c_uint16),
        ("Flags", ctypes.c_uint16),
        ("Reserved", ctypes.c_uint16),
        ("VKey", ctypes.c_uint16),
        ("Message", ctypes.c_uint32),
        ("ExtraInformation", ctypes.c_uint32),
    ]


class _RAWINPUTDATA(ctypes.Union):
    _fields_ = [("mouse", _RAWMOUSE), ("keyboard", _RAWKEYBOARD)]


class _RAWINPUT(ctypes.Structure):
    _fields_ = [("header", _RAWINPUTHEADER), ("data", _RAWINPUTDATA)]


@dataclass(frozen=True, slots=True)
class RawKeyboard:
    device: int
    virtual_key: int
    make_code: int
    flags: int


@dataclass(frozen=True, slots=True)
class RawMouse:
    device: int
    flags: int
    button_flags: int
    dx: int
    dy: int


class User32:
    def __init__(self) -> None:
        dll = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
        p = ctypes.c_void_p

        dll.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        dll.GetCursorPos.restype = ctypes.c_int
        dll.GetAsyncKeyState.argtypes = [ctypes.c_int]
        dll.GetAsyncKeyState.restype = ctypes.c_short
        dll.GetThreadDesktop.argtypes = [ctypes.c_uint32]
        dll.GetThreadDesktop.restype = p
        dll.GetUserObjectInformationW.argtypes = [p, ctypes.c_int, p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
        dll.GetUserObjectInformationW.restype = ctypes.c_int
        dll.GetSystemMetrics.argtypes = [ctypes.c_int]
        dll.GetSystemMetrics.restype = ctypes.c_int
        dll.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        dll.RegisterClassExW.restype = ctypes.c_ushort
        dll.UnregisterClassW.argtypes = [ctypes.c_wchar_p, p]
        dll.UnregisterClassW.restype = ctypes.c_int
        dll.CreateWindowExW.argtypes = [
            ctypes.c_ulong,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            p,
            p,
            p,
            p,
        ]
        dll.CreateWindowExW.restype = p
        dll.DestroyWindow.argtypes = [p]
        dll.DestroyWindow.restype = ctypes.c_int
        dll.RegisterRawInputDevices.argtypes = [ctypes.POINTER(_RAWINPUTDEVICE), ctypes.c_uint, ctypes.c_uint]
        dll.RegisterRawInputDevices.restype = ctypes.c_int
        dll.GetRawInputData.argtypes = [p, ctypes.c_uint, p, ctypes.POINTER(ctypes.c_uint), ctypes.c_uint]
        dll.GetRawInputData.restype = ctypes.c_uint
        dll.GetMessageW.argtypes = [ctypes.POINTER(_MSG), p, ctypes.c_uint, ctypes.c_uint]
        dll.GetMessageW.restype = ctypes.c_int
        dll.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]
        dll.DispatchMessageW.restype = ctypes.c_ssize_t
        dll.PostThreadMessageW.argtypes = [ctypes.c_ulong, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        dll.PostThreadMessageW.restype = ctypes.c_int
        dll.GetQueueStatus.argtypes = [ctypes.c_uint]
        dll.GetQueueStatus.restype = ctypes.c_ulong
        win_event_proc = ctypes.WINFUNCTYPE(
            None, p, ctypes.c_uint, p, ctypes.c_long, ctypes.c_long, ctypes.c_ulong, ctypes.c_ulong
        )
        dll.SetWinEventHook.argtypes = [
            ctypes.c_uint,
            ctypes.c_uint,
            p,
            win_event_proc,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_uint,
        ]
        dll.SetWinEventHook.restype = p
        dll.UnhookWinEvent.argtypes = [p]
        dll.UnhookWinEvent.restype = ctypes.c_int
        wtsapi32.WTSRegisterSessionNotification.argtypes = [p, ctypes.c_ulong]
        wtsapi32.WTSRegisterSessionNotification.restype = ctypes.c_int
        wtsapi32.WTSUnRegisterSessionNotification.argtypes = [p]
        wtsapi32.WTSUnRegisterSessionNotification.restype = ctypes.c_int
        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetModuleHandleW.restype = p
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = ctypes.c_ulong

        self._set_dpi_context = getattr(dll, "SetThreadDpiAwarenessContext", None)
        if self._set_dpi_context is not None:
            self._set_dpi_context.argtypes = [p]
            self._set_dpi_context.restype = p
        self._dll = dll
        self._kernel32 = kernel32
        self._wtsapi32 = wtsapi32
        self._win_event_proc_type = win_event_proc
        self._msg = _MSG()
        self._raw_input = _RAWINPUT()
        self._class_name = f"CleverSwitchEdgeSink{id(self):x}"
        self._instance = None
        self._hwnd = None
        self._transition_handler: Callable[[], None] | None = None
        self._session_registered = False
        self._session_registration_error: int | None = None
        self._win_event_hook = None
        self._win_event_proc = None

    # Per-thread, so cursor and virtual-screen coordinates share one unscaled space on mixed-DPI setups.
    def use_per_monitor_dpi(self) -> None:
        if self._set_dpi_context is not None:
            self._set_dpi_context(ctypes.c_void_p(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))

    def current_thread_id(self) -> int:
        return self._kernel32.GetCurrentThreadId()

    # A message-only window whose procedure is user32's own DefWindowProcW, so no Python callback runs
    # inside the input path. RIDEV_INPUTSINK delivers mouse and keyboard input while it is not focused.
    def open_sink_window(
        self, *, device_notifications: bool = False, transition_handler: Callable[[], None] | None = None
    ) -> None:
        self._instance = self._kernel32.GetModuleHandleW(None)
        window_class = _WNDCLASSEXW()
        window_class.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        window_class.lpfnWndProc = ctypes.cast(self._dll.DefWindowProcW, ctypes.c_void_p).value
        window_class.hInstance = self._instance
        window_class.lpszClassName = self._class_name
        if not self._dll.RegisterClassExW(ctypes.byref(window_class)):
            raise _windows_error(_last_error())
        hwnd = self._dll.CreateWindowExW(
            0,
            self._class_name,
            self._class_name,
            0,
            0,
            0,
            0,
            0,
            ctypes.c_void_p(_HWND_MESSAGE),
            None,
            self._instance,
            None,
        )
        if not hwnd:
            error = _last_error()
            self._dll.UnregisterClassW(self._class_name, self._instance)
            raise _windows_error(error)
        self._hwnd = hwnd
        flags = _RIDEV_INPUTSINK | (_RIDEV_DEVNOTIFY if device_notifications else 0)
        if not self._register_raw_input(flags, hwnd):
            error = _last_error()
            self._teardown_window(hwnd, raw_registered=False)
            raise _windows_error(error)
        if transition_handler is not None:
            self._transition_handler = transition_handler
            self._register_session_notification(hwnd)
            proc = self._win_event_proc_type(self._on_win_event)
            self._win_event_proc = proc
            hook = self._dll.SetWinEventHook(
                _EVENT_SYSTEM_DESKTOPSWITCH,
                _EVENT_SYSTEM_DESKTOPSWITCH,
                None,
                proc,
                0,
                0,
                _WINEVENT_OUTOFCONTEXT | _WINEVENT_SKIPOWNTHREAD,
            )
            if not hook:
                error = _last_error()
                self._teardown_window(hwnd, raw_registered=True)
                raise _windows_error(error)
            self._win_event_hook = hook

    def close_sink_window(self) -> None:
        if self._hwnd is None:
            return
        self._teardown_window(self._hwnd, raw_registered=True)

    def _teardown_window(self, hwnd, *, raw_registered: bool) -> None:
        if raw_registered:
            self._register_raw_input(_RIDEV_REMOVE, None)
        if self._win_event_hook is not None:
            self._dll.UnhookWinEvent(self._win_event_hook)
            self._win_event_hook = None
        if self._session_registered:
            self._wtsapi32.WTSUnRegisterSessionNotification(hwnd)
            self._session_registered = False
        self._session_registration_error = None
        self._dll.DestroyWindow(hwnd)
        self._dll.UnregisterClassW(self._class_name, self._instance)
        self._hwnd = None
        self._transition_handler = None
        self._win_event_proc = None

    # WTSRegisterSessionNotification can fail with RPC_S_INVALID_BINDING early at login before Remote
    # Desktop Services is ready. Keep the shared reader and desktop hook alive, warn once per error,
    # and retry on a desktop switch instead of tearing down edge and swipe input.
    def _register_session_notification(self, hwnd) -> None:
        if self._session_registered or not hwnd:
            return
        if self._wtsapi32.WTSRegisterSessionNotification(hwnd, _NOTIFY_FOR_THIS_SESSION):
            self._session_registered = True
            if self._session_registration_error is not None:
                log.info("Windows session change notifications are now registered")
                self._session_registration_error = None
            return
        error = _last_error()
        if error != self._session_registration_error:
            self._session_registration_error = error
            detail = str(_windows_error(error))
            if error == _RPC_S_INVALID_BINDING:
                log.warning(
                    f"Windows session change notifications unavailable "
                    f"(RPC_S_INVALID_BINDING 1702: {detail}); desktop switch hook stays active "
                    f"and registration will retry on a desktop switch"
                )
            else:
                log.warning(
                    f"Windows session change notifications failed (error {error}: {detail}); "
                    f"desktop switch hook stays active and registration will retry on a desktop switch"
                )

    def retry_session_registration(self) -> None:
        if self._transition_handler is not None and not self._session_registered:
            self._register_session_notification(self._hwnd)

    # Out-of-context WinEvent callbacks run on this thread while it pumps messages. Calling the handler here
    # invalidates swipe state and reconciles it against the live desktop before any later WM_INPUT is read,
    # and before retrying WTS registration; posting a custom message instead could leave that message queued
    # behind post-transition input.
    def _on_win_event(self, _hook, event, _hwnd, _id_object, _id_child, _thread, _time) -> None:
        if event == _EVENT_SYSTEM_DESKTOPSWITCH:
            if self._transition_handler is not None:
                self._transition_handler()
            self.retry_session_registration()

    # (GetMessageW result, message id): 0 means WM_QUIT, -1 an error.
    def next_message(self) -> tuple[int, int]:
        result = self._dll.GetMessageW(ctypes.byref(self._msg), None, 0, 0)
        return result, self._msg.message

    # Call before dispatch: DefWindowProcW can release the handle in lParam.
    def read_raw_input(self) -> RawKeyboard | RawMouse | None:
        raw = self._raw_input
        size = ctypes.c_uint(ctypes.sizeof(raw))
        header_size = ctypes.sizeof(_RAWINPUTHEADER)
        copied = self._dll.GetRawInputData(
            self._msg.lParam, _RID_INPUT, ctypes.byref(raw), ctypes.byref(size), header_size
        )
        if not header_size <= copied <= ctypes.sizeof(raw):
            raise OSError("GetRawInputData failed")

        device = raw.header.hDevice or 0
        if raw.header.dwType == _RIM_TYPEKEYBOARD:
            if copied < header_size + ctypes.sizeof(_RAWKEYBOARD):
                raise OSError("Incomplete Raw Input keyboard report")
            keyboard = raw.data.keyboard
            return RawKeyboard(device, keyboard.VKey, keyboard.MakeCode, keyboard.Flags)
        if raw.header.dwType == _RIM_TYPEMOUSE:
            if copied < header_size + ctypes.sizeof(_RAWMOUSE):
                raise OSError("Incomplete Raw Input mouse report")
            mouse = raw.data.mouse
            return RawMouse(device, mouse.usFlags, mouse.usButtonFlags, mouse.lLastX, mouse.lLastY)
        return None

    def removed_device(self) -> int | None:
        if self._msg.wParam != _GIDC_REMOVAL:
            return None
        return ctypes.c_void_p(self._msg.lParam).value

    # DefWindowProcW releases the raw input data of a WM_INPUT.
    def dispatch(self) -> None:
        self._dll.DispatchMessageW(ctypes.byref(self._msg))

    def raw_input_pending(self) -> bool:
        return bool((self._dll.GetQueueStatus(_QS_RAWINPUT) >> 16) & _QS_RAWINPUT)

    def post_quit(self, thread_id: int) -> None:
        self._dll.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)

    # None on the secure desktop (lock screen, UAC prompt).
    def cursor_pos(self) -> tuple[int, int] | None:
        point = _POINT()
        if not self._dll.GetCursorPos(ctypes.byref(point)):
            return None
        return point.x, point.y

    def key_down(self, vk: int) -> bool:
        return bool(self._dll.GetAsyncKeyState(vk) & _KEY_DOWN)

    def input_desktop_active(self) -> bool:
        # GetAsyncKeyState returns zero on an inactive desktop even for held keys.
        desktop = self._dll.GetThreadDesktop(self.current_thread_id())
        active = ctypes.c_int()
        return bool(
            desktop
            and self._dll.GetUserObjectInformationW(desktop, _UOI_IO, ctypes.byref(active), ctypes.sizeof(active), None)
            and active.value
        )

    def virtual_screen(self) -> tuple[int, int, int, int]:
        metrics = self._dll.GetSystemMetrics
        return (
            metrics(_SM_XVIRTUALSCREEN),
            metrics(_SM_YVIRTUALSCREEN),
            metrics(_SM_CXVIRTUALSCREEN),
            metrics(_SM_CYVIRTUALSCREEN),
        )

    def _register_raw_input(self, flags: int, hwnd) -> bool:
        devices = (_RAWINPUTDEVICE * 2)(
            _RAWINPUTDEVICE(_USAGE_PAGE_GENERIC_DESKTOP, _USAGE_MOUSE, flags, hwnd),
            _RAWINPUTDEVICE(_USAGE_PAGE_GENERIC_DESKTOP, _USAGE_KEYBOARD, flags, hwnd),
        )
        return bool(self._dll.RegisterRawInputDevices(devices, 2, ctypes.sizeof(_RAWINPUTDEVICE)))
