"""Wake the reader on kernel evdev and filesystem changes."""

import ctypes
import enum
import errno
import os
import socket
import struct

INPUT_DIR = "/dev/input"

_KOBJECT_UEVENT = 15
_KERNEL_GROUP = 1
_UEVENT_LIMIT = 64
_READ_SIZE = 16384

_IN_ATTRIB = 0x00000004
_IN_MOVED_FROM = 0x00000040
_IN_MOVED_TO = 0x00000080
_IN_CREATE = 0x00000100
_IN_DELETE = 0x00000200
_IN_DELETE_SELF = 0x00000400
_IN_MOVE_SELF = 0x00000800
_IN_UNMOUNT = 0x00002000
_IN_Q_OVERFLOW = 0x00004000
_IN_IGNORED = 0x00008000
_IN_ONLYDIR = 0x01000000
_WATCH_MASK = (
    _IN_ATTRIB | _IN_MOVED_FROM | _IN_MOVED_TO | _IN_CREATE | _IN_DELETE | _IN_DELETE_SELF | _IN_MOVE_SELF | _IN_ONLYDIR
)
_WATCH_LOST = _IN_DELETE_SELF | _IN_MOVE_SELF | _IN_UNMOUNT | _IN_IGNORED
_INOTIFY_EVENT = struct.Struct("iIII")


class Change(enum.Flag):
    NONE = 0
    DEVICES = enum.auto()
    LOST = enum.auto()


class InputChanges:
    def __init__(self) -> None:
        self._watch_id: int | None = None
        self._libc = ctypes.CDLL(None, use_errno=True)
        self._libc.inotify_init1.argtypes = [ctypes.c_int]
        self._libc.inotify_init1.restype = ctypes.c_int
        self._libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self._libc.inotify_add_watch.restype = ctypes.c_int
        self._libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        self._libc.inotify_rm_watch.restype = ctypes.c_int
        self._inotify = self._libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self._inotify < 0:
            raise _inotify_error("inotify_init1")
        try:
            self._kernel = _kernel_socket()
        except BaseException:
            os.close(self._inotify)
            raise

    def filenos(self) -> tuple[int, int]:
        return self._kernel.fileno(), self._inotify

    def refresh(self) -> None:
        watch = self._watch(INPUT_DIR)
        if self._watch_id is not None and self._watch_id != watch:
            # The watch can already have been removed by the kernel.
            self._libc.inotify_rm_watch(self._inotify, self._watch_id)
        self._watch_id = watch

    def read(self, readable: set[int]) -> Change:
        changes = Change.NONE
        if self._kernel.fileno() in readable:
            changes |= self._read_kernel()
        if self._inotify in readable:
            changes |= self._read_inotify()
        return changes

    def close(self) -> None:
        self._kernel.close()
        os.close(self._inotify)

    def _watch(self, directory: str) -> int:
        while True:
            watch = self._libc.inotify_add_watch(self._inotify, os.fsencode(directory), _WATCH_MASK)
            if watch >= 0:
                return watch
            error = _inotify_error("inotify_add_watch", directory)
            parent = os.path.dirname(directory)
            if parent == directory or error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.EACCES):
                raise error
            directory = parent

    def _read_kernel(self) -> Change:
        changes = Change.NONE
        for _ in range(_UEVENT_LIMIT):
            try:
                data, _, flags, address = self._kernel.recvmsg(_READ_SIZE)
            except BlockingIOError:
                break
            except OSError as e:
                if e.errno != errno.ENOBUFS:
                    raise
                changes |= Change.LOST
                break
            if address[0] != 0:
                continue
            if flags & socket.MSG_TRUNC:
                changes |= Change.LOST
            elif _is_evdev_change(data):
                changes |= Change.DEVICES
        return changes

    def _read_inotify(self) -> Change:
        try:
            data = os.read(self._inotify, _READ_SIZE)
        except BlockingIOError:
            return Change.NONE
        changes = Change.NONE
        offset = 0
        while offset < len(data):
            watch, mask, _, name_length = _INOTIFY_EVENT.unpack_from(data, offset)
            offset += _INOTIFY_EVENT.size + name_length
            if mask & _IN_Q_OVERFLOW or (watch == self._watch_id and mask & _WATCH_LOST):
                changes |= Change.LOST
            elif watch == self._watch_id:
                changes |= Change.DEVICES
        return changes


def _kernel_socket() -> socket.socket:
    sock = socket.socket(
        socket.AF_NETLINK, socket.SOCK_RAW | socket.SOCK_NONBLOCK | socket.SOCK_CLOEXEC, _KOBJECT_UEVENT
    )
    try:
        sock.bind((0, _KERNEL_GROUP))
    except BaseException:
        sock.close()
        raise
    return sock


def _is_evdev_change(data: bytes) -> bool:
    _, *properties = data.split(b"\0")
    if b"SUBSYSTEM=input" not in properties or not (b"ACTION=add" in properties or b"ACTION=remove" in properties):
        return False
    prefix = b"DEVNAME=input/event"
    return any(prop.startswith(prefix) and prop[len(prefix) :].isdigit() for prop in properties)


def _inotify_error(operation: str, directory: str | None = None) -> OSError:
    error = ctypes.get_errno()
    return OSError(error, f"{operation}: {os.strerror(error)}", directory)
