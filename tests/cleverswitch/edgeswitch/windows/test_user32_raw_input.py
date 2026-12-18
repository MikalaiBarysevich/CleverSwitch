import ctypes
import logging
import struct
from types import SimpleNamespace

import pytest

from cleverswitch.edgeswitch.windows.user32 import (
    _MSG,
    _RAWINPUT,
    WM_INPUT,
    RawKeyboard,
    RawMouse,
    User32,
)

POINTER = "Q" if ctypes.sizeof(ctypes.c_void_p) == 8 else "I"
HEADER = struct.Struct(f"<II{POINTER}{POINTER}")
HRAWINPUT = 0x1234
DEVICE = 0x12345678


def _read_report(raw_type, payload):
    packet = HEADER.pack(raw_type, HEADER.size + len(payload), DEVICE, 0) + payload

    def get_raw_input_data(handle, command, buffer, size, header_size):
        assert handle == HRAWINPUT
        assert command == 0x10000003  # RID_INPUT
        assert header_size == HEADER.size
        assert ctypes.cast(size, ctypes.POINTER(ctypes.c_uint)).contents.value >= len(packet)
        ctypes.memmove(buffer, packet, len(packet))
        return len(packet)

    native = User32.__new__(User32)
    native._msg = _MSG(lParam=HRAWINPUT)
    native._raw_input = _RAWINPUT()
    native._dll = SimpleNamespace(GetRawInputData=get_raw_input_data)
    return native.read_raw_input()


def test_native_mouse_packet_preserves_flags_button_flags_and_signed_counts():
    payload = struct.pack("<H2xHHIiiI", 0x08, 0x0102, 0, 0, -300, 150, 0)
    assert _read_report(0, payload) == RawMouse(DEVICE, 0x08, 0x0102, -300, 150)


def test_native_keyboard_packet_preserves_virtual_key_make_code_and_prefix_flags():
    payload = struct.pack("<HHHHII", 0x1D, 0x03, 0, 0x11, 0x0101, 0)
    assert _read_report(1, payload) == RawKeyboard(DEVICE, 0x11, 0x1D, 0x03)


@pytest.mark.parametrize("raw_type", [0, 1])
def test_truncated_native_packet_is_treated_as_report_loss(raw_type):
    with pytest.raises(OSError, match="Incomplete Raw Input"):
        _read_report(raw_type, b"\x00" * 8)


def test_device_change_distinguishes_arrival_from_removal_and_recovers_unsigned_handle():
    native = User32.__new__(User32)
    native._msg = _MSG(wParam=1, lParam=-2)
    assert native.removed_device() is None

    native._msg.wParam = 2
    assert native.removed_device() == (1 << (8 * ctypes.sizeof(ctypes.c_void_p))) - 2


def _make_native(calls, *, wts_register=None, hook=None, raw_register=None, get_message=None):
    win_event_proc = ctypes.CFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_ssize_t
    )(lambda *_: 0)
    wts_register = wts_register or (lambda: 1)
    hook = hook or (lambda: 77)

    def register_raw_input(devices, count, size):
        flags = devices[0].dwFlags
        calls.append(("raw", flags))
        return raw_register(flags) if raw_register is not None else 1

    native = User32.__new__(User32)
    native._class_name = "TestRawInput"
    native._instance = None
    native._hwnd = None
    native._transition_handler = None
    native._session_registered = False
    native._session_registration_error = None
    native._win_event_hook = None
    native._win_event_proc = None
    native._msg = _MSG()
    native._raw_input = _RAWINPUT()
    native._win_event_proc_type = ctypes.CFUNCTYPE(
        None,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_long,
        ctypes.c_long,
        ctypes.c_ulong,
        ctypes.c_ulong,
    )
    native._kernel32 = SimpleNamespace(GetModuleHandleW=lambda _: 1)
    native._dll = SimpleNamespace(
        DefWindowProcW=win_event_proc,
        RegisterClassExW=lambda _: 1,
        CreateWindowExW=lambda *_: 1234,
        RegisterRawInputDevices=register_raw_input,
        SetWinEventHook=lambda *args: calls.append(("hook", args[0], args[1], args[3], args[6])) or hook(),
        UnhookWinEvent=lambda handle: calls.append(("unhook", handle)),
        DestroyWindow=lambda hwnd: calls.append(("destroy", hwnd)),
        UnregisterClassW=lambda name, instance: calls.append(("unregister", name)),
        GetMessageW=get_message or (lambda *_: 0),
    )
    native._wtsapi32 = SimpleNamespace(
        WTSRegisterSessionNotification=lambda hwnd, flags: calls.append(("session", hwnd, flags)) or wts_register(),
        WTSUnRegisterSessionNotification=lambda hwnd: calls.append(("session-off", hwnd)),
    )
    return native


