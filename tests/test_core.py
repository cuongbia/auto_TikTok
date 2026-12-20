import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, MagicMock

from autotik.engine import Control, Engine, resources_for, rotate_proxy
from autotik.gpm import GPM
from autotik.mail import Hotmail, MailTM, WebMail, mail_configured, mail_provider
from autotik.media import reserve_media, build_caption
from autotik.models import AppError, Cancelled, DEFAULT_SETTINGS, NeedsManual, parse_account, parse_proxy, provider_for_email
from autotik.store import Store


class Response:
    def __init__(self, data, status=200, text=""):
        self.data, self.status_code, self.text = data, status, text

    def json(self):
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError()


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError("Unexpected request")
        return self.responses.pop(0)

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)


class FastControl:
    def __init__(self):
        self.waits = []

    def check(self):
        pass

    def wait(self, seconds):
        self.waits.append(seconds)


class ParsingTests(unittest.TestCase):
    def test_webmail_login_is_second_field(self):
        for domain in ("1mailapi.com", "hncmail.com", "hncmail.shop"):
            with self.subTest(domain=domain):
                c = parse_account(f"display_id|user@{domain}|tik_password")
                self.assertEqual((c.account_id, c.email, c.password, c.provider),
                                 ("display_id", f"user@{domain}", "tik_password", "webmail"))

    def test_mailtm_domains_and_four_fields(self):
        for domain in ("dcpa.net", "bugfoo.com", "example.com"):
            with self.subTest(domain=domain):
                self.assertEqual(provider_for_email(f"user@{domain}"), "mailtm")
                c = parse_account(f"display_id|user@{domain}|mail_password|tik_password")
                self.assertEqual((c.email, c.mail_password, c.password, c.provider),
                                 (f"user@{domain}", "mail_password", "tik_password", "mailtm"))

    def test_hotmail_passwords_are_distinct(self):
        c = parse_account("display_id|user@hotmail.com|mail_password|tik_password")
        self.assertEqual((c.email, c.mail_password, c.password, c.provider),
                         ("user@hotmail.com", "mail_password", "tik_password", "hotmail"))

    def test_reject_id_as_email(self):
        with self.assertRaises(AppError):
            parse_account("one|username_only|pass")

    def test_bad_accounts(self):
        for text in ("", "id|a@example.com|", "id|a@example.com|x|y|z"):
            with self.subTest(text=text), self.assertRaises(AppError):
                parse_account(text)

    def test_proxy_split_and_endpoint_identity(self):
        a = parse_proxy("HOST.example:8080:one:pass|https://rotate.example/reset?key=x")
        b = parse_proxy("host.example:8080:two:other|https://rotate.example/reset?key=y")
        self.assertEqual(a.raw, "host.example:8080:one:pass")
        self.assertEqual(a.endpoint, b.endpoint)
        self.assertNotEqual(a.locks[0], b.locks[0])
        self.assertNotIn("https", a.raw)
        self.assertNotIn("key=x", a.locks[1])

    def test_proxy_password_can_contain_colon(self):
        self.assertEqual(parse_proxy("1.2.3.4:80:user:pass:part").raw, "1.2.3.4:80:user:pass:part")

    def test_invalid_proxy(self):
        for text in ("1.2.3.4:0:a:b", "1.2.3.4:65536:a:b", "x:port", "x:80:a", "x:80|file:///x"):
            with self.subTest(text=text), self.assertRaises(AppError):
                parse_proxy(text)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "test.db"
        self.store = Store(self.path)
        self.store.import_accounts([parse_account("id|mail@example.com|secret_tiktok")])
        self.account = self.store.accounts()[0]

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_encryption_persistence(self):
        self.store.save_settings({"mail_api_key": "secret_key_example", "threads": 7})
        self.store.update(self.account["key"], proxy="1.2.3.4:80:user:sample_password_81X|https://rotate.example/?secret=sample_rotate_93X")
        self.store.db.execute("PRAGMA wal_checkpoint(FULL)")
        raw = self.path.read_bytes()
        for secret in (b"secret_tiktok", b"secret_key_example", b"sample_password_81X", b"sample_rotate_93X"):
            self.assertFalse(secret in raw, "A test secret was found unencrypted in the database")
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.settings()["threads"], 7)
        self.assertEqual(self.store.settings()["mail_api_key"], "secret_key_example")
        self.assertEqual(self.store.accounts()[0]["password"], "secret_tiktok")

    def test_import_update_preserves_profile(self):
        self.store.update(self.account["key"], profile_id="p1", profile_name="name")
        self.store.import_accounts([parse_account("newid|mail@example.com|newpass")])
        a = self.store.accounts()[0]
        self.assertEqual((a["profile_id"], a["account_id"], a["password"]), ("p1", "newid", "newpass"))

    def test_duplicate_input_atomic(self):
        with self.assertRaises(AppError):
            self.store.import_accounts([parse_account("a|x@example.com|p"), parse_account("b|X@example.com|p")])
        self.assertEqual(len(self.store.accounts()), 1)

    def test_one_profile_per_account(self):
        self.store.import_accounts([parse_account("b|b@example.com|p")])
        self.store.update(self.account["key"], profile_id="p1")
        with self.assertRaises(AppError):
            self.store.update(self.store.accounts()[1]["key"], profile_id="p1")

    def test_proxy_lock_different_credentials(self):
        a = dict(self.account, profile_id="p1", proxy="1.2.3.4:80:a:b|https://rotate.example/a")
        b = dict(self.account, profile_id="p2", proxy="1.2.3.4:80:c:d|https://rotate.example/b")
        self.assertTrue(self.store.acquire(resources_for(a), "one"))
        self.assertTrue(self.store.acquire(resources_for(b), "two"))
        self.store.release("one")
        self.store.release("two")
        self.assertTrue(self.store.acquire(resources_for(b), "two"))

    def test_shared_rotation_url_is_locked(self):
        a = dict(self.account, profile_id="p1", proxy="1.2.3.4:80:a:b|https://rotate.example/a")
        b = dict(self.account, profile_id="p2", proxy="5.6.7.8:80:a:b|https://rotate.example/a")
        self.assertTrue(self.store.acquire(resources_for(a), "one"))
        self.assertFalse(self.store.acquire(resources_for(b), "two"))

    def test_crash_does_not_release_unknown_browser(self):
        self.store.acquire(["profile:p1", "proxy:x:80"], "job1")
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(len(self.store.leases()), 2)

    def test_content_hash_avoids_same_content_under_new_name(self):
        root = Path(self.temp.name)
        (root / "a.mp4").write_bytes(b"video_content")
        (root / "renamed.mp4").write_bytes(b"video_content")
        settings = dict(DEFAULT_SETTINGS, media_dir=str(root))
        files, caption = reserve_media(self.store, self.account, settings, "job1")
        self.store.media_state("job1", "submitted")
        with self.assertRaises(AppError):
            reserve_media(self.store, self.account, settings, "job2")
        self.assertEqual(len(files), 1)

    def test_shared_media_switch(self):
        self.assertTrue(self.store.claim_media("digest", "account1", "job1", "a", "", True))
        self.assertFalse(self.store.claim_media("digest", "account2", "job2", "a", "", False))
        self.assertTrue(self.store.claim_media("digest", "account2", "job2", "a", "", True))

    def test_unconfirmed_submit_survives_cleanup(self):
        self.store.claim_media("a", self.account["key"], "job", "a", "caption", True)
        self.store.media_state("job", "submitted")
        self.store.release_unsubmitted("job")
        self.assertEqual(self.store.media_history()[0]["state"], "submitted")

    def test_reservation_released_before_submit(self):
        self.store.claim_media("a", self.account["key"], "job", "a", "caption", True)
        self.store.release_unsubmitted("job")
        self.assertEqual(self.store.media_history(), [])

    def test_photo_random_min_max_range_and_separate_photo_dir(self):
        photo_dir = Path(self.temp.name) / "photos"
        photo_dir.mkdir()
        for i in range(4):
            (photo_dir / f"p{i}.jpg").write_bytes(f"photo-{i}".encode())
        settings = dict(DEFAULT_SETTINGS, media_dir=str(self.temp.name), photo_dir=str(photo_dir),
                        media_kind="photo", photo_min=2, photo_max=4)
        with patch("autotik.media.random.randint", return_value=3):
            files, _ = reserve_media(self.store, self.account, settings, "job_p1")
        self.assertEqual(len(files), 3)
        self.assertTrue(all(f.parent == photo_dir for f in files))
        self.store.release_unsubmitted("job_p1")
        # If target rolls above available count (4) but >= min (3), still succeeds with 4 photos.
        with patch("autotik.media.random.randint", return_value=6):
            files, _ = reserve_media(self.store, self.account, dict(settings, photo_min=3, photo_max=6), "job_p2")
        self.assertEqual(len(files), 4)
        self.store.release_unsubmitted("job_p2")
        with self.assertRaises(AppError):
            reserve_media(self.store, self.account, dict(settings, photo_min=5, photo_max=3), "job_p3")
        with self.assertRaises(AppError):
            reserve_media(self.store, self.account, dict(settings, photo_min=5, photo_max=6), "job_p4")


