"""Shared Chrome launch geometry (dimensions are device-independent pixels)."""
WINDOW_SCALE = 0.7
WINDOW_WIDTH = 900
WINDOW_HEIGHT = 720


def window_bounds(slot=0):
    return {"left": (slot % 3) * 420, "top": (slot // 3) * 300,
            "width": WINDOW_WIDTH, "height": WINDOW_HEIGHT}
