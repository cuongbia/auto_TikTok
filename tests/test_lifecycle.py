import unittest
from unittest.mock import MagicMock, patch
from autotik.lifecycle import stop_profile
from autotik.models import AppError
from autotik.models import DEFAULT_SETTINGS
from autotik.gpm import GPM
from autotik.processes import capture_process, process_state
import os
import tempfile
from pathlib import Path
from autotik.store import Store


class LifecycleTests(unittest.TestCase):
    def test_blocked_tab_fallback_only_targets_local_studio_upload(self):
        from autotik.browser import close_blocked_upload
        with patch("autotik.browser.requests.Session") as client:
            close_blocked_upload("http://remote.example:9234")
            client.assert_not_called()
            http = client.return_value.__enter__.return_value
            http.get.return_value.json.return_value = [
                {"type": "page", "id": "upload", "url": "https://www.tiktok.com/tiktokstudio/upload?lang=vi"},
                {"type": "page", "id": "other", "url": "https://example.com/tiktokstudio/upload"},
                {"type": "page", "id": "content", "url": "https://www.tiktok.com/tiktokstudio/content"},
                {"type": "iframe", "id": "frame", "url": "https://www.tiktok.com/tiktokstudio/upload"}]
            close_blocked_upload("http://127.0.0.1:9234")
            self.assertEqual([call.args[0] for call in http.get.call_args_list],
                             ["http://127.0.0.1:9234/json/list", "http://127.0.0.1:9234/json/close/upload"])

    def test_process_identity_survives_restart_but_not_a_changed_cdp_address(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "test.db"
            identity = {"pid": 123, "created": 111}
            store = Store(path)
            store.save_session("p", "http://127.0.0.1:12345", identity)
            store.close()
            store = Store(path)
            try:
                self.assertEqual(store.session_process("p"), identity)
                store.save_session("p", "http://127.0.0.1:12345")
                self.assertEqual(store.session_process("p"), identity)
                store.save_session("p", "http://127.0.0.1:23456")
                self.assertIsNone(store.session_process("p"))
            finally:
                store.close()

    def test_stop_waits_for_process_exit_when_cdp_address_was_never_received(self):
        http = MagicMock()
        http.request.return_value.status_code = 200
        http.request.return_value.json.return_value = {"success": True}
        gpm = GPM(dict(DEFAULT_SETTINGS, gpm_mode="legacy"), http)
        with patch("autotik.gpm.process_state", side_effect=["open", "open", "closed"]) as state, patch("autotik.gpm.time.sleep"):
            gpm.close("p", process={"pid": 123, "created": 111})
        self.assertEqual(state.call_count, 3)
        http.request.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows process identity")
    def test_local_process_identity_is_live_and_stable(self):
        identity = capture_process(os.getpid())
        self.assertEqual(identity["pid"], os.getpid())
        self.assertEqual(process_state(identity), "open")

    def test_reused_pid_is_not_confused_with_the_previous_browser(self):
        with patch("autotik.processes._query", return_value=("open", 222)):
            self.assertEqual(process_state({"pid": 123, "created": 111}), "closed")

    def test_process_access_failure_is_not_mistaken_for_shutdown(self):
        with patch("autotik.processes._query", return_value=("unknown", None)):
            self.assertEqual(process_state({"pid": 123, "created": 111}), "unknown")

    def test_exited_process_is_closed_even_when_tcp_probe_would_time_out(self):
        http = MagicMock()
        with patch("autotik.gpm.process_state", return_value="closed"):
            self.assertEqual(GPM(DEFAULT_SETTINGS, http).cdp_state("http://127.0.0.1:12345", {"pid": 123, "created": 111}), "closed")
        http.get.assert_not_called()

    def test_live_browser_is_not_released_just_because_debug_port_disappears(self):
        http = MagicMock()
        with patch("autotik.gpm.process_state", return_value="open"):
            self.assertEqual(GPM(DEFAULT_SETTINGS, http).cdp_state("http://127.0.0.1:12345", {"pid": 123, "created": 111}), "open")
        http.get.assert_not_called()

    def test_cdp_fallback_confirms_exit_after_gpm_rejects_stop(self):
        gpm = MagicMock()
        gpm.close.side_effect = AppError("Rejected")
        gpm.cdp_state.return_value = "closed"
        with patch("autotik.lifecycle.close_cdp_browser") as close:
            stop_profile(gpm, "p", "http://127.0.0.1:12345")
        close.assert_called_once()

    def test_failed_stop_is_not_reported_as_success_while_browser_is_open(self):
        gpm = MagicMock()
        gpm.close.side_effect = AppError("Rejected")
        gpm.cdp_state.return_value = "open"
        with patch("autotik.lifecycle.close_cdp_browser"), patch("autotik.lifecycle.time.sleep"):
            with self.assertRaises(AppError):
                stop_profile(gpm, "p", "http://127.0.0.1:12345")

    def test_gpm_retry_recovers_when_initial_stop_without_cdp_fails(self):
        gpm = MagicMock()
        gpm.close.side_effect = [AppError("Temporary"), None]
        with patch("autotik.lifecycle.time.sleep"):
            stop_profile(gpm, "p")
        self.assertEqual(gpm.close.call_count, 2)
