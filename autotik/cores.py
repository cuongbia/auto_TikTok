"""Discover installed GPM Chrome cores; do not infer them from saved profiles."""
import ctypes
import os
from pathlib import Path
import re
import stat
import hashlib
from functools import lru_cache
from urllib.parse import urlsplit


# Verified against this exact legacy executable. Disk Chrome versions and API
# catalog identifiers differ for 129; newer disk cores are not in its API catalog.
# Scope by binary digest so a future GPM build keeps its own capabilities.
LEGACY_API_CATALOGS = {
    "f861c9505331643eaf27c46771231a3da48ba638fffd8589b4aaab00d0a92306": {
        "107.0.5304.8": "107.0.5304.8", "111.0.5563.50": "111.0.5563.50",
        "115.0.5790.75": "115.0.5790.75", "119.0.6045.124": "119.0.6045.124",
        "121.0.6167.140": "121.0.6167.140", "124.0.6367.29": "124.0.6367.29",
        "127.0.6533.73": "127.0.6533.73", "129.0.6668.59": "129.0.6533.73",
    }
}


@lru_cache(maxsize=16)
def _binary_digest(path, modified, size):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def installation_digest(settings, mode):
    configured = Path(settings["gpm_path"]) if settings.get("gpm_path") else None
    if configured and configured.is_dir():
        configured = configured / ("GPMLoginGlobal.exe" if mode == "global" else "GPMLogin.exe")
    if not configured:
        roots = running_roots(mode == "global")
        if len(roots) == 1:
            configured = roots[0] / ("GPMLoginGlobal.exe" if mode == "global" else "GPMLogin.exe")
    try:
        info = configured.stat()
        return _binary_digest(str(configured.resolve()), info.st_mtime_ns, info.st_size)
    except (OSError, AttributeError):
        return None


def api_versions(settings, mode):
    installed = installed_versions(settings, mode)
    catalog = LEGACY_API_CATALOGS.get(installation_digest(settings, mode)) if mode == "legacy" else None
    if catalog is None:
        return installed
    return list(dict.fromkeys(catalog[v] for v in installed if v in catalog))


def file_version(path):
    if os.name != "nt":
        return None
    try:
        api = ctypes.WinDLL("version", use_last_error=True)
        api.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
        api.GetFileVersionInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
        api.VerQueryValueW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint)]
        size = api.GetFileVersionInfoSizeW(str(path), None)
        if not 0 < size < 1048576:
            return None
        data = ctypes.create_string_buffer(size)
        if not api.GetFileVersionInfoW(str(path), 0, size, data):
            return None
        pointer, length = ctypes.c_void_p(), ctypes.c_uint()
        if not api.VerQueryValueW(data, "\\", ctypes.byref(pointer), ctypes.byref(length)) or length.value < 52:
            return None
        words = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint32))
        if words[0] != 0xFEEF04BD:
            return None
        return ".".join(str(n) for n in (words[2] >> 16, words[2] & 65535, words[3] >> 16, words[3] & 65535))
    except (OSError, ValueError):
        return None


def running_roots(global_mode=False):
    if os.name != "nt":
        return []
    from ctypes import wintypes as w
    class Entry(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
                    ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD), ("priority", w.LONG),
                    ("flags", w.DWORD), ("name", w.WCHAR * 260)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = w.HANDLE
    kernel.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
    kernel.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.CreateToolhelp32Snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        return []
    names = {"gpmloginglobal.exe"} if global_mode else {"gpmlogin.exe", "gpm-login.exe", "gpm login.exe"}
    roots = []
    try:
        entry = Entry()
        entry.size = ctypes.sizeof(entry)
        more = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while more:
            if entry.name.lower() in names:
                process = kernel.OpenProcess(0x1000, False, entry.pid)
                if process:
                    try:
                        buffer, size = ctypes.create_unicode_buffer(32768), w.DWORD(32768)
                        if kernel.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                            roots.append(Path(buffer.value).parent)
                    finally:
                        kernel.CloseHandle(process)
            more = kernel.Process32NextW(handle, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(handle)
    return list(dict.fromkeys(roots))


def installed_versions(settings, mode):
    if urlsplit(settings["gpm_url"]).hostname not in ("127.0.0.1", "localhost", "::1"):
        return []
    location = settings.get("gpm_path", "").strip()
    configured = Path(location) if location else None
    if configured and configured.is_file():
        configured = configured.parent
    roots = running_roots(mode == "global")
    if len(roots) > 1:
        roots = [r for r in roots if configured and r.resolve() == configured.resolve()]
    elif not roots and configured and configured.is_dir():
        roots = [configured]
    if mode == "global" and os.environ.get("APPDATA"):
        browsers = Path(os.environ["APPDATA"]) / "GPMLoginGlobal" / "Browsers"
        if browsers.is_dir():
            roots.append(browsers)
    versions = set()
    pending = [(p, 0) for p in roots]
    visited = set()
    while pending and len(visited) < 4000:
        directory, depth = pending.pop()
        if directory in visited:
            continue
        visited.add(directory)
        try:
            entries = list(directory.iterdir())
            for entry in entries:
                if entry.is_file() and entry.name.lower() in ("chrome.exe", "chromium.exe", "gpmbrowser.exe", "gpm_browser.exe"):
                    version = file_version(entry)
                    if version and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", version):
                        versions.add(version)
                if (depth < 6 and entry.is_dir() and not entry.is_symlink()
                        and not (os.name == "nt" and entry.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                        and entry.name.lower() not in {"profiles", "profile", "user data", "cache", "log", "logs", ".git", "node_modules", "app_data"}
                        and "firefox" not in entry.name.lower()):
                    pending.append((entry, depth + 1))
        except OSError:
            continue
    return sorted(versions, key=lambda v: tuple(map(int, v.split("."))))
