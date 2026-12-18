import errno
import socket
import sys
from unittest.mock import Mock

import pytest

if sys.platform != "linux":
    pytest.skip("Linux input-change tests", allow_module_level=True)

from cleverswitch.swipeswitch.linux import input_changes  # noqa: E402
from cleverswitch.swipeswitch.linux.input_changes import Change  # noqa: E402

_EVDEV_ADD = b"add@/devices/example/input/input1/event0\0ACTION=add\0SUBSYSTEM=input\0DEVNAME=input/event0\0"


def test_kernel_watcher_accepts_only_kernel_evdev_notifications(monkeypatch, tmp_path):
    kernel = Mock()
    kernel.recvmsg.side_effect = [
        (_EVDEV_ADD, [], 0, (123, 1)),
        (_EVDEV_ADD.replace(b"DEVNAME=input/event0", b"DEVNAME=input/mouse0"), [], 0, (0, 1)),
        BlockingIOError(),
        (_EVDEV_ADD, [], 0, (0, 1)),
        BlockingIOError(),
        (b"partial", [], socket.MSG_TRUNC, (0, 1)),
        OSError(errno.ENOBUFS, "queue overflow"),
    ]
    monkeypatch.setattr(input_changes, "_kernel_socket", lambda: kernel)
    monkeypatch.setattr(input_changes, "INPUT_DIR", str(tmp_path))
    changes = input_changes.InputChanges()
    readable = {changes.filenos()[0]}
    try:
        assert changes.read(readable) == Change.NONE
        assert changes.read(readable) == Change.DEVICES
        assert changes.read(readable) == Change.LOST
    finally:
        changes.close()
    kernel.close.assert_called_once()


def test_inotify_detects_permissions_and_follows_input_directory_replacement(monkeypatch, tmp_path):
    kernel = Mock()
    monkeypatch.setattr(input_changes, "_kernel_socket", lambda: kernel)
    directory = tmp_path / "input"
    monkeypatch.setattr(input_changes, "INPUT_DIR", str(directory))
    node = directory / "event0"
    changes = input_changes.InputChanges()
    readable = {changes.filenos()[1]}
    try:
        changes.refresh()
        directory.mkdir()
        assert changes.read(readable) == Change.DEVICES
        changes.refresh()
        node.touch()
        assert changes.read(readable) == Change.DEVICES
        node.chmod(0o600)
        assert changes.read(readable) == Change.DEVICES
        directory.rename(tmp_path / "old-input")
        assert changes.read(readable) & Change.LOST
        changes.refresh()
        directory.mkdir()
        assert changes.read(readable) == Change.DEVICES
        changes.refresh()
        node.touch()
        assert changes.read(readable) == Change.DEVICES
    finally:
        changes.close()