class GPMTests(unittest.TestCase):
    def settings(self, mode):
        return dict(DEFAULT_SETTINGS, gpm_mode=mode)

    def test_update_never_sends_rotate_link(self):
        for mode in ("legacy", "global"):
            with self.subTest(mode=mode):
                http = Session([Response({"success": True})])
                GPM(self.settings(mode), http).update("p", proxy="1.2.3.4:80:u:p|https://rotate.example/token")
                self.assertEqual(http.calls[0][2]["json"], {"raw_proxy": "1.2.3.4:80:u:p"})
                self.assertNotIn("rotate", json.dumps(http.calls))

    def test_global_start_normalizes_cdp_and_parameters(self):
        http = Session([Response({"success": True, "data": {"remote_debugging_port": 12345}})])
        gpm = GPM(self.settings("global"), http)
        self.assertEqual(gpm.start("p"), "http://127.0.0.1:12345")
        self.assertIn("window_pos", http.calls[0][2]["params"])
        self.assertNotIn("win_pos", http.calls[0][2]["params"])
        self.assertEqual(http.calls[0][2]["params"]["addition_args"], "--force-device-scale-factor=0.7")
        self.assertEqual(http.calls[0][2]["params"]["window_scale"], 0.7)

    def test_legacy_window_parameters_are_preserved(self):
        http = Session([Response({"success": True, "data": {"remote_debugging_address": "127.0.0.1:12345"}})])
        from autotik.window import placement
        GPM(self.settings("legacy"), http).start("p", slot=placement(4, 5, (0, 0, 1920, 1040)))
        self.assertEqual(http.calls[0][2]["params"], {
            "win_pos": "900,720", "win_size": "900,720", "win_scale": 0.7})

    def test_twenty_profile_launch(self):
        from autotik.window import placement
        http = Session([Response({"success": True, "data": {"remote_debugging_port": 12345}})])
        GPM(self.settings("global"), http).start("p", placement(19, 20, (0, 0, 1920, 1040)))
        params = http.calls[0][2]["params"]
        self.assertEqual(params["window_scale"], 0.36)
        self.assertEqual(params["addition_args"], "--force-device-scale-factor=0.36")
        self.assertEqual(params["window_pos"], "4267,2167")

    def test_global_close_uses_stop(self):
        http = Session([Response({"success": True})])
        GPM(self.settings("global"), http).close("p")
        self.assertTrue(http.calls[0][1].endswith("/api/v1/profiles/stop/p"))

    def test_legacy_close(self):
        http = Session([Response({"success": True})])
        GPM(self.settings("legacy"), http).close("p")
        self.assertTrue(http.calls[0][1].endswith("/api/v3/profiles/close/p"))

    def test_detection(self):
        http = Session([Response({"success": False}, 404),
                        Response({"success": True, "data": {"data": []}, "sender": "GPMLoginGlobal"})])
        self.assertEqual(GPM(self.settings("auto"), http).detect(), "global")

    def test_global_pagination(self):
        http = Session([Response({"success": True, "data": {"data": [{"id": "a"}], "last_page": 2}}),
                        Response({"success": True, "data": {"data": [{"id": "b"}], "last_page": 2}})])
        self.assertEqual([p["id"] for p in GPM(self.settings("global"), http).profiles()], ["a", "b"])

    def test_duplicate_pagination_rejected(self):
        http = Session([Response({"success": True, "data": {"data": [{"id": "a"}], "last_page": 2}}),
                        Response({"success": True, "data": {"data": [{"id": "a"}], "last_page": 2}})])
        with self.assertRaises(AppError):
            GPM(self.settings("global"), http).profiles()

    def test_failed_write_is_not_retried(self):
        http = Session([Response({"success": False}, 500)])
        with self.assertRaises(AppError):
            GPM(self.settings("legacy"), http).update("p", name="new")
        self.assertEqual(len(http.calls), 1)

    def test_proxy_mismatch_stops_execution(self):
        http = Session([Response({"success": True, "data": {"raw_proxy": "5.6.7.8:80:u:p"}})])
        with self.assertRaises(AppError):
            GPM(self.settings("legacy"), http).verify_proxy("p", "1.2.3.4:80:u:p")

    def test_close_waits_for_cdp_shutdown(self):
        http = Session([Response({"success": True})])
        gpm = GPM(self.settings("legacy"), http)
        with patch.object(gpm, "cdp_state", side_effect=["open", "closed"]):
            gpm.close("p", "http://127.0.0.1:12345")
        self.assertEqual(len(http.calls), 1)

    def test_close_already_closed_profile_does_not_repeat_stop(self):
        http = Session([])
        gpm = GPM(self.settings("global"), http)
        with patch.object(gpm, "cdp_state", return_value="closed"):
            gpm.close("p", "http://127.0.0.1:12345")
        self.assertEqual(http.calls, [])

    def test_rejected_stop_succeeds_only_when_browser_is_confirmed_closed(self):
        for state in ("closed", "unknown", "open"):
            http = Session([Response({"success": False})])
            gpm = GPM(self.settings("global"), http)
            with patch.object(gpm, "cdp_state", side_effect=["open", state]):
                if state == "closed":
                    gpm.close("p", "http://127.0.0.1:12345")
                else:
                    with self.assertRaises(AppError):
                        gpm.close("p", "http://127.0.0.1:12345")

    def test_windows_refusal_hidden_in_request_message_is_confirmed_by_tcp(self):
        import requests
        http = MagicMock()
        http.get.side_effect = requests.ConnectionError("localized connection failure")
        gpm = GPM(self.settings("global"), http)
        with patch("autotik.gpm.socket.create_connection", side_effect=ConnectionRefusedError()):
            self.assertEqual(gpm.cdp_state("http://127.0.0.1:12345"), "closed")
        with patch("autotik.gpm.socket.create_connection", side_effect=TimeoutError()):
            self.assertEqual(gpm.cdp_state("http://127.0.0.1:12345"), "unknown")

    def test_uncertain_close_keeps_error(self):
        import requests
        http = Session([Response({"success": True})])
        http.get = MagicMock(side_effect=requests.Timeout())
        with self.assertRaises(AppError):
            GPM(self.settings("legacy"), http).close("p", "http://127.0.0.1:12345")


