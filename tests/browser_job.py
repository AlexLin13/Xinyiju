"""只管一个浏览器用例的进程。启动器收到父进程许可才派生 Edge，避免子进程抢在入组前启动。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes as w
import subprocess
import sys
import time


class _Limits(ctypes.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", w.DWORD),
                ("working_set", ctypes.c_size_t * 2), ("active_limit", w.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD),
                ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


class _Accounting(ctypes.Structure):
    _fields_ = [("times", ctypes.c_int64 * 4), ("faults", w.DWORD), ("total", w.DWORD),
                ("active", w.DWORD), ("terminated", w.DWORD)]


_START = """
import subprocess, sys
if sys.stdin.buffer.read(1) != b'1':
    sys.exit(1)
sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL))
"""


class BrowserJob:
    def __init__(self, args: list[str], env: dict[str, str]) -> None:
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.argtypes = (w.LPVOID, w.LPCWSTR)
        k.CreateJobObjectW.restype = w.HANDLE
        k.SetInformationJobObject.argtypes = (w.HANDLE, w.DWORD, w.LPVOID, w.DWORD)
        k.QueryInformationJobObject.argtypes = (w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, w.LPVOID)
        k.AssignProcessToJobObject.argtypes = (w.HANDLE, w.HANDLE)
        k.TerminateJobObject.argtypes = (w.HANDLE, w.UINT)
        k.CloseHandle.argtypes = (w.HANDLE,)
        k.OpenProcess.argtypes, k.OpenProcess.restype = (w.DWORD, w.BOOL, w.DWORD), w.HANDLE
        k.WaitForSingleObject.argtypes = (w.HANDLE, w.DWORD)
        self.handle = k.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            limits = _Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            p = self.launcher = subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", _START, *args], env=env,
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                with p.stdin:
                    if not k.AssignProcessToJobObject(self.handle, int(p._handle)):
                        raise ctypes.WinError(ctypes.get_last_error())
                    p.stdin.write(b"1")
            except BaseException:
                p.kill()
                p.wait(10)
                raise
        except BaseException:
            k.CloseHandle(self.handle)
            raise

    def active(self) -> int:
        info = _Accounting()
        if not self.k.QueryInformationJobObject(self.handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.active

    def _hold(self) -> list[int]:
        """作业里每个进程的句柄先拿在手上：作业说没有活的，比进程真放开文件早。"""
        class Ids(ctypes.Structure):
            _fields_ = [("assigned", w.DWORD), ("count", w.DWORD), ("ids", ctypes.c_size_t * 512)]

        got = Ids()
        if not self.k.QueryInformationJobObject(self.handle, 3, ctypes.byref(got), ctypes.sizeof(got), None):
            return []
        return [h for h in (self.k.OpenProcess(0x00100000, False, pid) for pid in got.ids[:got.count]) if h]

    def finish(self) -> None:
        """浏览器已收到正常退出请求。回收仅属于本例的留驻进程，再让清理器处理缓存。"""
        held = self._hold()
        try:
            try:
                self.launcher.wait(10)
            except subprocess.TimeoutExpired:
                pass
            if self.active():
                if not self.k.TerminateJobObject(self.handle, 1):
                    raise ctypes.WinError(ctypes.get_last_error())
                deadline = time.monotonic() + 10
                self.launcher.wait(10)
                while self.active():
                    if time.monotonic() >= deadline:
                        raise AssertionError("本例浏览器子进程未退出")
                    time.sleep(0.02)
        finally:
            for h in held:
                self.k.WaitForSingleObject(h, 20_000)
                self.k.CloseHandle(h)
            self.k.CloseHandle(self.handle)
