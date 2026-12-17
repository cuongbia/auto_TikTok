"""Primary monitor work area in pixels, Chrome launch geometry in DIP."""
import ctypes
from ctypes import wintypes as wt
from dataclasses import dataclass
import json
import math
import os

from .processes import process_state

WINDOW_SCALE = 0.7
WINDOW_WIDTH = 900
WINDOW_HEIGHT = 720


def work_area():
    if os.name == "nt":
        rect = wt.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    return 0, 0, 1920, 1040


def grid(count, area):
    """Choose the largest readable tiles, penalizing empty cells and distortion."""
    x, y, width, height = area
    count = max(1, count)
    def cost(cols):
        rows = math.ceil(count / cols)
        aspect = width * rows / (height * cols)
        return abs(math.log(aspect / 1.4)) + 1.6 * (cols * rows / count - 1)
    cols = min(range(1, count + 1), key=cost)
    rows = math.ceil(count / cols)
    w = min(round(WINDOW_WIDTH * WINDOW_SCALE), width // cols)
    h = min(round(WINDOW_HEIGHT * WINDOW_SCALE), height // rows)
    return [(x + (i % cols) * w, y + (i // cols) * h, w, h) for i in range(count)]


@dataclass(frozen=True)
class Placement:
    bounds: dict
    scale: float


def placement(slot, count, area=None):
    left, top, w, h = grid(max(count, slot + 1), area or work_area())[slot]
    scale = max(0.2, min(WINDOW_SCALE, math.floor(100 * min(w / WINDOW_WIDTH, h / WINDOW_HEIGHT)) / 100))
    return Placement(dict(left=round(left / scale), top=round(top / scale),
                          width=round(w / scale), height=round(h / scale)), scale)


def window_bounds(slot=0):
    return (slot if isinstance(slot, Placement) else placement(slot, slot + 1)).bounds


def chrome_windows(sessions):
    """Only match local browser processes whose PID and creation time still agree."""
    if os.name != "nt":
        return {}
    by_pid = {}
    for session in sessions:
        identity = json.loads(session.get("process") or "null")
        if identity and process_state(identity) == "open":
            by_pid[identity["pid"]] = session["profile_id"]
    if not by_pid:
        return {}
    api = ctypes.windll.user32
    windows = {}
    sizes = {}
    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(handle, _):
        hwnd = wt.HWND(handle)
        pid = wt.DWORD()
        api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        key = by_pid.get(pid.value)
        if key is None or not api.IsWindowVisible(hwnd) or api.GetWindow(hwnd, 4):
            return True
        name = ctypes.create_unicode_buffer(128)
        api.GetClassNameW(hwnd, name, len(name))
        rect = wt.RECT()
        if name.value == "Chrome_WidgetWin_1" and api.GetWindowRect(hwnd, ctypes.byref(rect)):
            size = (rect.right - rect.left) * (rect.bottom - rect.top)
            if size > sizes.get(key, 0):
                windows[key], sizes[key] = handle, size
        return True
    api.EnumWindows(visit, 0)
    return windows


def move_window(handle, rect, restore):
    api = ctypes.windll.user32
    hwnd = wt.HWND(handle)
    if api.IsIconic(hwnd) or api.IsZoomed(hwnd):
        if not restore:
            return False
        api.ShowWindowAsync(hwnd, 9)
    # Never take keyboard focus. Only an explicit rearrange brings Chrome forward.
    flags = 0x4000 | 0x0010  # SWP_ASYNCWINDOWPOS | SWP_NOACTIVATE
    if not restore:
        flags |= 0x0004  # SWP_NOZORDER
    return bool(api.SetWindowPos(hwnd, None, *rect, flags))


class WindowLayout:
    def __init__(self):
        self.order = []
        self.last = None

    def arrange(self, sessions, force=False):
        windows = chrome_windows(sessions)
        area = work_area()
        # Reuse holes before moving existing profiles into a smaller grid.
        new = [s["profile_id"] for s in sessions
               if s["profile_id"] in windows and s["profile_id"] not in self.order]
        order = [k if k in windows else None for k in self.order[:len(windows)]]
        new.extend(k for k in self.order[len(windows):] if k in windows)
        self.order = [k if k is not None else new.pop(0) for k in order] + new
        opened = {s["profile_id"]: s.get("opened") for s in sessions}
        signature = (area, tuple((windows[k], opened[k]) for k in self.order))
        if not force and signature == self.last:
            return 0
        self.last = signature
        return sum(move_window(windows[k], rect, force)
                   for k, rect in zip(self.order, grid(len(windows), area)))
