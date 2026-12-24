"""Sound picker on a local stand-in for TikTok Studio (Vietnamese and English profiles)."""
import unittest

from playwright.sync_api import sync_playwright

from autotik.engine import Control
from autotik.models import NeedsManual
from autotik.publishing import add_sound

PAGE = """<meta charset="utf-8">
<button id="open"><span>+</span> %(add)s</button>
<div id="box" hidden><input placeholder="%(search)s"><div id="list"></div></div>
<script>
const show = names => list.innerHTML = names.map(n => `<div><div>${n}</div><button>%(use)s</button></div>`).join('');
document.querySelector('#open').onclick = () => { box.hidden = false; show(['Suggested A', 'Suggested B']); };
box.querySelector('input').onkeydown = e => {
  if (e.key === 'Enter' && e.target.value !== 'nothing') setTimeout(() => show(['Found ' + e.target.value, 'Other']), 300);
};
list.onclick = e => { if (e.target.tagName === 'BUTTON') { window.picked = e.target.previousElementSibling.innerText; box.hidden = true; } };
</script>"""
LANGUAGES = [dict(add="Thêm âm thanh", search="Tìm kiếm âm thanh", use="Use"),
             dict(add="Add sound", search="Search sounds", use="Use"),
             dict(add="Thêm âm thanh", search="Tìm kiếm âm thanh", use="Sử dụng")]


class PhotoSoundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def open(self, texts=LANGUAGES[0]):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_content(PAGE % texts)
        return page

    def test_searches_and_picks_the_first_result_in_each_language(self):
        for texts in LANGUAGES:
            with self.subTest(**texts):
                page = self.open(texts)
                add_sound(page, "Zouzei Funk", Control(), lambda text: None)
                self.assertEqual(page.evaluate("window.picked"), "Found Zouzei Funk")

    def test_empty_name_picks_a_suggested_sound(self):
        page = self.open()
        add_sound(page, "", Control(), lambda text: None)
        self.assertIn(page.evaluate("window.picked"), ("Suggested A", "Suggested B"))

    def test_no_result_stops_instead_of_using_a_suggestion(self):
        page = self.open()
        with self.assertRaises(NeedsManual):
            add_sound(page, "nothing", Control(), lambda text: None)
        self.assertIsNone(page.evaluate("window.picked || null"))


if __name__ == "__main__":
    unittest.main()
