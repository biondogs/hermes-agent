"""inotify via ctypes (stdlib only) with 2s fallback poll."""
from __future__ import annotations
import ctypes, ctypes.util, os, select, time, errno
from pathlib import Path

libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
IN_MODIFY = 0x00000002
IN_CLOSE_WRITE = 0x00000008
IN_CREATE = 0x00000200
IN_MOVED_TO = 0x00000080
WATCH_MASK = IN_MODIFY | IN_CLOSE_WRITE | IN_CREATE | IN_MOVED_TO

class Inotify:
    def __init__(self):
        self.fd = -1
        try:
            libc.inotify_init1.argtypes = [ctypes.c_int]
            libc.inotify_init1.restype = ctypes.c_int
            self.fd = libc.inotify_init1(0)
            libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
            libc.inotify_add_watch.restype = ctypes.c_int
        except Exception:
            self.fd = -1

    def add_watch(self, path: str) -> int:
        if self.fd < 0:
            return -1
        return int(libc.inotify_add_watch(self.fd, path.encode(), WATCH_MASK))

    def has_events(self, timeout: float = 0.0) -> bool:
        if self.fd < 0:
            return False
        r, _, _ = select.select([self.fd], [], [], timeout)
        return bool(r)

    def drain(self) -> None:
        if self.fd < 0:
            return
        try:
            os.read(self.fd, 4096)
        except Exception:
            pass

    def close(self) -> None:
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except Exception:
                pass
            self.fd = -1