def test_session_and_desktop_switch_notifications_are_registered_dispatched_and_unregistered():
    calls = []
    native = _make_native(calls)
    pushed = []
    native.open_sink_window(device_notifications=True, transition_handler=lambda: pushed.append("transition"))

    session = next(call for call in calls if call[0] == "session")
    hook = next(call for call in calls if call[0] == "hook")
    assert session == ("session", 1234, 0)
    assert hook[:4] == ("hook", 0x20, 0x20, native._win_event_proc)
    assert hook[4] & 0x1  # WINEVENT_SKIPOWNTHREAD with out-of-context hook.
    assert ("raw", 0x2100) in calls  # RIDEV_INPUTSINK | RIDEV_DEVNOTIFY
    assert native._session_registered

    native._win_event_proc(0, 0x20, None, 0, 0, 0, 0)
    assert pushed == ["transition"]
    native._win_event_proc(0, 0x03, None, 0, 0, 0, 0)
    assert pushed == ["transition"]

    native.close_sink_window()
    assert ("session-off", 1234) in calls
    assert ("unhook", 77) in calls
    assert ("raw", 1) in calls  # RIDEV_REMOVE
    assert calls[-2:] == [("destroy", 1234), ("unregister", "TestRawInput")]
    assert native._hwnd is None
    assert native._win_event_proc is None
    assert native._transition_handler is None
    assert not native._session_registered
    assert native._session_registration_error is None


def test_wts_invalid_binding_warns_once_keeps_reader_and_hook_and_retries_at_desktop_switch(caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    calls = []
    outcomes = iter([0, 0, 1])
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 1702, raising=False)
    native = _make_native(calls, wts_register=lambda: next(outcomes))
    pushed = []

    def on_transition():
        calls.append(("transition",))
        pushed.append("transition")

    native.open_sink_window(device_notifications=True, transition_handler=on_transition)

    assert native._hwnd == 1234
    assert not native._session_registered
    assert ("raw", 0x2100) in calls
    assert len([call for call in calls if call[0] == "hook"]) == 1
    assert not any(call[0] in ("session-off", "unhook", "destroy", "unregister") for call in calls)
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "RPC_S_INVALID_BINDING" in warnings[0].message
    assert "1702" in warnings[0].message
    assert "retry on a desktop switch" in warnings[0].message

    before = len(calls)
    native._on_win_event(0, 0x20, None, 0, 0, 0, 0)
    assert pushed == ["transition"]
    assert calls[before:] == [("transition",), ("session", 1234, 0)]
    assert len([record for record in caplog.records if record.levelno == logging.WARNING]) == 1

    before = len(calls)
    native._on_win_event(0, 0x20, None, 0, 0, 0, 0)
    assert pushed == ["transition", "transition"]
    assert calls[before:] == [("transition",), ("session", 1234, 0)]
    assert native._session_registered
    assert native._session_registration_error is None
    assert any(record.levelno == logging.INFO and "now registered" in record.message for record in caplog.records)

    native.close_sink_window()
    assert ("session-off", 1234) in calls
    assert ("unhook", 77) in calls
    assert ("raw", 1) in calls
    assert calls[-2:] == [("destroy", 1234), ("unregister", "TestRawInput")]


