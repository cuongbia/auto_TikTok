"""Query a local Windows process by PID plus creation time, without terminating it."""
import os
import ctypes
from ctypes import wintypes as wt


def _query(pid):
    if os.name != "nt" or not isinstance(pid, int) or pid <= 0:
        return "unknown", None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wt.BOOL
    kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel.WaitForSingleObject.restype = wt.DWORD
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.CloseHandle.restype = wt.BOOL
    handle = kernel.OpenProcess(0x1000 | 0x100000, False, pid)
    if not handle:
        return ("closed" if ctypes.get_last_error() == 87 else "unknown"), None
    try:
        created, exited, system, user = (wt.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(system), ctypes.byref(user)):
            return "unknown", None
        stamp = (created.dwHighDateTime << 32) | created.dwLowDateTime
        state = kernel.WaitForSingleObject(handle, 0)
        return ("closed" if state == 0 else "open" if state == 258 else "unknown"), stamp
    finally:
        kernel.CloseHandle(handle)


def capture_process(pid):
    try:
        pid = int(pid)
    except (ValueError, TypeError):
        return None
    state, created = _query(pid)
    return {"pid": pid, "created": created} if state == "open" and created is not None else None


def process_state(identity):
    if not identity:
        return "unknown"
    state, created = _query(identity.get("pid"))
    if created is not None and created != identity.get("created"):
        return "closed"  # This PID has been reused; the original process is gone.
    return state
