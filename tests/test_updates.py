import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import uuid
import zipfile

from autotik import tiktok
from autotik.engine import Control, Engine, resources_for
from autotik.models import DEFAULT_SETTINGS, AppError, UpdateCheckpoint, parse_account
from autotik.store import Store
from autotik.updater import GitHubUpdates, Release, repository, version_tuple
import update_helper


class Response:
    status_code = 200
    def __init__(self, data=None, content=b""):
        self.data, self.content = data, content
        self.text = content.decode(errors="replace")
    def raise_for_status(self):
        pass
    def json(self):
        return self.data
    def iter_content(self, size):
        yield self.content


class DiscoveryTests(unittest.TestCase):
    def release(self, version="0.3.0"):
        return {"tag_name": "v" + version, "body": "Fixes", "assets": [{
            "name": f"auto_TikTok-{version}-windows.zip", "digest": "sha256:" + "a" * 64,
            "browser_download_url": f"https://github.com/owner/auto_TikTok/releases/download/v{version}/file.zip",
            "url": "https://api.github.com/repos/owner/auto_TikTok/releases/assets/1", "size": 123}]}

    def test_semantic_order(self):
        self.assertGreater(version_tuple("0.10.0"), version_tuple("0.9.9"))
        self.assertEqual(version_tuple("v1.2.3"), (1, 2, 3))
        for bad in ("1.2", "../../x", "1.2.3-beta", "1.2.3;cmd"):
            with self.assertRaises(AppError):
                version_tuple(bad)

    def test_repository_validation(self):
        self.assertEqual(repository("https://github.com/owner/auto_TikTok.git"), "owner/auto_TikTok")
        for bad in ("owner/../other", "http://other/owner/repo", "owner/repo?token=x"):
            with self.assertRaises(AppError):
                repository(bad)

    def test_new_release(self):
        session = MagicMock()
        session.get.return_value = Response(self.release())
        release = GitHubUpdates("owner/auto_TikTok", session=session).latest("0.2.0")
        self.assertEqual(release.version, "0.3.0")
        self.assertEqual(release.checksum, "a" * 64)

    def test_older_release_does_not_offer_downgrade(self):
        session = MagicMock()
        session.get.return_value = Response(self.release("0.1.0"))
        self.assertIsNone(GitHubUpdates("owner/auto_TikTok", session=session).latest("0.2.0"))

    def test_missing_checksum_is_rejected(self):
        session = MagicMock()
        release = self.release()
        release["assets"][0].pop("digest")
        session.get.return_value = Response(release)
        with self.assertRaises(AppError):
            GitHubUpdates("owner/auto_TikTok", session=session).latest("0.2.0")

    def test_checksum_file_fallback(self):
        session = MagicMock()
        release = self.release()
        release["assets"][0].pop("digest")
        release["assets"].append({"name": "SHA256SUMS", "browser_download_url": "https://github.com/owner/auto_TikTok/releases/download/v0.3.0/SHA256SUMS"})
        session.get.side_effect = [Response(release), Response(content=("b" * 64 + "  auto_TikTok-0.3.0-windows.zip\n").encode())]
        self.assertEqual(GitHubUpdates("owner/auto_TikTok", session=session).latest("0.2.0").checksum, "b" * 64)

    def test_download_hash_and_partial_cleanup(self):
        content = b"archive bytes"
        session = MagicMock()
        session.get.return_value = Response(content=content)
        asset = self.release()["assets"][0]
        asset["size"] = len(content)
        release = Release("0.3.0", "", "", asset, hashlib.sha256(content).hexdigest())
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "package.zip"
            updates = GitHubUpdates("owner/auto_TikTok", session=session)
            self.assertEqual(updates.download(release, target).read_bytes(), content)
            release.checksum = "0" * 64
            with self.assertRaises(AppError):
                updates.download(release, target)
            self.assertFalse(target.with_suffix(".part").exists())

    def test_private_token_only_goes_to_github_api(self):
        session = MagicMock()
        session.get.return_value = Response(content=b"bytes")
        updates = GitHubUpdates("owner/auto_TikTok", token="test_token", session=session)
        updates._asset_response(self.release()["assets"][0])
        args, kwargs = session.get.call_args
        self.assertTrue(args[0].startswith("https://api.github.com/repos/owner/auto_TikTok/"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test_token")
        with self.assertRaises(AppError):
            updates._api("https://elsewhere.example/repos/owner/auto_TikTok/")


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = self.root / "app"
        self.app.mkdir()
        (self.app / "auto_TikTok.exe").write_bytes(b"old_exe")
        (self.app / "auto_TikTok_updater.exe").write_bytes(b"old_helper")
        (self.app / "_internal").mkdir()
        (self.app / "_internal" / "runtime.dll").write_bytes(b"old_runtime")
        self.data = self.app / "data"
        self.data.mkdir()
        (self.data / "private.db").write_bytes(b"preserve accounts, proxies, settings")
        self.archive = self.root / "new.zip"
        self.package()
        self.process = MagicMock()
        self.process.poll.return_value = None
        self.plan = dict(app_dir=str(self.app), data_dir=str(self.data), archive=str(self.archive),
                         update_id=uuid.uuid4().hex, nonce=uuid.uuid4().hex, version="0.3.0", old_version="0.2.0", pid=0,
                         sha256=hashlib.sha256(self.archive.read_bytes()).hexdigest())

    def tearDown(self):
        self.temp.cleanup()

    def package(self, extra=None):
        with zipfile.ZipFile(self.archive, "w") as package:
            package.writestr("auto_TikTok/auto_TikTok.exe", b"new_exe")
            package.writestr("auto_TikTok/auto_TikTok_updater.exe", b"new_helper")
            package.writestr("auto_TikTok/_internal/runtime.dll", b"new_runtime")
            if extra:
                package.writestr(extra, b"unsafe")

    def test_install_preserves_data_and_commits_health(self):
        result = update_helper.install(self.plan, launch=lambda p: self.process, health=lambda *a: True, wait=lambda pid: None)
        self.assertEqual(result, "installed")
        self.assertEqual((self.app / "auto_TikTok.exe").read_bytes(), b"new_exe")
        self.assertEqual((self.data / "private.db").read_bytes(), b"preserve accounts, proxies, settings")
        receipt = json.loads((self.data / "updates" / self.plan["update_id"] / "committed.json").read_text())
        self.assertFalse(receipt["rollback"])
        self.assertEqual(receipt["nonce"], self.plan["nonce"])

    def test_failed_startup_rolls_back_all_runtime_files(self):
        attempts = []
        def health(plan, version, process):
            attempts.append(version)
            return version == "0.2.0"
        result = update_helper.install(self.plan, launch=lambda p: self.process, health=health, wait=lambda pid: None)
        self.assertEqual(result, "rolled_back")
        self.assertEqual(attempts, ["0.3.0", "0.2.0"])
        self.assertEqual((self.app / "auto_TikTok.exe").read_bytes(), b"old_exe")
        self.assertEqual((self.app / "_internal/runtime.dll").read_bytes(), b"old_runtime")
        self.assertTrue((self.data / "private.db").exists())
        self.process.terminate.assert_called_once()

    def test_corrupt_package_never_replaces_old_app(self):
        self.plan["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            update_helper.install(self.plan)
        self.assertEqual((self.app / "auto_TikTok.exe").read_bytes(), b"old_exe")

    def test_archive_escape_data_and_windows_device_rejected(self):
        for name in ("auto_TikTok/../escape.exe", "auto_TikTok/data/private.db", "auto_TikTok/_internal/CON", "other/file"):
            with self.subTest(name=name):
                self.package(name)
                self.plan["sha256"] = hashlib.sha256(self.archive.read_bytes()).hexdigest()
                with self.assertRaises(ValueError):
                    update_helper.install(self.plan, wait=lambda pid: None)
                self.assertEqual((self.app / "auto_TikTok.exe").read_bytes(), b"old_exe")

    def test_long_runtime_paths_extract_and_cleanup(self):
        extra = "auto_TikTok/_internal/" + "/".join(["runtime_directory"] * 15) + "/resource.txt"
        self.package(extra)
        staging = self.root / "staging"
        staging.mkdir()
        update_helper.extract_package(self.archive, staging)
        target = update_helper.long_path(staging / Path(*extra.split("/")[1:]))
        self.assertEqual(target.read_bytes(), b"unsafe")
        update_helper.remove_owned(staging, self.root)
        self.assertFalse(staging.exists())


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.socket_patch = patch("autotik.browser.browser_socket", side_effect=lambda endpoint: endpoint)
        self.finish_patch = patch("autotik.engine.tiktok.finish_upload")
        self.privacy_patch = patch("autotik.engine.tiktok.ensure_public_account", return_value=False)
        self.socket_patch.start()
        self.finish_patch.start()
        self.privacy_patch.start()
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "data.db")
        self.store.import_accounts([parse_account("id|mail@example.com|password")])
        a = self.store.accounts()[0]
        self.store.update(a["key"], profile_id="profile", proxy="proxy:80:u:p|https://rotate.example/")
        self.account = self.store.account(a["key"])
        self.engine = Engine(self.store, DEFAULT_SETTINGS, lambda *a: None, lambda: None)
        self.engine.run_id = self.store.create_run(DEFAULT_SETTINGS, "full")
        self.job = self.store.new_job(a["key"], "full", self.engine.run_id)

    def tearDown(self):
        self.socket_patch.stop()
        self.finish_patch.stop()
        self.privacy_patch.stop()
        self.store.close()
        self.temp.cleanup()

    def test_job_checkpoint_survives_restart_and_preserves_secrets(self):
        self.store.checkpoint(self.job, {"done": ["login"], "interaction": {"watched": 3, "total": 8}})
        self.store.job(self.job, "update_wait")
        self.store.run_state(self.engine.run_id, "update_ready")
        self.store.close()
        self.store = Store(Path(self.temp.name) / "data.db")
        self.assertEqual(self.store.checkpoint(self.job)["interaction"]["watched"], 3)
        self.assertEqual(self.store.resume_jobs(self.engine.run_id)[0]["id"], self.job)

    def test_update_handshake_consumed_once(self):
        update = self.store.create_update("0.3.0", self.engine.run_id)
        self.assertTrue(self.store.consume_update(update))
        self.assertFalse(self.store.consume_update(update))

    def test_completed_accounts_not_rescheduled(self):
        self.store.job(self.job, "completed")
        self.store.run_state(self.engine.run_id, "update_ready")
        called = []
        resumed = Engine(self.store, DEFAULT_SETTINGS, lambda *a: None, lambda: None)
        resumed._worker = lambda *args: called.append(args)
        resumed.resume(self.engine.run_id)
        resumed.thread.join(3)
        self.assertEqual(called, [])

    def test_pending_job_resumed_with_same_job_id(self):
        self.store.job(self.job, "update_wait")
        self.store.run_state(self.engine.run_id, "update_ready")
        calls = []
        def worker(account, job, mode, slot):
            calls.append((account["key"], job, mode))
            self.store.release(job)
        resumed = Engine(self.store, DEFAULT_SETTINGS, lambda *a: None, lambda: None)
        resumed._worker = worker
        resumed.resume(self.engine.run_id)
        resumed.thread.join(3)
        self.assertEqual(calls, [(self.account["key"], self.job, "full")])

    def test_update_yields_after_login_and_does_not_repeat_login(self):
        page = MagicMock()
        browser = MagicMock()
        browser.contexts = [MagicMock()]
        browser.contexts[0].new_page.return_value = page
        playwright = MagicMock()
        playwright.__enter__.return_value.chromium.connect_over_cdp.return_value = browser
        gpm = MagicMock()
        gpm.start.return_value = "http://127.0.0.1:12345"
        self.engine.control.wait = lambda s: None
        with patch("autotik.engine.GPM", return_value=gpm), patch("autotik.engine.sync_playwright", return_value=playwright), \
             patch("autotik.engine.rotate_proxy"), patch("autotik.engine.tiktok.login") as login, \
             patch("autotik.engine.tiktok.require_login"), \
             patch("autotik.engine.tiktok.interact", side_effect=lambda *a, **kw: self.engine.prepare_update()) as interaction, \
             patch("autotik.engine.reserve_media", return_value=([Path("fixture.mp4")], "caption")), \
             patch("autotik.engine.tiktok.upload") as upload, patch("autotik.engine.tiktok.account_info", return_value={}):
            self.engine._worker(self.account, self.job, "full", 0)
            self.assertEqual(self.store.checkpoint(self.job)["done"], ["interact"])
            self.assertEqual(self.store.resume_jobs(self.engine.run_id)[0]["id"], self.job)
            self.engine.control = Control()
            self.engine.control.wait = lambda s: None
            self.engine._worker(self.account, self.job, "full", 0)
            self.assertEqual(login.call_count, 0)
            self.assertEqual(interaction.call_count, 1)
            self.assertEqual(upload.call_count, 1)

    def test_confirmed_upload_is_skipped_on_resume(self):
        self.store.checkpoint(self.job, {"done": ["login", "interact", "upload"]})
        page = MagicMock()
        browser = MagicMock()
        browser.contexts = [MagicMock()]
        browser.contexts[0].new_page.return_value = page
        pw = MagicMock()
        pw.__enter__.return_value.chromium.connect_over_cdp.return_value = browser
        gpm = MagicMock()
        gpm.start.return_value = "http://127.0.0.1:12345"
        with patch("autotik.engine.GPM", return_value=gpm), patch("autotik.engine.sync_playwright", return_value=pw), \
             patch("autotik.engine.rotate_proxy") as rotate, patch("autotik.engine.tiktok.require_login"), \
             patch("autotik.engine.tiktok.upload") as upload, patch("autotik.engine.tiktok.account_info", return_value={}):
            self.engine._worker(self.account, self.job, "full", 0)
        upload.assert_not_called()
        rotate.assert_not_called()

    def test_interaction_remaining_count(self):
        page = MagicMock()
        page.locator.return_value.count.return_value = 0
        progress = {"watched": 3, "total": 7, "likes": 1, "comments": 1, "used_comments": ["old"]}
        control = Control()
        control.wait = lambda s: None
        with patch("autotik.tiktok.wait_for", return_value=MagicMock()), patch("autotik.tiktok.challenge"):
            tiktok.interact(page, DEFAULT_SETTINGS, control, lambda t: None, progress, lambda: None)
        self.assertEqual(progress["watched"], 7)
        self.assertEqual(page.keyboard.press.call_count, 4)
        self.assertEqual(progress["used_comments"], ["old"])

    def test_submitted_post_never_replayed_after_resume(self):
        self.store.checkpoint(self.job, {"done": ["login", "interact"]})
        self.store.claim_media("digest", self.account["key"], self.job, "fixture.mp4", "caption", True)
        self.store.media_state(self.job, "submitted")
        page, browser, pw, gpm = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        browser.contexts = [MagicMock()]
        browser.contexts[0].new_page.return_value = page
        pw.__enter__.return_value.chromium.connect_over_cdp.return_value = browser
        gpm.start.return_value = "http://127.0.0.1:12345"
        self.engine.control.wait = lambda s: None
        with patch("autotik.engine.GPM", return_value=gpm), patch("autotik.engine.sync_playwright", return_value=pw), \
             patch("autotik.engine.rotate_proxy"), patch("autotik.engine.tiktok.require_login"), \
             patch("autotik.engine.tiktok.upload") as upload:
            self.engine._worker(self.account, self.job, "full", 0)
        upload.assert_not_called()
        self.assertEqual(self.store.job_media(self.job)[0]["state"], "submitted")
        with self.store.guard:
            state = self.store.db.execute("SELECT state FROM jobs WHERE id=?", (self.job,)).fetchone()[0]
        self.assertEqual(state, "needs_manual")

    def test_resume_preserves_pause_and_original_run_settings(self):
        self.store.job(self.job, "update_wait")
        self.store.run_state(self.engine.run_id, "update_ready", paused=True)
        resumed = Engine(self.store, dict(DEFAULT_SETTINGS, threads=19), lambda *a: None, lambda: None)
        calls = []
        resumed._worker = lambda *a: calls.append(a)
        resumed.resume(self.engine.run_id)
        try:
            self.assertTrue(resumed.control.paused.is_set())
            self.assertEqual(resumed.settings["threads"], DEFAULT_SETTINGS["threads"])
            self.assertEqual(calls, [])
        finally:
            resumed.control.stopped.set()
            resumed.thread.join(3)


if __name__ == "__main__":
    unittest.main()