class MailTests(unittest.TestCase):
    def test_missing_mail_key_has_actionable_message_for_each_provider(self):
        for provider in ("webmail", "hotmail"):
            with self.assertRaisesRegex(NeedsManual, "API key"):
                mail_provider({"provider": provider}, dict(DEFAULT_SETTINGS, mail_api_key="  "))

    def setUp(self):
        self.rate = patch("autotik.mail.rate_limit")
        self.mailtm_rate = patch("autotik.mail.mailtm_rate_limit")
        self.rate.start()
        self.mailtm_rate.start()

    def tearDown(self):
        self.mailtm_rate.stop()
        self.rate.stop()

    def test_hotmail_post_password_is_mail_password(self):
        account = dict(parse_account("id|x@hotmail.com|mailpass|tikpass").__dict__)
        provider = mail_provider(account, dict(DEFAULT_SETTINGS, mail_api_key="api-key"))
        http = Session([Response({"email": "x@hotmail.com", "messages": [], "code": "oldcode"})])
        provider.http = http
        self.assertEqual(provider.baseline(), set())
        method, url, kwargs = http.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(kwargs["data"], {"email": "x@hotmail.com", "password": "mailpass"})
        self.assertNotIn("tikpass", json.dumps(http.calls))

    def test_hotmail_ignores_old_code_and_non_tiktok(self):
        old = {"time": "old", "from_name": "TikTok", "subject": "Old", "codes": ["111111"]}
        unrelated = {"time": "new", "from_name": "Other", "codes": ["222222"]}
        fresh = {"time": "new", "from_name": "TikTok", "codes": ["000123"]}
        http = Session([Response({"email": "x@hotmail.com", "code": "111111", "messages": [old]}),
                        Response({"email": "x@hotmail.com", "code": "222222", "messages": [unrelated, old]}),
                        Response({"email": "x@hotmail.com", "code": "000123", "messages": [fresh, old]})])
        provider = Hotmail("x@hotmail.com", "mailpass", "key", http)
        baseline = provider.baseline()
        control = FastControl()
        self.assertEqual(provider.wait_code(baseline, control), "000123")
        self.assertEqual(control.waits, [5])

    def test_hotmail_wrong_mail_rejected(self):
        provider = Hotmail("x@hotmail.com", "p", "k", Session([Response({"email": "someone@hotmail.com", "messages": []})]))
        with self.assertRaises(AppError):
            provider.baseline()

    def test_hotmail_errors_hide_secret(self):
        for status in (401, 404, 429):
            provider = Hotmail("x@hotmail.com", "secret-password", "secret-key", Session([Response({}, status)]))
            with self.subTest(status=status), self.assertRaises(AppError) as caught:
                provider.baseline()
            self.assertNotIn("secret", str(caught.exception))

    def test_webmail_new_id_and_detail(self):
        http = Session([Response([{"id": 1, "subject": "TikTok 111111"}]),
                        Response([{"id": 1, "subject": "TikTok 111111"}, {"id": 2, "subject": "TikTok code"}]),
                        Response({"body": "Your TikTok 6-digit code is 000456"})])
        provider = WebMail("x@1mailapi.com", "key", http)
        self.assertEqual(provider.wait_code(provider.baseline(), FastControl()), "000456")

    def test_mailtm_provider_needs_no_1mail_api_key_and_resolves_old_db_provider(self):
        account = {"email": "user@dcpa.net", "mail_password": "mailpass", "provider": "hotmail"}
        self.assertTrue(mail_configured(account, dict(DEFAULT_SETTINGS, mail_api_key="")))
        provider = mail_provider(account, dict(DEFAULT_SETTINGS, mail_api_key=""))
        self.assertIsInstance(provider, MailTM)
        with self.assertRaisesRegex(NeedsManual, "mật khẩu mail"):
            mail_provider({"email": "user@dcpa.net", "mail_password": "", "provider": "mailtm"}, DEFAULT_SETTINGS)

    def test_mailtm_token_hydra_baseline_detail_and_html_strip(self):
        http = Session([
            Response({"id": "acc1", "token": "jwt-token-1"}),
            Response({"hydra:member": [{"id": "m1", "from": {"name": "TikTok", "address": "no-reply@tiktok.com"}, "subject": "111111 is your code"}]}),
            Response({"hydra:member": [
                {"id": "m2", "from": {"name": "Other", "address": "news@other.com"}, "subject": "Welcome"},
                {"id": "m1", "from": {"name": "TikTok", "address": "no-reply@tiktok.com"}, "subject": "111111 is your code"},
            ]}),
            Response({"id": "m2", "from": {"name": "Other", "address": "news@other.com"}, "subject": "Welcome", "text": "Code 222222"}),
            Response({"hydra:member": [
                {"id": "m3", "from": {"name": "TikTok", "address": "register@account.tiktok.com"}, "subject": "Verification code", "intro": "Use this code"},
                {"id": "m2", "from": {"name": "Other", "address": "news@other.com"}, "subject": "Welcome"},
                {"id": "m1", "from": {"name": "TikTok", "address": "no-reply@tiktok.com"}, "subject": "111111 is your code"},
            ]}),
            Response({
                "id": "m3",
                "from": {"name": "TikTok", "address": "register@account.tiktok.com"},
                "subject": "Verification code",
                "text": "",
                "html": ["<style>.c{color:#123456;}</style><div data-id='999999'>Your TikTok code is <b>004321</b></div>"],
            }),
        ])
        provider = MailTM("user@dcpa.net", "mail-secret", http)
        baseline = provider.baseline()
        control = FastControl()
        self.assertEqual(provider.wait_code(baseline, control), "004321")
        self.assertEqual(http.calls[0][0], "POST")
        self.assertEqual(http.calls[0][1], "https://api.mail.tm/token")
        self.assertEqual(http.calls[0][2]["json"], {"address": "user@dcpa.net", "password": "mail-secret"})
        self.assertEqual(http.calls[1][2]["headers"]["Authorization"], "Bearer jwt-token-1")
        self.assertEqual(control.waits, [3])

    def test_mailtm_refreshes_expired_token_and_hides_secret_on_error(self):
        http = Session([
            Response({"id": "acc1", "token": "jwt-old"}),
            Response({}, 401),
            Response({"id": "acc1", "token": "jwt-fresh"}),
            Response([{"id": "m9", "from": {"name": "TikTok"}, "subject": "012345 is your 6-digit code"}]),
        ])
        provider = MailTM("user@dcpa.net", "secret-mail-pass", http)
        self.assertEqual(provider.baseline(), {"m9"})
        self.assertEqual(http.calls[-1][2]["headers"]["Authorization"], "Bearer jwt-fresh")
        for status in (401, 429):
            bad = MailTM("user@dcpa.net", "secret-mail-pass", Session([Response({}, status)]))
            with self.subTest(status=status), self.assertRaises(AppError) as caught:
                bad.baseline()
            self.assertNotIn("secret-mail-pass", str(caught.exception))


