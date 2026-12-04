"""Процессы Windows: Job Object, именованный мьютекс, запуск дочерних процессов.

Все процессы `ffmpeg` запускаются через `spawn()`: они попадают в Job Object с
флагом «завершить при закрытии», поэтому не переживают приложение даже при его
аварийном завершении. Реализовано через `ctypes`, без `pywin32`.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import subprocess
import sys
from ctypes import wintypes
from typing import Any

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
ERROR_ALREADY_EXISTS = 183
CREATE_NO_WINDOW = 0x08000000


class _IoCounters(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _BasicLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimit),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _kernel32() -> Any:
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k.SetInformationJobObject.restype = wintypes.BOOL
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                          wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CreateMutexW.restype = wintypes.HANDLE
    k.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    return k


class JobObject:
    """Job Object, который завершает все свои процессы при закрытии дескриптора."""

    def __init__(self) -> None:
        self._handle: int | None = None
        if not IS_WINDOWS:
            return
        k = _kernel32()
        handle = k.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = _ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k.SetInformationJobObject(handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                                       ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            err = ctypes.get_last_error()
            k.CloseHandle(handle)
            raise ctypes.WinError(err)
        self._handle = handle

    def assign(self, pid: int) -> None:
        if not IS_WINDOWS or self._handle is None:
            return
        k = _kernel32()
        proc = k.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        if not proc:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not k.AssignProcessToJobObject(self._handle, proc):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            k.CloseHandle(proc)

    def close(self) -> None:
        """Закрывает дескриптор — Windows завершает все процессы задания."""
        if IS_WINDOWS and self._handle is not None:
            _kernel32().CloseHandle(self._handle)
        self._handle = None


_job: JobObject | None = None


def init_job() -> JobObject:
    """Создаёт общий Job Object приложения (один раз при запуске)."""
    global _job
    if _job is None:
        _job = JobObject()
    return _job


def close_job() -> None:
    global _job
    if _job is not None:
        _job.close()
        _job = None


async def spawn(argv: list[str], **kw: Any) -> asyncio.subprocess.Process:
    """Запускает процесс без окна и сразу добавляет его в Job Object приложения."""
    if IS_WINDOWS:
        kw["creationflags"] = kw.get("creationflags", 0) | CREATE_NO_WINDOW
    proc = await asyncio.create_subprocess_exec(*argv, **kw)
    if _job is not None:
        try:
            _job.assign(proc.pid)
        except OSError:
            log.exception("не удалось добавить процесс %s в Job Object", proc.pid)
    return proc


def run_sync(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
    """Синхронный запуск короткой команды (проверка кодировщиков и т. п.)."""
    if IS_WINDOWS:
        kw["creationflags"] = kw.get("creationflags", 0) | CREATE_NO_WINDOW
    return subprocess.run(argv, check=False, capture_output=True, **kw)


class SingleInstance:
    """Именованный мьютекс Windows: `acquired` — первый ли это экземпляр."""

    def __init__(self, name: str) -> None:
        self.acquired = True
        self._handle: int | None = None
        if not IS_WINDOWS:
            return
        k = _kernel32()
        self._handle = k.CreateMutexW(None, True, name)
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            self.acquired = False

    def release(self) -> None:
        if IS_WINDOWS and self._handle:
            _kernel32().CloseHandle(self._handle)
        self._handle = None
