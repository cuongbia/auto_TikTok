"""Real Chromium, local HTML fixtures only. No TikTok/GPM/API traffic."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from autotik import tiktok
from autotik.models import DEFAULT_SETTINGS, NeedsManual, parse_account


class Control:
    def check(self):
        pass

    def wait(self, seconds):
        pass


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(
            executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe", headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.context.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html", body=self.html(route.request.url)))
        self.login_html = "<html><body>Logged out</body></html>"
        self.upload_html = ""
        self.control = Control()
        self.real_wait = tiktok.wait_for
        self.timeout_patch = patch("autotik.tiktok.wait_for", side_effect=lambda page, predicate, control, seconds=30:
                                   self.real_wait(page, predicate, control, min(seconds, 0.8)))
        self.timeout_patch.start()

    def tearDown(self):
        self.timeout_patch.stop()
        self.context.close()

    def html(self, url):
        if "/login/" in url:
            return self.login_html
        if "/tiktokstudio/upload" in url:
            return self.upload_html
        return "<html><body>Logged out</body></html>"

    def test_email_login_uses_mail_not_id_and_verifies_otp(self):
        self.login_html = """<input name='username'><input type='password'>
        <button data-e2e='login-button' onclick="window.credentials=[document.querySelector('input[name=username]').value,
        document.querySelector('input[type=password]').value]; document.querySelector('#otp').style.display='block'">Log in</button>
        <div id='otp' style='display:none'><input name='code'>
        <button data-e2e='verify-button' onclick="window.otp=document.querySelector('input[name=code]').value;
        document.body.insertAdjacentHTML('beforeend', '&lt;a data-e2e=nav-profile&gt;Profile&lt;/a&gt;')">Verify</button></div>"""
        account = dict(parse_account("never_login_with_id|x@hotmail.com|mailpass|tikpass").__dict__)
        class Mail:
            def baseline(self, control=None):
                return {"old"}
            def wait_code(self, baseline, control, seconds):
                assert baseline == {"old"}
                return "000123"
        with patch("autotik.tiktok.mail_provider", return_value=Mail()):
            tiktok.login(self.page, account, dict(DEFAULT_SETTINGS, mail_api_key="example"), self.control, lambda text: None)
        self.assertEqual(self.page.evaluate("window.credentials"), ["x@hotmail.com", "tikpass"])
        self.assertEqual(self.page.evaluate("window.otp"), "000123")

    def test_existing_session_never_requests_mail(self):
        self.context.unroute("**/*")
        self.context.route("**/*", lambda route: route.fulfill(body="<a data-e2e='nav-profile'>Profile</a>", content_type="text/html"))
        with patch("autotik.tiktok.mail_provider") as provider:
            tiktok.login(self.page, {"email": "x@example.com"}, DEFAULT_SETTINGS, self.control, lambda text: None)
            provider.assert_not_called()

    def test_upload_confirms_only_after_submit(self):
        self.upload_html = """<input type='file' accept='video/mp4'>
        <div contenteditable='true' role='textbox'></div>
        <button>Post settings</button>
        <button data-e2e='post_video_button' onclick="document.body.insertAdjacentHTML('beforeend',
        '&lt;p&gt;Your video has been published&lt;/p&gt;')">Post</button>"""
        submitted = []
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "example.mp4"
            file.write_bytes(b"local fixture")
            tiktok.upload(self.page, [file], "Caption #example", "video", self.control,
                           lambda text: None, lambda: submitted.append(True))
            self.assertEqual(self.page.locator("[contenteditable]").inner_text(), "Caption #example")
        self.assertEqual(submitted, [True])

    def test_photo_does_not_silently_upload_as_video(self):
        self.upload_html = "<input type='file' accept='video/mp4'>"
        with self.assertRaises(NeedsManual):
            tiktok.upload(self.page, [Path("a.jpg")], "caption", "photo", self.control, lambda text: None, lambda: None)

    def test_photo_supported_fixture_uploads_set(self):
        self.upload_html = """<input type='file' accept='image/*' multiple>
        <div contenteditable='true' role='textbox'></div>
        <button onclick="document.body.insertAdjacentHTML('beforeend',
        '&lt;p&gt;Your post has been published&lt;/p&gt;')">Post</button>"""
        with tempfile.TemporaryDirectory() as directory:
            files = [Path(directory) / name for name in ("a.jpg", "b.png")]
            for file in files:
                file.write_bytes(b"local fixture")
            tiktok.upload(self.page, files, "Photos #example", "photo", self.control, lambda text: None, lambda: None)
            self.assertEqual(self.page.locator("input[type=file]").evaluate("e=>e.files.length"), 2)


if __name__ == "__main__":
    unittest.main()