class RotationTests(unittest.TestCase):
    def test_request_only_rotate_url(self):
        http = Session([Response({"success": True})])
        rotate_proxy(parse_proxy("1.2.3.4:80:u:secret|https://rotate.example/token"), http)
        self.assertEqual(http.calls[0][1], "https://rotate.example/token")
        self.assertNotIn("secret", json.dumps(http.calls))

    def test_rotation_string_zero_is_not_an_error(self):
        for value in ("0", "false", 0, None):
            rotate_proxy(parse_proxy("x:80|https://rotate.example"),
                         Session([Response({"success": True, "error": value})]))

    def test_rotation_failure_and_missing_link(self):
        for data in ({"success": False}, {"status": "error"}, {"error": "failed"}):
            with self.subTest(data=data), self.assertRaises(AppError):
                rotate_proxy(parse_proxy("x:80|https://rotate.example"), Session([Response(data)]))
        with self.assertRaises(AppError):
            rotate_proxy(parse_proxy("x:80"))

    def test_stop_interrupts_stabilization_wait(self):
        control = Control()
        control.stopped.set()
        start = time.monotonic()
        with self.assertRaises(Cancelled):
            control.wait(10)
        self.assertLess(time.monotonic() - start, 0.5)

    def test_manual_caption_not_rewritten(self):
        settings = dict(DEFAULT_SETTINGS, caption="  Giữ nguyên {id}  ", hashtags="test #test #vn")
        self.assertEqual(build_caption({"account_id": "one"}, [Path("a.mp4")], settings), "Giữ nguyên one #test #vn")

    def test_caption_and_hashtag_toggles(self):
        base = dict(DEFAULT_SETTINGS, caption_mode="templates", captions="", caption="Hello", hashtags="a #b")
        self.assertEqual(build_caption({"account_id": "one"}, [Path("a.mp4")],
                                       dict(base, caption_enabled=False, hashtags_enabled=True)), "#a #b")
        self.assertEqual(build_caption({"account_id": "one"}, [Path("a.mp4")],
                                       dict(base, caption_mode="manual", caption_enabled=True, hashtags_enabled=False)), "Hello")
        self.assertEqual(build_caption({"account_id": "one"}, [Path("a.mp4")],
                                       dict(base, caption_enabled=False, hashtags_enabled=False)), "")


