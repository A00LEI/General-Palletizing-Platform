from __future__ import annotations

import ctypes
import os
import time
from typing import Optional


ERROR_ALREADY_EXISTS = 183
SW_SHOW = 5
SW_RESTORE = 9
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_SHOWWINDOW = 0x0040


class SingleInstanceGuard:
    """Keep one Viewer process per Windows login session and raise its window."""

    def __init__(self, instance_name: str, window_title: str) -> None:
        self.instance_name = instance_name.strip()
        self.window_title = window_title.strip()
        if not self.instance_name:
            raise ValueError("instance_name不能为空。")
        if not self.window_title:
            raise ValueError("window_title不能为空。")
        self._handle: Optional[int] = None

    def acquire(self) -> bool:
        if self._handle is not None:
            return True
        if os.name != "nt":
            self._handle = -1
            return True
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = (
            ctypes.c_void_p,
            ctypes.c_bool,
            ctypes.c_wchar_p,
        )
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.GetLastError.restype = ctypes.c_ulong
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        kernel32.CloseHandle.restype = ctypes.c_bool
        handle = kernel32.CreateMutexW(None, False, self.instance_name)
        if not handle:
            raise ctypes.WinError()
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._handle = int(handle)
        return True

    def activate_existing_window(self, timeout_seconds: float = 3.0) -> bool:
        if os.name != "nt":
            return False
        user32 = ctypes.windll.user32
        user32.FindWindowW.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p)
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.IsIconic.argtypes = (ctypes.c_void_p,)
        user32.IsIconic.restype = ctypes.c_bool
        user32.ShowWindow.argtypes = (ctypes.c_void_p, ctypes.c_int)
        user32.ShowWindow.restype = ctypes.c_bool
        user32.SetWindowPos.argtypes = (
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        )
        user32.SetWindowPos.restype = ctypes.c_bool
        user32.BringWindowToTop.argtypes = (ctypes.c_void_p,)
        user32.BringWindowToTop.restype = ctypes.c_bool
        user32.SetForegroundWindow.argtypes = (ctypes.c_void_p,)
        user32.SetForegroundWindow.restype = ctypes.c_bool
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        while True:
            handle = user32.FindWindowW(None, self.window_title)
            if handle:
                user32.ShowWindow(
                    handle,
                    SW_RESTORE if user32.IsIconic(handle) else SW_SHOW,
                )
                flags = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
                user32.SetWindowPos(handle, HWND_TOPMOST, 0, 0, 0, 0, flags)
                user32.SetWindowPos(handle, HWND_NOTOPMOST, 0, 0, 0, 0, flags)
                user32.BringWindowToTop(handle)
                user32.SetForegroundWindow(handle)
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)

    def release(self) -> None:
        if self._handle is None:
            return
        if os.name == "nt" and self._handle != -1:
            kernel32 = ctypes.windll.kernel32
            kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
            kernel32.CloseHandle.restype = ctypes.c_bool
            kernel32.CloseHandle(self._handle)
        self._handle = None

    def __enter__(self) -> "SingleInstanceGuard":
        if not self.acquire():
            raise RuntimeError("Viewer已经在运行。")
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
        self.release()
