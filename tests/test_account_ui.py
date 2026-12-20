import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QMenu, QMessageBox, QLineEdit
import threading
import time
from autotik.store import Store
from autotik.models import parse_account
from autotik.ui import MainWindow
from autotik.theme import load_fonts


class AccountUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        load_fonts()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "ui.db")
        self.store.save_settings({"auto_check_updates": False})
        self.store.import_accounts([parse_account(f"id{i}|{i}@example.com|p") for i in range(3)])
        for i, a in enumerate(self.store.accounts()):
            self.store.update(a["key"], profile_id=f"p{i}")
        self.window = MainWindow(self.store)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.app.processEvents()
        self.store.close()
        self.temp.cleanup()

    def test_error_history_selection_clear_and_new_errors_during_confirmation(self):
        a = self.store.accounts()[0]
        key = a["key"]
        job = self.store.new_job(key, "upload")
        self.store.job(job, "running")
        self.store.job(job, "completed")
        self.store.job(self.store.new_job(key, "manual"), "cancelled", "Stopped")
        self.assertFalse(self.store.errors())
        self.store.claim_media("digest", key, job, "demo.mp4", "private caption", False)
        self.store.media_state(job, "submitted")
        for state in ("failed", "needs_manual", "uncertain"):
            failed = self.store.new_job(key, "upload")
            self.store.job(failed, state, state)
            self.store.job(failed, state, state)
        w = self.window
        w.navigate(3)
        self.assertEqual(w.history.rowCount(), 3)
        self.assertEqual(w.history.item(0, 1).text(), a["account_id"])
        w.history.selectRow(1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            w.delete_history(False)
        self.assertEqual([r["message"] for r in self.store.errors()], ["uncertain", "failed"])
        def confirm(*args):
            self.store.record_error(key, "info", "new error")
            return QMessageBox.Yes
        with patch.object(QMessageBox, "question", side_effect=confirm):
            w.delete_history(True)
        self.assertEqual([r["message"] for r in self.store.errors()], ["new error"])
        self.assertEqual(self.store.job_media(job)[0]["state"], "submitted")

    def test_removed_navigation_and_toolbar_and_secret_fields(self):
        self.assertEqual(self.window.stack.count(), 5)
        self.assertNotIn("Profile và Proxy", [b.text() for b in self.window.nav])
        texts = {b.text() for b in self.window.findChildren(QPushButton)}
        for name in ("Tạo profile", "Gắn profile", "Đăng nhập tự động", "Đăng nhập thủ công", "Lấy thông tin", "Đóng profile đã chọn"):
            self.assertNotIn(name, texts)
        self.assertIn("mail_api_key", self.window.inputs)
        self.assertEqual(self.window.inputs["mail_api_key"][1].echoMode(), QLineEdit.Password)
        self.assertNotIn("browser_version", self.window.inputs)

    def menu(self, row):
        index = self.window.model.index(row, 3)
        position = self.window.table.visualRect(index).center()
        class TestMenu(QMenu):
            def exec(self, *args):
                return None
        with patch("autotik.ui.QMenu", TestMenu):
            self.window.account_menu(position)
        return self.window.last_context_menu

    def wait_for_idle(self):
        deadline = time.monotonic() + 5
        while (self.window.busy or self.window.monitor_busy or self.window.deletion_busy) and time.monotonic() < deadline:
            self.app.processEvents()
            QTest.qWait(10)
        self.assertFalse(self.window.busy or self.window.monitor_busy or self.window.deletion_busy)

    def test_mail_key_is_masked_persisted_and_encrypted(self):
        key = "private-test-key-only"
        self.window.inputs["mail_api_key"][1].setText("  " + key + "  ")
        self.assertTrue(self.window.save_settings(quiet=True))
        saved = self.store.db.execute("SELECT value FROM settings WHERE key='mail_api_key'").fetchone()[0]
        self.assertNotIn(key, saved)
        reopened = Store(self.store.path)
        try:
            self.assertEqual(reopened.settings()["mail_api_key"], key)
        finally:
            reopened.close()

    def test_async_loading_blocks_duplicate_clicks_and_restores_after_success(self):
        release = threading.Event()
        self.window.async_task(lambda: release.wait(5))
        try:
            self.app.processEvents()
            self.assertTrue(self.window.loading_indicator.isVisible())
            self.assertTrue(self.window.loading_spinner.timer.isActive())
            self.assertFalse(self.window.centralWidget().isEnabled())
            callback = MagicMock()
            with patch.object(self.window, "error"):
                self.window.async_task(callback)
            callback.assert_not_called()
        finally:
            release.set()
            self.wait_for_idle()
        self.assertTrue(self.window.centralWidget().isEnabled())
        self.assertFalse(self.window.loading_indicator.isVisible())

    def test_loading_also_recovers_after_error(self):
        from autotik.models import AppError
        with patch.object(self.window, "error") as error:
            self.window.async_task(lambda: (_ for _ in ()).throw(AppError("test error")))
            self.wait_for_idle()
        error.assert_called_once()
        self.assertTrue(self.window.centralWidget().isEnabled())
        self.assertFalse(self.window.loading_indicator.isVisible())

    def test_loading_during_deletion_keeps_stop_accessible_for_active_run(self):
        self.window.engine = MagicMock(running=True)
        self.window.deletion_busy = True
        self.window.update_loading_ui()
        self.assertTrue(self.window.loading_indicator.isVisible())
        self.assertFalse(self.window.centralWidget().isEnabled())
        self.assertTrue(self.window.loading_stop.isVisible())
        self.assertTrue(self.window.loading_stop.isEnabled())
        self.window.loading_stop.click()
        self.window.engine.control.stopped.set.assert_called_once()
        self.window.engine = None
        self.window.deletion_busy = False
        self.window.update_loading_ui()

    def test_stale_lease_without_session_does_not_show_close_button(self):
        self.store.acquire(["profile:p0"], "manual:old")
        self.window.refresh()
        self.assertEqual(self.window.model.index(0, 14).data(), "Mở")

    def test_recovery_button_unblocks_account_with_orphaned_proxy_lock(self):
        from autotik.engine import resources_for
        account = self.store.accounts()[0]
        self.store.acquire(resources_for(account), "manual:old")
        with patch("autotik.ui.QMessageBox.question", return_value=QMessageBox.Yes), patch("autotik.ui.QMessageBox.information"):
            self.window.unlock_old_leases()
            self.wait_for_idle()
        self.assertEqual(self.store.leases(), [])
        self.window.ensure_idle([account])
        self.assertTrue(self.window.centralWidget().isEnabled())

    def test_recovery_refuses_to_run_while_scheduler_is_active(self):
        self.store.acquire(["profile:p0", "proxy:direct"], "manual:old")
        self.window.engine = MagicMock(running=True)
        with patch.object(self.window, "error") as error:
            self.window.unlock_old_leases()
        self.assertTrue(self.store.leases())
        error.assert_called_once()
        self.window.engine = None

    def test_proxy_only_orphan_is_cleaned_even_without_any_saved_session(self):
        self.store.acquire(["proxy:direct"], "manual:old")
        self.window.monitor_profiles()
        self.assertEqual(self.store.leases(), [])

    def test_bottom_run_requires_workflow_first(self):
        w = self.window
        self.assertIsNone(w.run_mode.currentData())
        with patch.object(QMessageBox, "warning") as warn, patch.object(w, "start") as start:
            w.run_button.click()
            self.assertIn("chọn quy trình chạy trước", warn.call_args.args[2])
            start.assert_not_called()

    def test_bottom_run_per_batch_mode_and_reset(self):
        w = self.window
        for row in self.store.accounts():
            self.store.update(row["key"], proxy="gateway.example:80|https://rotate.example/")
        w.refresh()
        w.select_all(True)
        media = w.inputs["media_kind"][1]
        media.setCurrentIndex(media.findData("photo"))
        with patch.object(w, "async_task", side_effect=lambda fn, callback: callback(None)), \
                patch("autotik.ui.Engine") as factory:
            engine = factory.return_value
            engine.running = False
            engine.progress = {}
            for i, mode in enumerate(("upload", "upload_photo", "interact", "login", "deep_nurture"), 1):
                w.run_mode.setCurrentIndex(i)
                w.run_button.click()
                accounts, launched = engine.start.call_args.args
                self.assertEqual(launched, mode)
                self.assertEqual(len(accounts), 3)
                expected_kind = "video" if mode == "upload" else "photo"
                self.assertEqual(factory.call_args.args[1]["media_kind"], expected_kind)
                self.assertEqual(self.store.settings()["media_kind"], "photo")
                self.assertFalse(w.run_mode.isEnabled())
                self.assertEqual(w.run_mode.currentData(), mode)
                w.run_finished()
                self.assertTrue(w.run_mode.isEnabled())
                self.assertIsNone(w.run_mode.currentData())
                self.assertEqual(len(w.selected()), 3)
            self.assertEqual(engine.start.call_count, 5)
            self.assertTrue(all(a["workflow"] == "full" for a in self.store.accounts()))
        w.engine = None

    def test_photo_min_max_validation_and_persistence(self):
        w = self.window
        w.inputs["photo_min"][1].setValue(5)
        w.inputs["photo_max"][1].setValue(3)
        with patch.object(QMessageBox, "warning") as warn:
            self.assertFalse(w.save_settings())
            self.assertTrue(warn.called)
        w.inputs["photo_min"][1].setValue(2)
        w.inputs["photo_max"][1].setValue(6)
        self.assertTrue(w.save_settings())
        saved = self.store.settings()
        self.assertEqual((saved["photo_min"], saved["photo_max"]), (2, 6))

    def test_caption_and_hashtag_toggles_persist_and_disable_inputs(self):
        w = self.window
        w.inputs["caption_enabled"][1].setChecked(False)
        w.inputs["hashtags_enabled"][1].setChecked(False)
        self.assertFalse(w.inputs["caption_mode"][1].isEnabled())
        self.assertFalse(w.inputs["caption"][1].isEnabled())
        self.assertFalse(w.inputs["captions"][1].isEnabled())
        self.assertFalse(w.inputs["hashtags"][1].isEnabled())
        self.assertTrue(w.save_settings())
        saved = self.store.settings()
        self.assertEqual((saved["caption_enabled"], saved["hashtags_enabled"]), (False, False))

    def test_deep_nurture_toggle_enables_custom_fields_and_validates(self):
        w = self.window
        self.assertTrue(w.inputs["deep_nurture_default"][1].isChecked())
        for key in ("deep_nurture_posts", "deep_nurture_watch_min", "deep_nurture_watch_max"):
            self.assertFalse(w.inputs[key][1].isEnabled())
        w.inputs["deep_nurture_default"][1].setChecked(False)
        for key in ("deep_nurture_posts", "deep_nurture_watch_min", "deep_nurture_watch_max"):
            self.assertTrue(w.inputs[key][1].isEnabled())
        w.inputs["deep_nurture_watch_min"][1].setValue(7)
        w.inputs["deep_nurture_watch_max"][1].setValue(4)
        with patch.object(QMessageBox, "warning") as warn:
            self.assertFalse(w.save_settings())
            self.assertTrue(warn.called)
        w.inputs["deep_nurture_posts"][1].setValue(3)
        w.inputs["deep_nurture_watch_min"][1].setValue(2)
        w.inputs["deep_nurture_watch_max"][1].setValue(6)
        self.assertTrue(w.save_settings())
        saved = self.store.settings()
        self.assertEqual((saved["deep_nurture_default"], saved["deep_nurture_posts"],
                          saved["deep_nurture_watch_min"], saved["deep_nurture_watch_max"]), (False, 3, 2, 6))

    def test_selected_count_keeps_hidden_checked_accounts_in_queue(self):
        self.window.select_all(True)
        self.window.search.setText(self.store.accounts()[0]["account_id"])
        self.assertEqual(self.window.model.rowCount(), 1)
        self.assertEqual(len(self.window.selected()), 3)
        self.assertIn("3", self.window.run_button.text())

    def test_proxy_choices_distinguish_gateway_users_without_passwords(self):
        from autotik.models import parse_proxy
        proxies = [parse_proxy("gateway.example:8080:user-a:private-demo-a"),
                   parse_proxy("gateway.example:8080:user-b:private-demo-b")]
        self.store.add_proxies(proxies)
        self.window.model.checked.add(self.store.accounts()[0]["key"])
        with patch("autotik.ui.QInputDialog.getItem", return_value=("", False)) as dialog:
            self.window.assign_proxies()
        labels = dialog.call_args.args[3]
        self.assertNotEqual(labels[1], labels[2])
        self.assertIn("user-a", labels[1])
        self.assertIn("user-b", labels[2])
        self.assertNotIn("private-demo", " ".join(labels))

    def test_process_exit_releases_session_even_if_debug_port_is_unreachable(self):
        self.store.acquire(["profile:p0", "proxy:direct"], "manual:old")
        identity = {"pid": 123, "created": 111}
        self.store.save_session("p0", "http://127.0.0.1:12345", identity)
        with self.store.db:
            self.store.db.execute("UPDATE sessions SET opened=0")
        with patch("autotik.gpm.process_state", return_value="closed"):
            for _ in range(2):
                self.window.monitor_profiles()
                self.wait_for_idle()
        self.assertEqual(self.store.leases(), [])
        self.assertEqual(self.store.sessions(), [])

    def test_recovery_rechecks_scheduler_after_confirmation(self):
        self.store.acquire(["profile:p0", "proxy:direct"], "manual:old")
        def started(*args):
            self.window.engine = MagicMock(running=True)
            return QMessageBox.Yes
        with patch("autotik.ui.QMessageBox.question", side_effect=started), patch.object(self.window, "error") as error:
            self.window.unlock_old_leases()
        self.assertTrue(self.store.leases())
        error.assert_called_once()
        self.window.engine = None

    def test_resume_is_deferred_during_foreground_recovery(self):
        self.window.busy = True
        with patch("autotik.ui.QTimer.singleShot") as timer, patch("autotik.ui.Engine") as engine:
            self.window.resume_run("saved-run")
        timer.assert_called_once()
        engine.assert_not_called()
        self.window.busy = False

    def test_deletion_indicator_shows_count_and_profile_name(self):
        self.window.deletion_busy = True
        self.window.deletion_has_profiles = True
        self.window.deletion_update({"current": 2, "total": 100, "completed": 1,
                                     "phase": "deleting", "name": "profile_test (p2)"})
        self.window.update_loading_ui()
        self.assertIn("2/100", self.window.loading_label.text())
        self.assertIn("profile_test (p2)", self.window.loading_label.text())
        self.window.deletion_busy = False
        self.window.update_loading_ui()

    def test_empty_gpm_stops_loading_after_reconciliation(self):
        account = self.store.accounts()[0]
        self.store.request_profile_delete(account, self.window.settings)
        with patch("autotik.profiles.GPM") as client:
            client.return_value.profiles.return_value = []
            self.window.flush_profile_deletions()
            self.wait_for_idle()
        self.assertFalse(self.window.loading_indicator.isVisible())
        self.assertTrue(self.window.centralWidget().isEnabled())
        self.assertIn("1/1", self.window.statusBar().currentMessage())
        self.assertEqual(self.store.profile_deletion_requests(), [])

    def test_media_cleanup_is_not_labelled_as_profile_deletion(self):
        self.window.deletion_busy = True
        self.window.deletion_has_profiles = False
        self.window.update_loading_ui()
        self.assertIn("video", self.window.loading_label.text())
        self.assertNotIn("profile", self.window.loading_label.text())
        self.window.deletion_busy = False
        self.window.update_loading_ui()

    def test_external_close_changes_button_to_open_and_releases_lease(self):
        self.store.acquire(["profile:p0"], "manual:test")
        self.store.save_session("p0", "http://127.0.0.1:12345")
        with self.store.db:
            self.store.db.execute("UPDATE sessions SET opened=0")
        self.window.refresh()
        self.assertEqual(self.window.model.index(0, 14).data(), "Đóng")
        with patch("autotik.ui.GPM") as gpm:
            gpm.return_value.cdp_state.return_value = "closed"
            for _ in range(2):
                self.window.monitor_profiles()
                self.wait_for_idle()
        self.assertEqual(self.window.model.index(0, 14).data(), "Mở")
        self.assertEqual(self.store.leases(), [])

    def test_check_mail_uses_entered_key_without_sending_otp(self):
        self.window.inputs["mail_api_key"][1].setText("test-key")
        self.window.model.checked.add(self.store.accounts()[0]["key"])
        with patch("autotik.mail.mail_provider") as provider, patch("autotik.ui.QMessageBox.information"):
            self.window.check_mail()
            self.wait_for_idle()
        self.assertEqual(provider.call_args.args[1]["mail_api_key"], "test-key")
        provider.return_value.baseline.assert_called_once_with()
        provider.return_value.wait_code.assert_not_called()

    def test_check_mail_allows_mailtm_without_1mail_api_key(self):
        self.store.import_accounts([parse_account("mtm|user@dcpa.net|mailpass|tikpass")])
        self.window.refresh()
        target = next(a for a in self.store.accounts() if a["email"] == "user@dcpa.net")
        self.window.inputs["mail_api_key"][1].setText("")
        self.window.model.checked = {target["key"]}
        with patch("autotik.mail.mail_provider") as provider, patch("autotik.ui.QMessageBox.information") as info:
            self.window.check_mail()
            self.wait_for_idle()
        provider.return_value.baseline.assert_called_once_with()
        self.assertIn("Mail.tm", info.call_args.args[2])

    def test_right_click_unselected_row_does_not_use_other_checked_rows(self):
        rows = self.store.accounts()
        self.window.model.checked.add(rows[0]["key"])
        self.window.open_accounts = MagicMock()
        menu = self.menu(2)
        next(a for a in menu.actions() if a.text() == "Mở profile").trigger()
        self.assertEqual([a["key"] for a in self.window.open_accounts.call_args.args[0]], [rows[2]["key"]])

    def test_right_click_checked_row_uses_checked_batch(self):
        rows = self.store.accounts()
        self.window.model.checked.update(a["key"] for a in rows[:2])
        self.window.open_accounts = MagicMock()
        menu = self.menu(0)
        next(a for a in menu.actions() if a.text() == "Mở profile").trigger()
        self.assertEqual({a["key"] for a in self.window.open_accounts.call_args.args[0]}, {a["key"] for a in rows[:2]})

    def test_row_button_targets_only_its_own_account(self):
        rows = self.store.accounts()
        self.window.model.checked.add(rows[0]["key"])
        self.window.toggle_profile = MagicMock()
        index = self.window.model.index(1, 14)
        QTest.mouseClick(self.window.table.viewport(), Qt.LeftButton, pos=self.window.table.visualRect(index).center())
        self.window.toggle_profile.assert_called_once_with(rows[1]["key"])

    def test_batch_run_immediate_and_page_selection(self):
        w = self.window
        self.store.import_accounts([parse_account(f"id{i}|{i}@example.com|p") for i in range(3, 23)])
        w.refresh()
        w.page_size.setCurrentIndex(w.page_size.findData(10))
        self.assertEqual(self.store.settings()["page_size"], 10)
        self.assertEqual(w.model.rowCount(), 10)
        w.select_page()
        w.next_page.click()
        self.assertEqual(w.model.page, 1)
        w.select_page()
        self.assertEqual(len(w.selected()), 20)
        w.next_page.click()
        self.assertEqual(w.model.rowCount(), 3)
        w.select_all(True)
        self.assertEqual(len(w.selected()), 23)
        self.store.update(w.model.rows[0]["key"], workflow="interact")
        w.start = MagicMock()
        menu = self.menu(0)
        tasks = next(a.menu() for a in menu.actions() if a.text().startswith("Chạy ngay"))
        next(a for a in tasks.actions() if a.text() == "Đăng bài").trigger()
        w.start.assert_called_once()
        mode, accounts = w.start.call_args.args
        self.assertEqual((mode, len(accounts)), ("upload", 23))
        self.assertEqual({a["workflow"] for a in accounts}, {"upload"})
        self.assertEqual({a["workflow"] for a in self.store.accounts()}, {"upload"})
        w.select_all(False)
        self.assertEqual(w.selected(False), [])

    def test_batch_visibility_and_filters(self):
        w = self.window
        a, b, c = self.store.accounts()
        self.store.update(a["key"], info={"username": "known", "followers": "1.2K", "likes": "8,000"})
        self.store.update(b["key"], info={"followers": 500, "likes": 220}, proxy="gateway.example:80")
        w.refresh()
        self.assertEqual(w.model.index(0, 11).data(), "Đã đăng nhập")
        self.assertEqual(len(w.columns_menu.actions()), 17)
        w.columns_menu.actions()[0].trigger()
        self.assertTrue(w.table.isColumnHidden(1))
        self.assertEqual(self.store.settings()["hidden_columns"], [1])
        self.assertNotIn("Thư mục riêng", [b.text() for b in w.findChildren(QPushButton)])
        w.model.filters = {"likes_min": 1000, "likes_max": 8000}
        w.model.apply_filter()
        self.assertEqual([r["key"] for r in w.model.rows], [a["key"]])
        w.model.filters = {"no_proxy": True, "no_login": True}
        w.model.apply_filter()
        self.assertEqual([r["key"] for r in w.model.rows], [c["key"]])
        w.clear_filters()
        self.assertEqual(w.model.rowCount(), 3)

    def test_groups_visibility_assignment_and_deletion(self):
        w = self.window
        rows = self.store.accounts()
        w.model.checked.update(a["key"] for a in rows[:2])
        menu = self.menu(0)
        submenu = next(a.menu() for a in menu.actions() if a.text().startswith("Gom nhóm"))
        with patch("autotik.ui.QInputDialog.getText", return_value=("Lô A", True)):
            submenu.actions()[0].trigger()
        gid = next(iter(self.store.groups()))
        self.assertEqual([a["group_id"] for a in self.store.accounts()], [gid, gid, None])
        self.assertEqual(w.model.index(0, 17).data(), "Lô A")
        w.group_list.item(1).setCheckState(Qt.Unchecked)
        self.assertEqual(w.model.rowCount(), 1)
        self.assertEqual(self.store.settings()["hidden_groups"], [gid])
        self.assertFalse(w.model.checked)
        w.show_groups(True)
        w.model.checked.add(rows[2]["key"])
        menu = self.menu(2)
        submenu = next(a.menu() for a in menu.actions() if a.text().startswith("Gom nhóm"))
        submenu.actions()[-1].trigger()
        self.assertTrue(all(a["group_id"] == gid for a in self.store.accounts()))
        w.group_list.setCurrentRow(1)
        with patch("autotik.ui.QInputDialog.getText", return_value=("Lô B", True)):
            w.edit_group(gid)
        self.assertEqual(self.store.groups()[gid], "Lô B")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            w.remove_group()
        self.assertEqual(self.store.groups(), {})
        self.assertEqual([a["group_id"] for a in self.store.accounts()], [None]*3)

    def test_groups_sort_numeric_before_paging_and_date(self):
        w = self.window
        a, b, c = self.store.accounts()
        self.store.update(a["key"], info={"followers": "1.5K", "likes": 0, "created_date": "15/06/2021"})
        self.store.update(b["key"], info={"followers": "900", "likes": "2M"})
        w.refresh()
        self.assertEqual(w.model.index(0, 16).data(), "15/06/2021")
        self.assertEqual(w.model.index(1, 16).data(), "—")
        w.model.page_size = 1
        for i, first in enumerate((a,b,b,a), 1):
            w.sort_box.setCurrentIndex(i)
            self.assertEqual(w.model.rows[0]["key"], first["key"])
            w.change_page(2)
            self.assertEqual(w.model.rows[0]["key"], c["key"])
        self.assertEqual(self.store.settings()["sort_accounts"], "likes:asc")

    def test_batch_daily_confirmations_and_filters(self):
        w = self.window
        a, b, c = self.store.accounts()
        for key, job, path in [(a["key"], "one", "a.MP4"), (a["key"], "album", "b.jpg"),
                               (a["key"], "album", "c.jpg"), (a["key"], "two", "d.mov"),
                               (b["key"], "old", "old.mp4"), (c["key"], "unknown", "u.mp4")]:
            self.store.claim_media(path, key, job, path, "", False)
        for job in ("one", "album", "old"):
            self.store.media_state(job, "confirmed")
        for job in ("two", "unknown"):
            self.store.media_state(job, "submitted")
        self.store.resolve_media("two", True)
        with self.store.db:
            self.store.db.execute("UPDATE media_claims SET confirmed_at=datetime('now','-2 days') WHERE job_id='old'")
        self.store.media_state("old", "confirmed")
        w.refresh()
        self.assertEqual([w.model.index(i, 15).data() for i in range(3)], ["2", "0", "0"])
        self.assertEqual(w.model.rows[0]["posts_today"], 3)
        w.model.filters = {"no_video": True}
        w.model.apply_filter()
        self.assertEqual([r["key"] for r in w.model.rows], [c["key"]])
        w.model.filters = {"no_today": True}
        w.model.apply_filter()
        self.assertEqual([r["key"] for r in w.model.rows], [b["key"], c["key"]])

    def test_context_workflow_is_saved_for_only_target_rows(self):
        rows = self.store.accounts()
        self.window.start = MagicMock()
        self.window.set_workflow({rows[1]["key"]}, "upload")
        self.window.start.assert_called_once()
        self.assertEqual([a["workflow"] for a in self.store.accounts()], ["full", "upload", "full"])

    def test_uncertain_creation_has_recovery_label(self):
        account = self.store.accounts()[0]
        self.store.update(account["key"], profile_id="")
        self.store.begin_creation(account["key"], "attempt", "http://localhost:19995", [])
        self.window.refresh()
        self.assertEqual(self.window.model.index(0, 14).data(), "Cần khôi phục")

    def test_context_recovery_targets_only_clicked_row(self):
        rows = self.store.accounts()
        self.window.model.checked.add(rows[0]["key"])
        self.window.recover_profiles = MagicMock()
        menu = self.menu(2)
        next(a for a in menu.actions() if a.text() == "Khôi phục liên kết profile").trigger()
        self.assertEqual([a["key"] for a in self.window.recover_profiles.call_args.args[0]], [rows[2]["key"]])

    def retry_account(self):
        account = self.store.accounts()[0]
        self.store.update(account["key"], profile_id="")
        self.store.begin_creation(account["key"], "old", "http://127.0.0.1:19995", [])
        return [self.store.account(account["key"])]

    def test_declining_retry_never_starts_a_request(self):
        accounts = self.retry_account()
        with patch("autotik.ui.QMessageBox.question", return_value=QMessageBox.No), patch.object(self.window, "async_task") as task:
            self.window.create_missing_profiles(accounts)
        task.assert_not_called()

    def test_confirmed_retry_uses_checked_recovery_path(self):
        accounts = self.retry_account()
        service = MagicMock()
        with patch("autotik.ui.QMessageBox.question", return_value=QMessageBox.Yes), patch.object(self.window, "async_task") as task, patch("autotik.ui.Profiles", return_value=service):
            self.window.create_missing_profiles(accounts)
            task.call_args.args[0]()
        service.retry_missing_profiles.assert_called_once_with(accounts, confirmed=True)
        service.ensure_profiles.assert_not_called()

    def test_delete_uncertain_row_only_asks_once_and_removes_it_immediately(self):
        accounts = self.retry_account()
        self.window.recover_profiles = MagicMock()
        with patch("autotik.ui.QMessageBox.question", return_value=QMessageBox.Yes) as question, patch.object(self.window, "flush_profile_deletions"):
            self.window.delete_profile(accounts)
            self.app.processEvents()
        question.assert_called_once()
        self.assertIsNone(self.store.account(accounts[0]["key"]))
        self.assertIsNone(self.store.creation_attempt(accounts[0]["key"]))
        self.window.recover_profiles.assert_not_called()

    def test_delete_during_an_import_still_removes_selected_row(self):
        account = self.store.accounts()[0]
        self.window.busy = True
        with patch("autotik.ui.QMessageBox.question", return_value=QMessageBox.Yes), patch.object(self.window, "flush_profile_deletions"):
            self.window.delete_profile([account])
            self.app.processEvents()
        self.window.busy = False
        self.assertIsNone(self.store.account(account["key"]))

    def test_declining_delete_preserves_the_account(self):
        account = self.store.accounts()[0]
        with patch("autotik.ui.QMessageBox.question", return_value=QMessageBox.No) as question:
            self.window.delete_profile([account])
        question.assert_called_once()
        self.assertIsNotNone(self.store.account(account["key"]))

    def test_privacy_column_shows_private_public_and_unknown_and_is_searchable(self):
        w = self.window
        a, b, c = self.store.accounts()
        self.store.update(a["key"], info={"username": "priv", "is_private": True})
        self.store.update(b["key"], info={"username": "pub", "is_private": False})
        w.refresh()
        self.assertEqual(w.model.index(0, 18).data(), "Riêng tư")
        self.assertEqual(w.model.index(1, 18).data(), "Công khai")
        self.assertEqual(w.model.index(2, 18).data(), "—")
        w.search.setText("riêng tư")
        self.assertEqual([r["key"] for r in w.model.rows], [a["key"]])
        w.search.setText("")


if __name__ == "__main__":
    unittest.main()