class SchedulerTests(unittest.TestCase):
    def test_same_endpoint_serial_other_endpoint_parallel(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root) / "test.db")
            accounts = []
            for i, host in enumerate(("one", "one", "two")):
                store.import_accounts([parse_account(f"{i}|{i}@example.com|p")])
                a = store.accounts()[-1]
                store.update(a["key"], profile_id=f"p{i}", proxy=f"{host}:80:u:p|https://rotate.example/{host}")
                accounts.append(store.account(a["key"]))
            guard = threading.Lock()
            active, maximum, overlap_errors = set(), [0], []
            class TestEngine(Engine):
                def _worker(self, account, job, mode, slot):
                    host = parse_proxy(account["proxy"]).endpoint
                    with guard:
                        if host in active:
                            overlap_errors.append(host)
                        active.add(host)
                        maximum[0] = max(maximum[0], len(active))
                    time.sleep(0.08)
                    with guard:
                        active.remove(host)
                    self.store.release(job)
            finished = threading.Event()
            engine = TestEngine(store, dict(DEFAULT_SETTINGS, threads=3), lambda *args: None, finished.set)
            engine.start(accounts, "interact")
            self.assertTrue(finished.wait(5))
            engine.thread.join()
            self.assertEqual(overlap_errors, [])
            self.assertEqual(maximum[0], 2)
            self.assertEqual(store.leases(), [])
            store.close()


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "worker.db")
        self.store.import_accounts([parse_account("id|x@example.com|p")])
        key = self.store.accounts()[0]["key"]
        self.store.update(key, profile_id="profile1", proxy="one:80:u:p|https://rotate.example/one")
        self.account = self.store.account(key)
        self.job = self.store.new_job(key, "full")
        self.store.acquire(resources_for(self.account), self.job)
        self.order = []
        self.engine = Engine(self.store, DEFAULT_SETTINGS, lambda *args: None, lambda: None)
        self.engine.control.wait = lambda seconds: self.order.append(("wait", seconds))
        self.gpm = MagicMock()
        self.gpm.detect.return_value = "legacy"
        self.gpm.verify_proxy.side_effect = lambda *args: self.order.append("verify")
        self.gpm.start.side_effect = lambda *args: self.order.append("open") or "http://127.0.0.1:12345"
        self.gpm.close.side_effect = lambda *args, **kwargs: self.order.append("close")
        self.page = MagicMock()
        context = MagicMock()
        context.new_page.return_value = self.page
        context.pages = [self.page]
        browser = MagicMock()
        browser.contexts = [context]
        self.playwright = MagicMock()
        self.playwright.__enter__.return_value.chromium.connect_over_cdp.return_value = browser
        self.patches = [
            patch("autotik.engine.GPM", return_value=self.gpm),
            patch("autotik.engine.sync_playwright", return_value=self.playwright),
            patch("autotik.browser.browser_socket", side_effect=lambda endpoint: endpoint),
            patch("autotik.engine.rotate_proxy", side_effect=lambda *args: self.order.append("rotate")),
            patch("autotik.engine.tiktok.login", side_effect=lambda *args: self.order.append("login")),
            patch("autotik.engine.tiktok.require_login"),
            patch("autotik.engine.tiktok.ensure_public_account", return_value=False),
            patch("autotik.engine.tiktok.interact", side_effect=lambda *args, **kwargs: self.order.append("interact")),
            patch("autotik.engine.tiktok.account_info", return_value={"username": "fixture"}),
            patch("autotik.engine.reserve_media", return_value=([Path("fixture.mp4")], "caption")),
            patch("autotik.engine.tiktok.upload", side_effect=lambda *args: (self.order.append("upload"), args[-1]())),
            patch("autotik.engine.tiktok.finish_upload", side_effect=lambda *args: self.order.append("settle")),
            patch("autotik.lifecycle.close_cdp_browser"),
            patch("autotik.lifecycle.time.sleep"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.store.close()
        self.temp.cleanup()

    def test_rotation_stabilization_precedes_open_and_actions(self):
        self.engine._worker(self.account, self.job, "full", 0)
        self.assertEqual(self.order[:2], ["verify", "rotate"])
        self.assertEqual(self.order[2][0], "wait")
        self.assertTrue(5 <= self.order[2][1] <= 10)
        self.assertEqual(self.order[3:], ["open", "interact", "upload", "settle", "close"])
        self.assertNotIn("login", self.order)
        self.assertEqual(self.store.leases(), [])
        self.assertIsNone(self.store.session("profile1"))

    def test_rotation_failure_warns_but_uses_verified_proxy(self):
        with patch("autotik.engine.rotate_proxy", side_effect=AppError("Rotation failed")):
            self.engine._worker(self.account, self.job, "full", 0)
        self.gpm.start.assert_called_once()
        self.gpm.close.assert_called_once()
        self.assertIn("upload", self.order)
        self.assertEqual(self.store.errors()[0]["mode"], "rotate")
        self.assertEqual(self.store.leases(), [])

    def test_unverified_proxy_still_blocks_launch(self):
        self.gpm.verify_proxy.side_effect = AppError("Wrong proxy")
        self.engine._worker(self.account, self.job, "full", 0)
        self.gpm.start.assert_not_called()
        self.assertEqual(self.store.leases(), [])

    def test_manual_profile_keeps_proxy_locked(self):
        self.engine._worker(self.account, self.job, "manual", 0)
        self.gpm.close.assert_not_called()
        self.assertTrue(self.store.leases())
        self.assertEqual(self.store.session("profile1"), "http://127.0.0.1:12345")
        self.assertNotIn("rotate", self.order)
        self.page.goto.assert_called_once()

    def test_login_reuses_session_already_opened_by_this_app(self):
        self.store.save_session("profile1", "http://127.0.0.1:12345")
        self.gpm.cdp_state.return_value = "open"
        self.engine._worker(self.account, self.job, "login", 0)
        self.gpm.start.assert_not_called()
        self.gpm.close.assert_called_once()
        self.assertEqual(self.store.leases(), [])

    def test_action_closes_existing_owned_browser_before_rotation(self):
        self.store.save_session("profile1", "http://127.0.0.1:12345")
        self.gpm.cdp_state.return_value = "open"
        self.engine._worker(self.account, self.job, "full", 0)
        self.assertEqual(self.order[:3], ["verify", "close", "rotate"])
        self.gpm.start.assert_called_once()
        self.assertEqual(self.gpm.close.call_count, 2)

    def test_failed_close_does_not_release_proxy(self):
        self.gpm.close.side_effect = AppError("Still running")
        self.engine._worker(self.account, self.job, "login", 0)
        self.assertTrue(self.store.leases())
        self.assertIsNotNone(self.store.session("profile1"))

    def test_automatic_challenge_closes_profile_and_releases_proxy(self):
        with patch("autotik.engine.tiktok.login", side_effect=NeedsManual("CAPTCHA")):
            self.engine._worker(self.account, self.job, "login", 0)
        self.gpm.close.assert_called_once()
        self.assertEqual(self.store.leases(), [])
        self.assertIsNone(self.store.session("profile1"))
        self.assertEqual(self.store.db.execute("SELECT state FROM jobs WHERE id=?", (self.job,)).fetchone()[0], "needs_manual")

    def test_preparation_exception_cannot_leak_worker_lease(self):
        with patch.object(self.engine, "_worker_run", side_effect=AppError("Before browser setup")):
            self.engine._worker(self.account, self.job, "login", 0)
        self.assertEqual(self.store.leases(), [])
        self.assertEqual(self.engine.active_accounts(), set())

    def test_preflight_failure_closes_an_existing_owned_browser_before_unlocking(self):
        self.store.save_session("profile1", "http://127.0.0.1:12345")
        self.gpm.verify_proxy.side_effect = AppError("Proxy verification failed")
        self.engine._worker(self.account, self.job, "full", 0)
        self.gpm.close.assert_called_once()
        self.assertEqual(self.store.leases(), [])
        self.assertIsNone(self.store.session("profile1"))

    def test_gpm_close_failure_uses_cdp_fallback_and_releases_proxy(self):
        self.gpm.close.side_effect = AppError("GPM API rejected stop")
        self.gpm.cdp_state.return_value = "closed"
        self.engine._worker(self.account, self.job, "login", 0)
        self.assertEqual(self.store.leases(), [])
        self.assertIsNone(self.store.session("profile1"))

    def test_update_with_pending_shutdown_remains_resumable(self):
        from autotik.models import UpdateCheckpoint
        self.gpm.close.side_effect = AppError("Not stopped yet")
        self.gpm.cdp_state.return_value = "open"
        with patch("autotik.engine.tiktok.login", side_effect=UpdateCheckpoint("checkpoint")):
            self.engine._worker(self.account, self.job, "login", 0)
        self.assertEqual(self.store.db.execute("SELECT state FROM jobs WHERE id=?", (self.job,)).fetchone()[0], "update_close_wait")
        self.assertIn(self.job, [r["id"] for r in self.store.resume_jobs("")])

    def test_upload_completes_when_post_upload_info_hits_browser_error(self):
        from playwright.sync_api import Error as BrowserError
        with patch("autotik.engine.tiktok.account_info", side_effect=BrowserError("Navigation timeout")):
            self.engine._worker(self.account, self.job, "upload", 0)
        self.assertEqual(self.store.db.execute("SELECT state FROM jobs WHERE id=?", (self.job,)).fetchone()[0], "completed")
        self.assertEqual(self.store.errors()[0]["mode"], "info")
        self.assertEqual(self.store.leases(), [])

    def test_account_info_preserves_existing_user_id_and_derives_created_date(self):
        uid = str(1623758400 << 32)
        self.store.update(self.account["key"], info={"username": "fixture", "user_id": uid})
        self.account = self.store.account(self.account["key"])
        with patch("autotik.engine.tiktok.require_login"), \
             patch("autotik.engine.tiktok.account_info", return_value={"username": "fixture", "followers": "87"}):
            self.engine._worker(self.account, self.job, "info", 0)
        saved = self.store.account(self.account["key"])["info"]
        self.assertEqual(saved["user_id"], uid)
        self.assertEqual(saved["created_date"], "15/06/2021")
        self.assertEqual(saved["followers"], "87")

    def test_upload_photo_mode_uses_photo_kind_even_when_default_is_video(self):
        seen_kinds = []
        def capture_upload(page, files, caption, kind, control, report, on_submit):
            seen_kinds.append(kind)
            on_submit()
        with patch("autotik.engine.reserve_media", return_value=([Path("a.jpg"), Path("b.jpg")], "cap")) as reserve, \
             patch("autotik.engine.tiktok.upload", side_effect=capture_upload):
            self.engine._worker(self.account, self.job, "upload_photo", 0)
        self.assertEqual(reserve.call_args.args[2]["media_kind"], "photo")
        self.assertEqual(seen_kinds, ["photo"])
        self.assertEqual(self.store.db.execute("SELECT state FROM jobs WHERE id=?", (self.job,)).fetchone()[0], "completed")

    def test_deep_nurture_default_mode_runs_two_cycles_and_counts_two_videos(self):
        media_dir = Path(self.temp.name) / "dn_default"
        media_dir.mkdir()
        (media_dir / "v1.mp4").write_bytes(b"video-one")
        (media_dir / "v2.mp4").write_bytes(b"video-two")
        self.engine.settings.update(media_dir=str(media_dir), media_kind="video",
                                    watch_min=5, watch_max=10, deep_nurture_default=True)
        steps = []
        def track_interact(page, settings, control, report, **kwargs):
            steps.append(("interact", settings["watch_min"], settings["watch_max"]))
        def track_upload(page, files, caption, kind, control, report, on_submit):
            steps.append(("upload", files[0].name, kind))
            on_submit()
        from autotik.media import reserve_media as real_reserve
        with patch("autotik.engine.reserve_media", side_effect=real_reserve), \
             patch("autotik.engine.tiktok.interact", side_effect=track_interact), \
             patch("autotik.engine.tiktok.upload", side_effect=track_upload):
            self.engine._worker(self.account, self.job, "deep_nurture", 0)
        self.assertEqual(steps[0], ("interact", 5, 10))
        self.assertEqual(steps[1][0], "upload")
        self.assertEqual(steps[2], ("interact", 3, 5))
        self.assertEqual(steps[3][0], "upload")
        self.assertNotEqual(steps[1][1], steps[3][1])
        self.assertNotIn("login", self.order)
        self.assertEqual(self.store.publication_counts()[self.account["key"]]["videos_today"], 2)
        self.assertEqual(self.store.db.execute("SELECT state FROM jobs WHERE id=?", (self.job,)).fetchone()[0], "completed")

    def test_deep_nurture_custom_mode_runs_n_posts_with_custom_watch_range(self):
        media_dir = Path(self.temp.name) / "dn_custom"
        media_dir.mkdir()
        for i in range(3):
            (media_dir / f"v{i}.mp4").write_bytes(f"custom-video-{i}".encode())
        self.engine.settings.update(media_dir=str(media_dir), media_kind="video",
                                    deep_nurture_default=False, deep_nurture_posts=3,
                                    deep_nurture_watch_min=2, deep_nurture_watch_max=6)
        ranges, uploads = [], []
        def track_interact(page, settings, control, report, **kwargs):
            ranges.append((settings["watch_min"], settings["watch_max"]))
        def track_upload(page, files, caption, kind, control, report, on_submit):
            uploads.append(files[0].name)
            on_submit()
        from autotik.media import reserve_media as real_reserve
        with patch("autotik.engine.reserve_media", side_effect=real_reserve), \
             patch("autotik.engine.tiktok.interact", side_effect=track_interact), \
             patch("autotik.engine.tiktok.upload", side_effect=track_upload):
            self.engine._worker(self.account, self.job, "deep_nurture", 0)
        self.assertEqual(ranges, [(2, 6), (2, 6), (2, 6)])
        self.assertEqual(len(set(uploads)), 3)
        self.assertEqual(self.store.publication_counts()[self.account["key"]]["videos_today"], 3)
        self.assertEqual(self.store.leases(), [])

    def test_privacy_check_runs_for_all_non_login_modes_and_skips_login_and_manual(self):
        key = self.account["key"]
        for mode, expect_check in (
            ("login", False),
            ("manual", False),
            ("info", True),
            ("interact", True),
            ("upload", True),
            ("upload_photo", True),
            ("full", True),
            ("deep_nurture", True),
        ):
            with self.subTest(mode=mode):
                self.store.update(key, info={"username": "fixture", "is_private": True})
                account = self.store.account(key)
                job = self.store.new_job(key, mode)
                self.store.release(self.job)
                self.store.acquire(resources_for(account), job)
                self.job = job
                with patch("autotik.engine.tiktok.ensure_public_account", return_value=False) as ensure_pub:
                    self.engine._worker(account, job, mode, 0)
                if expect_check:
                    ensure_pub.assert_called_once()
                    self.assertFalse(self.store.account(key)["info"]["is_private"])
                else:
                    ensure_pub.assert_not_called()
                    self.assertTrue(self.store.account(key)["info"]["is_private"])
                if mode == "manual":
                    self.store.remove_session(account["profile_id"])
                    self.store.release(job)


if __name__ == "__main__":
    unittest.main()
