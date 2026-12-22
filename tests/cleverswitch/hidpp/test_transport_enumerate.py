"""Native list ownership during HID enumeration."""

import ctypes

import pytest

from cleverswitch.hidpp import transport


@pytest.fixture
def enumeration(mocker):
    def device(path):
        return transport._DeviceInfo(path=path, product_id=0xC548, usage_page=0xFF00, bus_type=1)

    first = device(b"first")
    first.next = ctypes.pointer(device(b"second"))
    head = ctypes.pointer(first)
    lib = mocker.patch.object(transport, "_lib")
    lib.hid_enumerate.return_value = head
    return head, lib.hid_free_enumeration


def test_enumeration_frees_original_head_once(enumeration):
    head, free = enumeration

    result = transport.enumerate_hid_devices()

    assert [device.path for device in result[0xC548]] == [b"first", b"second"]
    free.assert_called_once_with(head)


def test_enumeration_frees_original_head_when_second_device_raises(enumeration, mocker):
    head, free = enumeration
    error = RuntimeError("device processing failed")
    mocker.patch.object(transport, "HidDeviceInfo", side_effect=[mocker.sentinel.first, error])

    with pytest.raises(RuntimeError) as caught:
        transport.enumerate_hid_devices()

    assert caught.value is error
    free.assert_called_once_with(head)
