"""Real Chromium, local HTML fixtures only. No TikTok/GPM/API traffic."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from autotik import tiktok
from autotik.models import DEFAULT_SETTINGS, NeedsManual, parse_account


class Control:
    def __init__(self):
        self.waits = []

    def check(self):
        pass

    def wait(self, seconds):
        self.waits.append(seconds)


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(
            executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe", headless=True,
            proxy={"server": "http://127.0.0.1:9"},
            args=["--disable-background-networking", "--disable-component-update", "--disable-sync"])

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.context.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html; charset=utf-8", body=self.html(route.request.url)))
        self.login_html = "<html><body>Logged out</body></html>"
        self.profile_html = "<a data-e2e='nav-profile' href='/@fixture_user'>Profile</a>"
        self.setting_html = ""
        self.upload_html = ""
        self.frame_html = ""
        self.control = Control()
        self.real_wait = tiktok.wait_for
        self.timeout_patch = patch("autotik.tiktok.wait_for", side_effect=lambda page, predicate, control, seconds=30:
                                   self.real_wait(page, predicate, control, min(seconds, 0.8)))
        self.timeout_patch.start()

    def tearDown(self):
        self.timeout_patch.stop()
        self.context.close()

    def html(self, url):
        if "/fixture_upload_frame" in url:
            return self.frame_html
        if "/login/" in url:
            return self.login_html
        if "/tiktokstudio/upload" in url:
            return self.upload_html
        if "/setting" in url:
            return self.setting_html
        if "/profile" in url or "/@" in url:
            return self.profile_html
        return "<html><body>Logged out</body></html>"

    def test_reference_email_method_split_otp_next_and_profile(self):
        self.login_html = """<input name='username'><input type='password'><button type='submit' onclick='submitted()'>Log in</button>
        <script>
        function submitted(){document.body.innerHTML=`<div class='pc-home-item' onclick='chooseEmail()'>Email</div><button onclick='sessionStorage.setItem("phone","wrong")'>Phone</button>`;}
        function chooseEmail(){sessionStorage.setItem('method','email');document.body.innerHTML=`<div role='dialog'>Nhập mã gồm 6 chữ số
            <input maxlength='1'><input maxlength='1'><input maxlength='1'><input maxlength='1'><input maxlength='1'><input maxlength='1'>
            <button onclick='verified()'>Next</button></div>`;}
        function verified(){sessionStorage.setItem('entered',Array.from(document.querySelectorAll('input')).map(x=>x.value).join(''));
            document.body.innerHTML='<a data-e2e="nav-profile" href="/@fixture_user">Profile</a>';}
        </script>"""
        class Mail:
            reads = 0
            def baseline(inner, control=None):
                inner.reads += 1
                return {str(inner.reads)}
            def wait_code(inner, baseline, control, seconds):
                self.assertEqual(baseline, {"2"})
                return "012345"
        logs = []
        with patch("autotik.tiktok.mail_provider", return_value=Mail()):
            result = tiktok.login(self.page, dict(parse_account("id|fixture@1mailapi.com|pass").__dict__), dict(DEFAULT_SETTINGS, mail_api_key="fixture_key"), self.control, logs.append)
        self.assertEqual(result["username"], "fixture_user")
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('method')"), "email")
        self.assertIsNone(self.page.evaluate("sessionStorage.getItem('phone')"))
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('entered')"), "012345")
        self.assertTrue(any("/profile" in s for s in logs))
        self.assertNotIn("012345", " ".join(logs))
        self.assertGreaterEqual(sum(self.control.waits), 50)
        self.assertLessEqual(sum(self.control.waits), 90)

    def test_studio_stacked_prompts_leave_unrelated_buttons_alone(self):
        from autotik.publishing import dismiss_popups
        self.page.set_content("""
        <button onclick="this.remove()">Accept all</button>
        <div>Notifications<button onclick="window.wrong=true">Turn on</button></div>
        <div style="position:fixed;inset:0;background:white">Automatic content checks
          <button onclick="this.parentElement.remove()">Turn on</button>
        </div>""")
        dismiss_popups(self.page, self.control)
        self.assertEqual(self.page.locator("button").all_inner_texts(), ["Turn on"])
        self.assertFalse(self.page.evaluate("window.wrong"))

    def test_studio_chained_popups_across_frames_before_caption_and_post(self):
        self.timeout_patch.stop()
        self.upload_html = """
        <button onclick="this.remove()"><span>Chấp nhận tất cả</span></button>
        <div>Thông báo<button onclick="window.wrong=true">Bật</button></div>
        <iframe src='/fixture_upload_frame'></iframe>
        <div id="checks" hidden style="position:fixed;inset:0;background:white">
          Bật kiểm tra nội dung tự động?
          <button onclick="checks.remove();frames[0].showTip()"><span>Bật</span></button>
        </div>"""
        self.frame_html = """
        <input type="file" accept="video/mp4" onchange="setTimeout(()=>parent.checks.hidden=false,150)">
        <div id="tip" hidden><button onclick="tip.remove();editor.hidden=false"><span>Đã hiểu</span></button></div>
        <div id="editor" hidden contenteditable="true" oninput="late.hidden=false"></div>
        <button data-e2e="post_video_button" onclick="parent.saved=editor.innerText;
          document.body.innerHTML='Your video has been published'">Đăng</button>
        <div id="late" hidden style="position:fixed;inset:0;background:white">
          <button onclick="this.parentElement.remove()">Got it</button>
        </div>
        <script>function showTip(){tip.hidden=false}</script>"""
        submitted = []
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "demo.mp4"
            file.write_bytes(b"fixture")
            tiktok.upload(self.page, [file], "Nội dung #test", "video", self.control,
                          lambda _: None, lambda: submitted.append(True))
        self.assertEqual(submitted, [True])
        self.assertEqual(self.page.evaluate("window.saved"), "Nội dung #test")
        self.assertFalse(self.page.evaluate("window.wrong"))
        self.assertEqual(self.control.waits.count(1.5), 4)

    def test_reference_iframe_caption_and_post_now_do_not_click_navigation(self):
        self.upload_html = """<button onclick="sessionStorage.setItem('wrong_nav','yes')">Post</button>
        <div contenteditable='true' id='search'>Search</div><iframe src='/fixture_upload_frame'></iframe>"""
        self.frame_html = """<input type='file' accept='video/mp4' style='display:none'>
        <div class='notranslate' contenteditable='true'></div>
        <button onclick="sessionStorage.setItem('post_count',Number(sessionStorage.getItem('post_count')||0)+1);
        document.querySelector('#confirm').style.display='block'">Post</button>
        <div role='dialog' id='confirm' style='display:none'><button onclick="sessionStorage.setItem('caption',document.querySelector('[contenteditable]').innerText);
        sessionStorage.setItem('confirm_count',Number(sessionStorage.getItem('confirm_count')||0)+1);window.top.location.href='/tiktokstudio/content'">Post now</button></div>"""
        submits = []
        with tempfile.TemporaryDirectory() as root:
            file = Path(root)/"fixture.mp4"; file.write_bytes(b"fixture")
            tiktok.upload(self.page, [file], "Giữ nguyên #vn", "video", self.control, lambda text: None, lambda: submits.append(True))
        self.assertEqual(submits, [True])
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('caption')"), "Giữ nguyên #vn")
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('post_count')"), "1")
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('confirm_count')"), "1")
        self.assertIsNone(self.page.evaluate("sessionStorage.getItem('wrong_nav')"))
        self.assertIn("/tiktokstudio/content", self.page.url)

    def studio_continue_prompt(self, role=""):
        self.upload_html = f"""<input type=file accept='video/mp4'><div contenteditable=true></div>
        <button data-e2e='post_video_button' onclick="box.hidden=false">Đăng</button>
        <div id=box hidden style="position:fixed;inset:0;background:white">
          <h2>Tiếp tục đăng?</h2>
          <p>Chúng tôi vẫn đang kiểm tra video của bạn.</p>
          <button onclick="window.wrong=true">Hủy</button>
          <div {role} onclick="window.posts++;setTimeout(()=>document.body.innerHTML='Your video has been published',400)">
             <span>Đăng&nbsp;ngay</span>
          </div>
        </div>
        <script>window.posts=0;window.onbeforeunload=e=>{{e.preventDefault();e.returnValue='';}}</script>"""

    def test_vietnamese_post_now_custom_controls_click_once(self):
        self.timeout_patch.stop()
        for role in ("role=button", "", "role=button aria-label=Confirm"):
            with self.subTest(role=role), tempfile.TemporaryDirectory() as root:
                self.studio_continue_prompt(role)
                if "aria-label" in role:
                    self.upload_html = self.upload_html.replace("box.hidden=false",
                        "box.hidden=false;shield.hidden=false;setTimeout(()=>shield.remove(),1100)")
                    self.upload_html += '<div id=shield hidden style="position:fixed;inset:0"></div>'
                file = Path(root)/"fixture.mp4"
                file.write_bytes(b"fixture")
                submits = []
                with patch("autotik.tiktok.wait_for", side_effect=lambda page, fn, control, seconds:
                           self.real_wait(page, fn, control, 5)):
                    tiktok.upload(self.page, [file], "Đăng ngay", "video", self.control,
                                  lambda _: None, lambda: submits.append(True))
                self.assertEqual(submits, [True])
                self.assertEqual(self.page.evaluate("window.posts"), 1)
                self.assertFalse(self.page.evaluate("window.wrong"))
                self.page.evaluate("window.onbeforeunload=null")

    def test_stop_on_post_now_closes_only_upload_without_unload_prompt(self):
        from autotik.engine import Control as RunControl
        from autotik.models import Cancelled
        control = RunControl()
        control.wait = lambda seconds: control.check()
        self.studio_continue_prompt("role=button")
        other = self.context.new_page()
        self.page.bring_to_front()
        self.timeout_patch.stop()
        dialogs, clicks = [], []
        self.page.on("dialog", lambda d: (dialogs.append(d.type), d.dismiss()))
        self.page.expose_function("clickedPostNow", lambda: clicks.append(True))
        self.upload_html = self.upload_html.replace("window.posts++;", "clickedPostNow();window.posts++;")
        def report(message):
            if message.startswith("[94%]"):
                control.stopped.set()
        with tempfile.TemporaryDirectory() as root:
            file = Path(root)/"fixture.mp4"
            file.write_bytes(b"fixture")
            with self.assertRaises(Cancelled), patch("autotik.tiktok.wait_for",
                    side_effect=lambda page, fn, control, seconds: self.real_wait(page, fn, control, 5)):
                tiktok.upload(self.page, [file], "caption", "video", control, report, lambda: None)
            self.assertTrue(file.exists())
        self.assertTrue(self.page.is_closed())
        self.assertFalse(other.is_closed())
        self.assertEqual((dialogs, clicks), ([], []))

    def test_post_now_click_alone_is_not_publication_confirmation(self):
        self.upload_html = """<input type='file' accept='video/mp4'><div contenteditable='true'></div>
        <button data-e2e='post_video_button' onclick="document.querySelector('#confirm').style.display='block'">Post</button>
        <div role='dialog' id='confirm' style='display:none'><button onclick="sessionStorage.setItem('clicked','yes')">Post now</button></div>"""
        submits = []
        with tempfile.TemporaryDirectory() as root:
            file = Path(root)/"fixture.mp4"; file.write_bytes(b"fixture")
            with self.assertRaises(NeedsManual):
                tiktok.upload(self.page, [file], "caption", "video", self.control, lambda text: None, lambda: submits.append(True))
            self.assertTrue(file.exists())
        self.assertEqual(submits, [True])
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('clicked')"), "yes")

    def test_preexisting_upload_toast_is_not_post_confirmation(self):
        self.upload_html = """<input type='file' accept='video/mp4'><div contenteditable='true'></div>
        <p>Your video has been uploaded</p><button data-e2e='post_video_button'>Post</button>"""
        with tempfile.TemporaryDirectory() as root:
            file = Path(root)/"fixture.mp4"; file.write_bytes(b"fixture")
            with self.assertRaises(NeedsManual):
                tiktok.upload(self.page, [file], "caption", "video", self.control, lambda text: None, lambda: None)

    def test_password_login_can_finish_when_mail_is_unavailable_but_otp_is_not_requested(self):
        from autotik.models import AppError
        self.login_html = """<input name='username'><input type='password'>
        <button type='submit' onclick="document.body.innerHTML='&lt;a data-e2e=nav-profile&gt;Profile&lt;/a&gt;'">Log in</button>"""
        provider = type("Mail", (), {"baseline": lambda *a: (_ for _ in ()).throw(AppError("mail unavailable"))})()
        with patch("autotik.tiktok.mail_provider", return_value=provider):
            result = tiktok.login(self.page, dict(parse_account("id|fixture@1mailapi.com|password").__dict__), dict(DEFAULT_SETTINGS, mail_api_key="fixture_key"), self.control, lambda text: None)
        self.assertEqual(result["username"], "fixture_user")

    def test_email_login_uses_mail_not_id_and_verifies_otp(self):
        self.login_html = """<input name='username'><input type='password'>
        <button data-e2e='login-button' onclick="window.credentials=[document.querySelector('input[name=username]').value,
        document.querySelector('input[type=password]').value]; sessionStorage.setItem('credentials',JSON.stringify(window.credentials)); document.querySelector('#otp').style.display='block'">Log in</button>
        <div id='otp' style='display:none'><input name='code'>
        <button data-e2e='verify-button' onclick="window.otp=document.querySelector('input[name=code]').value;
        sessionStorage.setItem('otp',window.otp); document.body.innerHTML='&lt;a data-e2e=nav-profile&gt;Profile&lt;/a&gt;'">Verify</button></div>"""
        account = dict(parse_account("never_login_with_id|x@hotmail.com|mailpass|tikpass").__dict__)
        class Mail:
            def baseline(self, control=None):
                return {"old"}
            def wait_code(self, baseline, control, seconds):
                assert baseline == {"old"}
                return "000123"
        with patch("autotik.tiktok.mail_provider", return_value=Mail()):
            tiktok.login(self.page, account, dict(DEFAULT_SETTINGS, mail_api_key="example"), self.control, lambda text: None)
        self.assertEqual(self.page.evaluate("JSON.parse(sessionStorage.getItem('credentials'))"), ["x@hotmail.com", "tikpass"])
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('otp')"), "000123")

    def test_manual_confirmation_wait_then_profile_identity(self):
        self.login_html = """<input name=username><input type=password>
        <button type=submit onclick="document.body.innerHTML='&lt;input name=code&gt;'">Log in</button>"""
        reports = []
        def report(text):
            reports.append(text)
            if "120 giây" in text:
                # Simulate the signed-in response after the user completes verification.
                self.page.set_content('<a data-e2e="nav-profile" href="/@fixture_user">Profile</a>')
        with patch("autotik.tiktok.mail_provider") as provider:
            provider.return_value.baseline.return_value = set()
            provider.return_value.wait_code.return_value = "000000"
            account = dict(parse_account("id|fixture@1mailapi.com|pass").__dict__)
            result = tiktok.login(self.page, account, dict(DEFAULT_SETTINGS, mail_api_key="fixture"), self.control, report)
        self.assertEqual(result["username"], "fixture_user")
        self.assertTrue(any("120 giây" in message for message in reports))

    def test_creation_date_only_from_matching_profile(self):
        from autotik.tiktok import creation_date, creation_date_from_user_id
        self.assertEqual(creation_date(1623758400000), creation_date(1623758400))
        self.assertEqual(creation_date(0), "")
        self.assertEqual(creation_date("unknown"), "")
        self.assertEqual(creation_date_from_user_id(str(1623758400 << 32)), "15/06/2021")
        self.assertEqual(creation_date_from_user_id("12345"), "")
        self.page.goto("https://www.tiktok.com/@fixture_user")
        html = """<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">
        {"__DEFAULT_SCOPE__":{"webapp.user-detail":{"userInfo":{"user":{
        "uniqueId":"fixture_user","createTime":1623758400}}}}}</script>"""
        self.page.set_content(html)
        self.assertEqual(tiktok.account_info(self.page, self.control)["created_date"], "15/06/2021")
        self.page.set_content(html.replace("fixture_user", "other_user"))
        self.assertNotIn("created_date", tiktok.account_info(self.page, self.control))

    def test_account_info_reloads_profile_ssr_and_decodes_snowflake_date(self):
        uid = str(1657411200 << 32)
        ssr = f"""<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">
        {{"__DEFAULT_SCOPE__":{{"webapp.user-detail":{{"userInfo":{{
            "user":{{"id":"{uid}","uniqueId":"spa_user","nickname":"SPA Name","createTime":0,"avatarThumb":"https://img.example/a.jpg"}},
            "stats":{{"followerCount":87,"followingCount":40,"heartCount":120}}
        }}}}}}}}</script>"""
        self.context.unroute("**/*")
        def serve(route):
            if "/@spa_user" in route.request.url:
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=ssr)
            else:
                route.fulfill(status=200, content_type="text/html; charset=utf-8",
                              body="<a data-e2e='nav-profile' href='/@spa_user'>Profile</a>")
        self.context.route("**/*", serve)
        self.page.goto("https://www.tiktok.com/foryou")
        info = tiktok.account_info(self.page, self.control)
        self.assertEqual(info["username"], "spa_user")
        self.assertEqual(info["user_id"], uid)
        self.assertEqual(info["followers"], 87)
        self.assertEqual(info["following"], 40)
        self.assertEqual(info["likes"], 120)
        self.assertEqual(info["created_date"], "10/07/2022")

    def test_finish_upload_survives_navigation_browser_error_and_completes_hold(self):
        from playwright.sync_api import Error as BrowserError
        from unittest.mock import MagicMock
        page = MagicMock()
        page.url = "https://www.tiktok.com/tiktokstudio/upload"
        page.frames = []
        page.goto.side_effect = BrowserError("net::ERR_ABORTED")
        progress = {}
        tiktok.finish_upload(page, self.control, lambda _: None, progress, lambda: None)
        self.assertTrue(progress["content_checked"])
        self.assertEqual(progress["remaining"], 0)

    def test_existing_session_never_requests_mail(self):
        self.context.unroute("**/*")
        self.context.route("**/*", lambda route: route.fulfill(body="<a data-e2e='nav-profile'>Profile</a>", content_type="text/html"))
        with patch("autotik.tiktok.mail_provider") as provider:
            tiktok.login(self.page, {"email": "x@example.com"}, DEFAULT_SETTINGS, self.control, lambda text: None)
            provider.assert_not_called()

    def test_existing_session_survives_slow_profile_timeout(self):
        from playwright.sync_api import TimeoutError as BrowserTimeout
        self.context.unroute("**/*")
        self.context.route("**/*", lambda route: route.fulfill(body="<a data-e2e='nav-profile'>Profile</a>", content_type="text/html"))
        real_goto = self.page.goto
        def flaky_goto(url, **kwargs):
            if "/profile" in url:
                raise BrowserTimeout("Timeout 45000ms exceeded.")
            return real_goto(url, **kwargs)
        with patch.object(self.page, "goto", side_effect=flaky_goto):
            result = tiktok.login(self.page, {"email": "x@1mailapi.com"}, DEFAULT_SETTINGS, self.control, lambda _: None)
        self.assertEqual(result, {})

    def test_otp_without_key_points_to_settings_instead_of_generic_form_error(self):
        self.login_html = """<input name='username'><input type='password'>
        <button type='submit' onclick="document.body.innerHTML='&lt;input name=code&gt;'">Log in</button>"""
        account = dict(parse_account("id|fixture@1mailapi.com|password").__dict__)
        with self.assertRaisesRegex(NeedsManual, "API key"):
            tiktok.login(self.page, account, dict(DEFAULT_SETTINGS, mail_api_key=""), self.control, lambda _: None)

    def test_mailtm_login_verifies_otp_without_1mail_api_key(self):
        self.login_html = """<input name='username'><input type='password'>
        <button data-e2e='login-button' onclick="document.querySelector('#otp').style.display='block'">Log in</button>
        <div id='otp' style='display:none'><input name='code'>
        <button data-e2e='verify-button' onclick="sessionStorage.setItem('otp',document.querySelector('input[name=code]').value);
        document.body.innerHTML='&lt;a data-e2e=nav-profile href=/@fixture_user&gt;Profile&lt;/a&gt;'">Verify</button></div>"""
        account = dict(parse_account("id|fixture@dcpa.net|mailpass|tikpass").__dict__)
        class Mail:
            def baseline(self, control=None):
                return {"old"}
            def wait_code(self, baseline, control, seconds):
                assert baseline == {"old"}
                return "054321"
        with patch("autotik.tiktok.mail_provider", return_value=Mail()):
            result = tiktok.login(self.page, account, dict(DEFAULT_SETTINGS, mail_api_key=""), self.control, lambda _: None)
        self.assertEqual(result["username"], "fixture_user")
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('otp')"), "054321")

    def test_mailtm_otp_without_mail_password_raises_actionable_error(self):
        self.login_html = """<input name='username'><input type='password'>
        <button type='submit' onclick="document.body.innerHTML='&lt;input name=code&gt;'">Log in</button>"""
        account = dict(parse_account("id|fixture@dcpa.net|password").__dict__)
        with self.assertRaisesRegex(NeedsManual, "mật khẩu mail"):
            tiktok.login(self.page, account, dict(DEFAULT_SETTINGS, mail_api_key=""), self.control, lambda _: None)

    def test_verify_identity_custom_div_and_iframe_next_buttons_click_automatically(self):
        for kind in ("role_div", "plain_div", "iframe"):
            with self.subTest(kind=kind):
                reports = []
                if kind == "iframe":
                    self.frame_html = """<div class='verify-card'>
                        <h2>Verify identity</h2>
                        <input placeholder='Enter code' oninput="if(this.value.length===6)btn.removeAttribute('aria-disabled')">
                        <div>Resend code 21s</div>
                        <div id='btn' role='button' aria-disabled='true'
                             onclick="parent.sessionStorage.setItem('otp',document.querySelector('input').value);
                             parent.document.body.innerHTML='<a data-e2e=nav-profile href=/@fixture_user>Profile</a>'">Tiếp</div>
                    </div>"""
                    self.login_html = """<input name='username'><input type='password'>
                    <button type='submit' onclick="document.body.insertAdjacentHTML('beforeend','<iframe src=/fixture_upload_frame style=position:fixed;inset:0;width:100%;height:100%></iframe>')">Log in</button>"""
                else:
                    role_attr = "role='button'" if kind == "role_div" else "class='pc-btn-disabled' style='cursor:pointer'"
                    enable_js = "btn.removeAttribute('aria-disabled')" if kind == "role_div" else "btn.className='pc-btn'"
                    extra_attr = "aria-disabled='true'" if kind == "role_div" else ""
                    self.login_html = f"""<input name='username'><input type='password'>
                    <button type='submit' onclick="modal.hidden=false">Log in</button>
                    <div id='modal' hidden style='position:fixed;inset:0;background:white'>
                        <h2>Verify identity</h2>
                        <p>Verify your identity by entering the code sent to p***6@somoj.com.</p>
                        <input placeholder='Enter code' oninput="if(this.value.length===6){enable_js}">
                        <div>Resend code 21s</div>
                        <div id='btn' {role_attr} {extra_attr}
                             onclick="sessionStorage.setItem('otp',modal.querySelector('input').value);
                             document.body.innerHTML='<a data-e2e=nav-profile href=/@fixture_user>Profile</a>'"><span>Next</span></div>
                    </div>"""
                account = dict(parse_account("id|fixture@somoj.com|mailpass|tikpass").__dict__)
                class Mail:
                    def baseline(inner, control=None):
                        return {"old"}
                    def wait_code(inner, baseline, control, seconds):
                        return "624225"
                with patch("autotik.tiktok.mail_provider", return_value=Mail()):
                    result = tiktok.login(self.page, account, dict(DEFAULT_SETTINGS, mail_api_key=""), self.control, reports.append)
                self.assertEqual(result["username"], "fixture_user")
                self.assertEqual(self.page.evaluate("sessionStorage.getItem('otp')"), "624225")
                self.assertFalse(any("thủ công" in msg for msg in reports))

    def test_otp_resends_up_to_third_attempt_when_first_two_time_out(self):
        from autotik.models import OTPTimeout
        self.login_html = """<input name='username'><input type='password'>
        <button type='submit' onclick="openVerify()">Log in</button>
        <div id='modal' hidden role='dialog'>
            <h2>Verify identity</h2>
            <input placeholder='Enter code'>
            <div id='resend' style='cursor:pointer' onclick="clickedResend()">Resend code 1s</div>
            <div id='next' role='button' onclick="sessionStorage.setItem('otp',modal.querySelector('input').value);
                document.body.innerHTML='<a data-e2e=nav-profile href=/@fixture_user>Profile</a>'">Next</div>
        </div>
        <script>
        sessionStorage.setItem('resends', '0');
        function openVerify(){ modal.hidden = false; setTimeout(()=>{ resend.textContent = 'Resend code'; }, 150); }
        function clickedResend(){
            sessionStorage.setItem('resends', String(Number(sessionStorage.getItem('resends') || 0) + 1));
            resend.textContent = 'Resend code 1s';
            setTimeout(()=>{ resend.textContent = 'Resend code'; }, 150);
        }
        </script>"""
        account = dict(parse_account("id|fixture@somoj.com|mailpass|tikpass").__dict__)
        class Mail:
            reads = 0
            waits = 0
            def baseline(inner, control=None):
                inner.reads += 1
                return {f"b{inner.reads}"}
            def wait_code(inner, baseline, control, seconds):
                inner.waits += 1
                self.assertEqual(baseline, {f"b{inner.waits}"})
                if inner.waits < 3:
                    raise OTPTimeout("timeout")
                return "778899"
        mail = Mail()
        with patch("autotik.tiktok.mail_provider", return_value=mail):
            result = tiktok.login(self.page, account, dict(DEFAULT_SETTINGS, mail_api_key=""), self.control, lambda _: None)
        self.assertEqual(result["username"], "fixture_user")
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('otp')"), "778899")
        self.assertEqual(self.page.evaluate("sessionStorage.getItem('resends')"), "2")
        self.assertEqual(mail.waits, 3)

    def test_otp_auth_error_does_not_click_resend(self):
        self.login_html = """<input name='username'><input type='password'>
        <button type='submit' onclick="modal.hidden=false">Log in</button>
        <div id='modal' hidden role='dialog'>
            <input placeholder='Enter code'>
            <div id='resend' style='cursor:pointer' onclick="window.resends=(window.resends||0)+1">Resend code</div>
        </div>"""
        account = dict(parse_account("id|fixture@somoj.com|mailpass|tikpass").__dict__)
        class Mail:
            def baseline(inner, control=None):
                return set()
            def wait_code(inner, baseline, control, seconds):
                raise NeedsManual("Mail.tm từ chối đăng nhập hộp thư")
        with patch("autotik.tiktok.mail_provider", return_value=Mail()), self.assertRaisesRegex(NeedsManual, "từ chối"):
            tiktok.login(self.page, account, dict(DEFAULT_SETTINGS, mail_api_key=""), self.control, lambda _: None)
        self.assertIsNone(self.page.evaluate("window.resends"))

    def test_studio_session_recovers_after_delayed_login_screen_without_avatar(self):
        self.timeout_patch.stop()
        self.upload_html = """<input type="password"><script>
        setTimeout(()=>document.body.innerHTML=`<input type=file accept="video/mp4">
        <div contenteditable="true"></div><button data-e2e="post_video_button"
        onclick="document.body.innerHTML='Your video has been published'">Post</button>`,11000)
        </script>"""
        submitted = []
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "demo.mp4"
            file.write_bytes(b"fixture")
            tiktok.upload(self.page, [file], "Caption", "video", self.control,
                          lambda _: None, lambda: submitted.append(True))
        self.assertEqual(submitted, [True])

    def test_studio_login_blocks_file_input_even_with_session_cookie(self):
        self.context.add_cookies([dict(name="sessionid", value="stale", url="https://www.tiktok.com")])
        self.upload_html = '<input type="password"><input type="file" accept="video/mp4">'
        with self.assertRaisesRegex(NeedsManual, "yêu cầu đăng nhập"):
            tiktok.upload(self.page, [Path("demo.mp4")], "", "video", self.control,
                          lambda _: None, lambda: self.fail("submitted"))
        self.assertEqual(self.page.locator("input[type=file]").evaluate("el=>el.files.length"), 0)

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

    def test_photo_upload_switches_from_video_tab_when_needed(self):
        self.upload_html = """<input type='file' accept='video/mp4'>
        <button onclick="document.body.innerHTML=`<input type='file' accept='image/*' multiple>
        <div contenteditable='true' role='textbox'></div>
        <button onclick=&quot;document.body.insertAdjacentHTML('beforeend','<p>Bài đăng của bạn đã được đăng</p>')&quot;>Đăng</button>`">Tải ảnh lên</button>"""
        with tempfile.TemporaryDirectory() as directory:
            files = [Path(directory) / name for name in ("1.jpg", "2.webp", "3.png")]
            for file in files:
                file.write_bytes(b"local fixture")
            tiktok.upload(self.page, files, "Bo anh #vn", "photo", self.control, lambda text: None, lambda: None)
            self.assertEqual(self.page.locator("input[type=file]").evaluate("e=>e.files.length"), 3)

    def test_login_without_form_falls_back_to_profile_for_logged_in_session(self):
        self.login_html = "<html><body><div>Redirecting feed without password form</div></body></html>"
        self.profile_html = "<a data-e2e='nav-profile' href='/@already_signed_in'>Profile</a>"
        logs = []
        account = dict(parse_account("id|fixture@1mailapi.com|pass").__dict__)
        result = tiktok.login(self.page, account, DEFAULT_SETTINGS, self.control, logs.append)
        self.assertEqual(result["username"], "already_signed_in")
        self.assertTrue(any("/profile" in entry for entry in logs))

        self.profile_html = "<html><body><input type='password'><button>Log in</button></body></html>"
        with self.assertRaises(NeedsManual):
            tiktok.login(self.page, account, DEFAULT_SETTINGS, self.control, lambda _: None)

    def test_account_info_extracts_private_and_public_status(self):
        self.profile_html = """<html><body>
        <a data-e2e='nav-profile' href='/@priv_user'>Profile</a>
        <script id='__UNIVERSAL_DATA_FOR_REHYDRATION__' type='application/json'>
        {"__DEFAULT_SCOPE__":{"webapp.user-detail":{"userInfo":{"user":{"id":"7000000000000000000","uniqueId":"priv_user","nickname":"Priv","secret":true},"stats":{"followerCount":12,"followingCount":3,"heartCount":45}}}}}
        </script></body></html>"""
        self.page.goto("https://www.tiktok.com/@priv_user")
        info = tiktok.account_info(self.page, self.control)
        self.assertTrue(info["is_private"])
        self.assertEqual(info["followers"], 12)

        self.profile_html = """<html><body>
        <script id='__UNIVERSAL_DATA_FOR_REHYDRATION__' type='application/json'>
        {"__DEFAULT_SCOPE__":{"webapp.user-detail":{"userInfo":{"user":{"id":"7000000000000000001","uniqueId":"pub_user","nickname":"Pub","privateAccount":false},"stats":{"followerCount":5}}}}}
        </script></body></html>"""
        self.page.goto("https://www.tiktok.com/@pub_user")
        info = tiktok.account_info(self.page, self.control)
        self.assertFalse(info["is_private"])

    def test_ensure_public_account_waits_for_slow_private_toggle_and_turns_it_off(self):
        self.timeout_patch.stop()
        self.setting_html = """<html><body>
        <section><h2>Quản lý tài khoản</h2><div><span>Xóa tài khoản</span><button>Xóa</button></div></section>
        <section id='privacy'><h2>Quyền riêng tư</h2><div id='slot'>Đang tải cài đặt...</div></section>
        <div id='confirmModal' role='dialog' hidden>
            <p>Chuyển sang tài khoản công khai?</p>
            <button onclick="window.cancelled=true">Hủy</button>
            <button onclick="document.getElementById('privToggle').setAttribute('aria-checked','false');confirmModal.hidden=true;window.confirmed=true;">Xác nhận</button>
        </div>
        <script>
        setTimeout(() => {
            document.getElementById('slot').innerHTML = `
              <div class='setting-row'>
                <span>Tài khoản riêng tư</span>
                <div id='privToggle' role='switch' aria-checked='true' style='width:44px;height:24px;display:inline-block'
                     onclick="document.getElementById('confirmModal').hidden=false"></div>
              </div>`;
        }, 500);
        </script></body></html>"""
        logs = []
        with patch("autotik.tiktok.wait_for", side_effect=lambda page, fn, control, seconds=30:
                   self.real_wait(page, fn, control, min(seconds, 5))):
            result = tiktok.ensure_public_account(self.page, self.control, logs.append)
        self.assertFalse(result)
        self.assertTrue(self.page.evaluate("window.confirmed"))
        self.assertFalse(bool(self.page.evaluate("window.cancelled")))
        self.assertEqual(self.page.locator("#privToggle").get_attribute("aria-checked"), "false")

    def test_ensure_public_account_skips_click_when_already_public(self):
        self.setting_html = """<html><body>
        <div class='row'>
            <span>Private account</span>
            <input id='privCheck' type='checkbox' onchange="window.clicked=true">
        </div></body></html>"""
        result = tiktok.ensure_public_account(self.page, self.control, lambda _: None)
        self.assertFalse(result)
        self.assertIsNone(self.page.evaluate("window.clicked"))


if __name__ == "__main__":
    unittest.main()
