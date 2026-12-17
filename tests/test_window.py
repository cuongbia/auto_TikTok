import unittest
from unittest.mock import patch

from autotik.window import grid, placement, WindowLayout


class LayoutTests(unittest.TestCase):
    def test_all_counts_fit_without_intersections(self):
        for area in [(0, 0, 1920, 1040), (48, 0, 1318, 768), (0, 40, 3840, 2120),
                     (0, 0, 1080, 1880), (0, 0, 2560, 1400), (0, 0, 3440, 1400)]:
            x, y, w, h = area
            for n in range(1, 51):
                tiles = grid(n, area)
                self.assertEqual(len(tiles), n)
                for i, (l, t, width, height) in enumerate(tiles):
                    self.assertTrue(x <= l < l + width <= x + w)
                    self.assertTrue(y <= t < t + height <= y + h)
                    tile = placement(i, n, area)
                    for name, value in zip(("left", "top", "width", "height"), tiles[i]):
                        self.assertAlmostEqual(tile.bounds[name] * tile.scale, value, delta=1)
                    for a, b, c, d in tiles[:i]:
                        self.assertTrue(a+c <= l or b+d <= t or l+width <= a or t+height <= b)

    def test_full_hd_twenty(self):
        tiles = grid(20, (0, 0, 1920, 1040))
        self.assertEqual(tiles[-1], (1536, 780, 384, 260))

    @patch("autotik.window.work_area", return_value=(0, 0, 1920, 1040))
    @patch("autotik.window.move_window", return_value=True)
    @patch("autotik.window.chrome_windows")
    def test_reflow_preserves_slots_and_manual_changes(self, windows, move, area):
        layout = WindowLayout()
        def arrange(keys, force=False):
            windows.return_value = {k: ord(k) for k in keys}
            return layout.arrange([{"profile_id": k} for k in keys], force)
        self.assertEqual(arrange("abcde"), 5)
        self.assertEqual(arrange("edcba"), 0)
        self.assertEqual(arrange("acdef"), 5)
        self.assertEqual(layout.order, list("afcde"))
        self.assertEqual(arrange("ace"), 3)
        self.assertEqual(layout.order, list("aec"))
        self.assertEqual(arrange("ace", True), 3)
        area.return_value = (0, 0, 1366, 720)
        self.assertEqual(arrange("ace"), 3)
        self.assertEqual(arrange(""), 0)
        self.assertEqual(layout.order, [])