def test_wts_registration_failure_cleanup_does_not_unregister_failed_session(caplog, monkeypatch):
    calls = []
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 1702, raising=False)
    native = _make_native(calls, wts_register=lambda: 0)
    native.open_sink_window(device_notifications=True, transition_handler=lambda: None)
    assert "RPC_S_INVALID_BINDING" in caplog.text

    native.close_sink_window()
    assert not any(call[0] == "session-off" for call in calls)
    assert ("unhook", 77) in calls
    assert ("raw", 1) in calls
    assert calls[-2:] == [("destroy", 1234), ("unregister", "TestRawInput")]
    assert native._hwnd is None
    assert native._session_registration_error is None


@pytest.mark.parametrize("wts_ok", [True, False])
def test_set_win_event_hook_failure_tears_down_partial_registrations(wts_ok, caplog, monkeypatch):
    calls = []
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    native = _make_native(
        calls,
        wts_register=lambda: 1 if wts_ok else 0,
        hook=lambda: 0,
    )
    with pytest.raises(OSError):
        native.open_sink_window(device_notifications=True, transition_handler=lambda: None)

    assert ("raw", 0x2100) in calls
    assert ("raw", 1) in calls
    assert not any(call[0] == "unhook" for call in calls)
    if wts_ok:
        assert ("session-off", 1234) in calls
    else:
        assert not any(call[0] == "session-off" for call in calls)
        assert "Windows session change notifications failed" in caplog.text
    assert calls[-2:] == [("destroy", 1234), ("unregister", "TestRawInput")]
    assert native._hwnd is None
    assert native._transition_handler is None
    assert native._win_event_proc is None
    assert native._win_event_hook is None
    assert not native._session_registered
    assert native._session_registration_error is None


def test_raw_input_registration_failure_tears_down_window_without_notifications(caplog, monkeypatch):
    calls = []
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 87, raising=False)
    native = _make_native(calls, raw_register=lambda flags: 0)
    with pytest.raises(OSError):
        native.open_sink_window(device_notifications=True, transition_handler=lambda: None)

    assert calls == [("raw", 0x2100), ("destroy", 1234), ("unregister", "TestRawInput")]
    assert native._hwnd is None
    assert native._transition_handler is None
    assert native._win_event_hook is None
    assert "Windows session change notifications" not in caplog.text


def test_raw_input_flood_does_not_retry_session_registration(monkeypatch):
    calls = []
    outcomes = iter([0, 1])
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 1702, raising=False)
    native = _make_native(calls, wts_register=lambda: next(outcomes))

    def get_message(_msg, _hwnd, _min, _max):
        native._msg.message = WM_INPUT
        return 1

    native._dll.GetMessageW = get_message
    native.open_sink_window(device_notifications=True, transition_handler=lambda: None)
    assert not native._session_registered
    assert sum(call[0] == "session" for call in calls) == 1

    for _ in range(1000):
        assert native.next_message() == (1, WM_INPUT)

    assert sum(call[0] == "session" for call in calls) == 1
    assert not native._session_registered


def test_session_registration_retries_successfully_on_desktop_switch(monkeypatch):
    calls = []
    outcomes = iter([0, 1])
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 1702, raising=False)
    native = _make_native(calls, wts_register=lambda: next(outcomes))
    pushed = []
    native.open_sink_window(device_notifications=True, transition_handler=lambda: pushed.append("transition"))
    assert not native._session_registered

    native._on_win_event(0, 0x20, None, 0, 0, 0, 0)
    assert pushed == ["transition"]
    assert native._session_registered
    assert native._session_registration_error is None
    assert sum(call[0] == "session" for call in calls) == 2
