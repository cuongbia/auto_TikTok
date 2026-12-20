"""Reference flow contracts and post-publication cleanup, without real accounts."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch
from autotik.browser import connect_ready, existing_page, restore_window
from playwright.sync_api import Error as BrowserError
from autotik.engine import Control, Engine, resources_for
from autotik.media import digest_file, queue_posted_video_cleanup, cleanup_posted_videos
from autotik.models import DEFAULT_SETTINGS, NeedsManual, Cancelled, parse_account
import threading
from autotik.publishing import CONTENT_URL
from autotik.store import Store


class AttachTests(unittest.TestCase):
    def test_global_restores_maximized_window_before_setting_bounds(self):
        context, page = MagicMock(), MagicMock()
        session = context.new_cdp_session.return_value
        session.send.side_effect = [
            {"windowId": 7, "bounds": {"windowState": "maximized"}}, {}, {},
            {"bounds": {"left": 900, "top": 720, "width": 900, "height": 720}}]
        report = MagicMock()
        from autotik.window import placement
        restore_window(context, page, placement(4, 5, (0, 0, 1920, 1040)), report)
        self.assertEqual(session.send.call_args_list[1].args, ("Browser.setWindowBounds", {
            "windowId": 7, "bounds": {"windowState": "normal"}}))
        self.assertEqual(session.send.call_args_list[2].args, ("Browser.setWindowBounds", {
            "windowId": 7, "bounds": {"left": 900, "top": 720, "width": 900, "height": 720}}))
        session.detach.assert_called_once()
        page.set_viewport_size.assert_not_called()
        report.assert_not_called()

    def test_unsupported_window_cdp_reports_and_detaches(self):
        context, page, report = MagicMock(), MagicMock(), MagicMock()
        session = context.new_cdp_session.return_value
        session.send.side_effect = BrowserError("unsupported")
        restore_window(context, page, 0, report)
        report.assert_called_once()
        session.detach.assert_called_once()

    def test_ignored_window_bounds_are_reported(self):
        context, page, report = MagicMock(), MagicMock(), MagicMock()
        context.new_cdp_session.return_value.send.side_effect = [
            {"windowId": 7, "bounds": {"windowState": "normal"}}, {},
            {"bounds": {"left": 0, "top": 0, "width": 1920, "height": 1080}}]
        restore_window(context, page, 0, report)
        report.assert_called_once()

    def test_account_cancellation_is_local_to_each_worker(self):
        control = Control()
        deleted, other = threading.Event(), threading.Event(); deleted.set()
        results = []
        def check(event, name):
            control.bind_account(event)
            try:
                control.check(); results.append((name, "running"))
            except Cancelled:
                results.append((name, "cancelled"))
        threads = [threading.Thread(target=check, args=(deleted, "selected")), threading.Thread(target=check, args=(other, "other"))]
        for t in threads:t.start()
        for t in threads:t.join()
        self.assertEqual(sorted(results), [("other", "running"), ("selected", "cancelled")])
    def test_reuses_existing_context_and_page(self):
        page, context, browser = MagicMock(), MagicMock(), MagicMock()
        context.pages = [page]; browser.contexts = [context]
        self.assertEqual(existing_page(browser), (context, page))
        browser.new_context.assert_not_called()
        context.new_page.assert_not_called()

    def test_keeps_gpm_defaults_when_supported(self):
        context = MagicMock()
        class Chromium:
            options = None
            def connect_over_cdp(inner, endpoint, timeout=None, no_defaults=False):
                inner.options = (endpoint, no_defaults)
                return type("Browser", (), {"contexts": [context]})()
        chromium = Chromium()
        with patch("autotik.browser.browser_socket", side_effect=lambda s: s):
            connect_ready(chromium, "http://127.0.0.1:12345", Control(), lambda s: None)
        self.assertEqual(chromium.options, ("http://127.0.0.1:12345", True))

    def test_empty_context_is_not_replaced_with_a_fresh_context(self):
        browser = MagicMock(); browser.contexts = []
        with self.assertRaises(NeedsManual):
            existing_page(browser)
        browser.new_context.assert_not_called()


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root / "data.db")
        self.store.import_accounts([parse_account(f"id{i}|{i}@example.com|p") for i in range(3)])
        self.accounts = self.store.accounts()
        self.file = self.root / "video.mp4"; self.file.write_bytes(b"published fixture bytes")
        self.digest = digest_file(self.file)

    def tearDown(self):
        self.store.close(); self.temp.cleanup()

    def claim(self, index=0, job="job1"):
        self.assertTrue(self.store.claim_media(self.digest, self.accounts[index]["key"], job, str(self.file), "caption", True))

    def test_confirmed_video_deleted_after_hold_and_request_is_idempotent(self):
        self.claim(); self.store.media_state("job1", "confirmed")
        now = time.time()
        with patch("autotik.media.time.time", return_value=now):
            queue_posted_video_cleanup(self.store, "job1")
        with patch("autotik.media.time.time", return_value=now+59):
            cleanup_posted_videos(self.store)
            self.assertTrue(self.file.exists())
        with patch("autotik.media.time.time", return_value=now+61):
            cleanup_posted_videos(self.store)
            self.assertFalse(self.file.exists())
            queue_posted_video_cleanup(self.store, "job1")
        self.assertEqual(self.store.db.execute("SELECT state FROM media_cleanup").fetchone()[0], "deleted")

    def test_shared_reader_prevents_delete_and_new_reservation(self):
        self.claim(); self.claim(1, "job2")
        self.store.media_state("job1", "confirmed")
        queue_posted_video_cleanup(self.store, "job1", wait_seconds=0)
        cleanup_posted_videos(self.store); self.assertTrue(self.file.exists())
        self.assertFalse(self.store.claim_media(self.digest, self.accounts[2]["key"], "job3", str(self.file), "caption", True))
        self.store.media_state("job2", "submitted")
        cleanup_posted_videos(self.store); self.assertTrue(self.file.exists())
        self.store.media_state("job2", "confirmed")
        cleanup_posted_videos(self.store); self.assertFalse(self.file.exists())

    def test_submitted_unconfirmed_video_is_retained(self):
        self.claim(); self.store.media_state("job1", "submitted")
        queue_posted_video_cleanup(self.store, "job1", wait_seconds=0)
        cleanup_posted_videos(self.store)
        self.assertTrue(self.file.exists())
        self.assertEqual(self.store.pending_cleanup(), [])

    def test_replaced_file_is_not_deleted(self):
        self.claim(); self.store.media_state("job1", "confirmed")
        queue_posted_video_cleanup(self.store, "job1", wait_seconds=0)
        self.file.write_bytes(b"new unpublished file")
        cleanup_posted_videos(self.store)
        self.assertEqual(self.file.read_bytes(), b"new unpublished file")
        self.assertEqual(self.store.db.execute("SELECT state FROM media_cleanup").fetchone()[0], "retained")

    def test_cleanup_survives_restart(self):
        self.claim(); self.store.media_state("job1", "confirmed")
        queue_posted_video_cleanup(self.store, "job1", wait_seconds=0)
        self.store.close(); self.store = Store(self.root / "data.db")
        cleanup_posted_videos(self.store)
        self.assertFalse(self.file.exists())

    def test_photo_is_not_deleted_by_video_cleanup(self):
        self.file = self.root / "photo.jpg"; self.file.write_bytes(b"photo fixture")
        self.digest = digest_file(self.file)
        self.claim(); self.store.media_state("job1", "confirmed")
        queue_posted_video_cleanup(self.store, "job1", wait_seconds=0)
        cleanup_posted_videos(self.store)
        self.assertTrue(self.file.exists())


class ManualHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name)/"data.db")
        self.store.import_accounts([parse_account("id|fixture@example.com|password")])
        a = self.store.accounts()[0]
        self.store.update(a["key"], profile_id="p1", proxy="host:80:u:p")
        self.account = self.store.account(a["key"])
        self.resources = resources_for(self.account)

    def tearDown(self):
        self.store.close(); self.temp.cleanup()

    def test_idle_session_owned_by_this_app_can_be_transferred(self):
        self.store.acquire(self.resources, "manual:fixture")
        self.store.save_session("p1", "http://127.0.0.1:12345")
        job = self.store.new_job(self.account["key"], "login")
        self.assertTrue(self.store.adopt_manual(self.resources, job, self.account["key"]))
        self.assertEqual({r["owner"] for r in self.store.leases()}, {job})

    def test_running_worker_is_never_adopted(self):
        old = self.store.new_job(self.account["key"], "upload"); self.store.job(old, "running")
        self.store.acquire(self.resources, old)
        self.store.save_session("p1", "http://127.0.0.1:12345")
        job = self.store.new_job(self.account["key"], "login")
        self.assertFalse(self.store.adopt_manual(self.resources, job, self.account["key"]))
        self.assertEqual({r["owner"] for r in self.store.leases()}, {old})

    def test_uncertain_open_without_cdp_is_not_adopted(self):
        self.store.acquire(self.resources, "manual:fixture")
        job = self.store.new_job(self.account["key"], "login")
        self.assertFalse(self.store.adopt_manual(self.resources, job, self.account["key"]))


class PostWaitResumeTests(unittest.TestCase):
    def run_resume_fixture(self, delete_setting):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root); video = root / "video.mp4"; video.write_bytes(b"fixture video")
            store = Store(root / "data.db")
            store.import_accounts([parse_account("id|fixture@example.com|password")])
            account = store.accounts()[0]; store.update(account["key"], profile_id="p1", proxy="host:80:u:p|https://rotate.example/")
            account = store.account(account["key"])
            settings = dict(DEFAULT_SETTINGS, media_dir=str(root))
            if delete_setting is None:
                settings.pop("delete_video_after_post")
            else:
                settings["delete_video_after_post"] = delete_setting
            engine = Engine(store, settings, lambda *a: None, lambda: None)
            job = store.new_job(account["key"], "full")
            gpm = MagicMock(); gpm.start.return_value = "http://127.0.0.1:12345"
            page, context, browser = MagicMock(), MagicMock(), MagicMock()
            page.url = CONTENT_URL; page.frames = []
            context.pages = [page]; browser.contexts = [context]
            clock = [time.time()]
            def upload(*args):
                args[-1]()
            with patch("autotik.engine.GPM", return_value=gpm), patch("autotik.engine.sync_playwright"), \
                 patch("autotik.engine.connect_ready", return_value=browser), patch("autotik.engine.rotate_proxy"), \
                 patch("autotik.engine.tiktok.login", return_value={"username": "fixture"}) as login, \
                 patch("autotik.engine.tiktok.require_login"), patch("autotik.engine.tiktok.ensure_public_account", return_value=False), \
                 patch("autotik.engine.tiktok.interact"), \
                 patch("autotik.engine.tiktok.upload", side_effect=upload) as post, \
                 patch("autotik.engine.tiktok.account_info", return_value={"username": "fixture"}), \
                 patch("autotik.media.time.time", side_effect=lambda: clock[0]):
                def wait(seconds):
                    clock[0] += seconds
                    if post.called and seconds == 10:
                        engine.prepare_update()
                engine.control.wait = wait
                store.acquire(resources_for(account), job)
                engine._worker(account, job, "full", 0)
                self.assertIn("upload", store.checkpoint(job)["done"])
                self.assertEqual(store.checkpoint(job)["post_settle"]["remaining"], 50)
                self.assertTrue(video.exists())
                engine.control = Control()
                engine.control.wait = lambda seconds: clock.__setitem__(0, clock[0]+seconds)
                store.acquire(resources_for(account), job)
                engine._worker(account, job, "full", 0)
                self.assertEqual(video.exists(), delete_setting is not True)
                self.assertEqual(post.call_count, 1)
                self.assertEqual(login.call_count, 0)
                self.assertEqual(store.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0], "completed")
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM media_cleanup_requests").fetchone()[0], 1 if delete_setting else 0)
            store.close()

    def test_update_during_sixty_second_hold_does_not_repost_and_deletes_after_resume(self):
        self.run_resume_fixture(True)

    def test_older_run_snapshot_retains_its_original_file_behavior(self):
        self.run_resume_fixture(None)


if __name__ == "__main__":
    unittest.main()
