from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import requests

from autotik.models import AppError, DEFAULT_SETTINGS, parse_account
from autotik.store import Store
from autotik.profiles import Profiles
from autotik.gpm import GPM
from autotik.engine import Engine, resources_for
from autotik.cores import installed_versions, api_versions, LEGACY_API_CATALOGS
from autotik.security import SecretBox, seal_machine


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "test.db")
        self.gpm = MagicMock()
        self.gpm.profiles.return_value = []
        self.gpm.select_core.return_value = "111.0.5563.50"
        self.service = Profiles(self.store, DEFAULT_SETTINGS, self.gpm)
        self.credentials = [parse_account("one|one@example.com|pass"), parse_account("two|two@hotmail.com|mailpass|tikpass")]

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def account(self):
        self.store.import_accounts(self.credentials[:1])
        account = self.store.accounts()[0]
        self.store.update(account["key"], profile_id="p1", profile_name="one")
        return self.store.account(account["key"])

    def test_import_creates_and_links_each_profile(self):
        self.gpm.create.side_effect = [{"id": "p1"}, {"id": "p2"}]
        outcomes = self.service.import_and_create(self.credentials)
        rows = self.store.accounts()
        self.assertEqual([r["profile_id"] for r in rows], ["p1", "p2"])
        self.assertEqual(rows[1]["password"], "tikpass")
        self.assertEqual(rows[1]["mail_password"], "mailpass")
        self.assertEqual([r[1] for r in outcomes], ["created", "created"])
        self.assertEqual([c.args[0] for c in self.gpm.create.call_args_list], ["one", "two"])

    def test_delete_during_creation_waits_then_removes_created_profile(self):
        def create(name, proxy, note, core_version=None):
            account = self.store.accounts()[0]
            self.store.request_profile_delete(account, DEFAULT_SETTINGS)
            self.assertEqual(self.service.process_deletions(), {"done": 0, "pending": 1})
            self.gpm.profiles.return_value = [{"id": "inflight", "name": name}]
            return {"id": "inflight"}
        self.gpm.create.side_effect = create
        self.assertEqual(self.service.import_and_create(self.credentials[:1]), [])
        self.gpm.delete.side_effect = lambda pid: setattr(self.gpm.profiles, "return_value", [])
        self.assertEqual(self.service.process_deletions(), {"done": 1, "pending": 0})
        self.gpm.delete.assert_called_once_with("inflight")
        self.assertEqual(self.store.accounts(), [])
        self.assertEqual(self.store.creating_profiles, set())

    def test_reimport_keeps_existing_profile_and_rotation(self):
        account = self.account()
        self.store.update(account["key"], proxy="proxy:80:u:p|https://rotate.example/key")
        self.service.import_and_create(self.credentials[:1])
        self.gpm.create.assert_not_called()
        self.assertEqual(self.store.account(account["key"])["proxy"], "proxy:80:u:p|https://rotate.example/key")

    def test_failed_create_retains_credentials_and_prior_success(self):
        self.gpm.create.side_effect = [{"id": "p1"}, AppError("not confirmed")]
        with self.assertRaises(AppError):
            self.service.import_and_create(self.credentials)
        self.assertEqual([r["profile_id"] for r in self.store.accounts()], ["p1", ""])

    def test_open_close_records_and_releases_only_its_resources(self):
        account = self.account()
        self.gpm.start.return_value = "http://127.0.0.1:12345"
        self.service.open(account)
        self.assertEqual(self.store.session("p1"), "http://127.0.0.1:12345")
        self.assertTrue(self.store.leases())
        self.service.close(account)
        self.assertIsNone(self.store.session("p1"))
        self.assertEqual(self.store.leases(), [])

    def test_confirmed_recovery_releases_profile_and_proxy_without_session(self):
        account = self.account()
        self.store.acquire(resources_for(account), "manual:old")
        self.assertEqual(self.service.reconcile_leases(), {"released": 0, "kept": 1})
        self.assertEqual(self.service.reconcile_leases(confirmed_closed=True, engine_idle=True), {"released": 1, "kept": 0})
        self.assertEqual(self.store.leases(), [])
        self.assertIsNotNone(self.store.account(account["key"]))

    def test_recovery_keeps_confirmed_open_browser_even_after_confirmation(self):
        account = self.account()
        self.store.acquire(resources_for(account), "manual:old")
        self.store.save_session("p1", "http://127.0.0.1:12345")
        self.gpm.cdp_state.return_value = "open"
        self.assertEqual(self.service.reconcile_leases(True, True), {"released": 0, "kept": 1})
        self.assertTrue(self.store.leases())

    def test_recovery_automatically_clears_confirmed_closed_browser(self):
        account = self.account()
        self.store.acquire(resources_for(account), "manual:old")
        self.store.save_session("p1", "http://127.0.0.1:12345")
        self.gpm.cdp_state.return_value = "closed"
        self.assertEqual(self.service.reconcile_leases(), {"released": 1, "kept": 0})
        self.assertIsNone(self.store.session("p1"))

    def test_unknown_cdp_requires_confirmation_before_recovery(self):
        account = self.account()
        self.store.acquire(resources_for(account), "manual:old")
        self.store.save_session("p1", "http://127.0.0.1:12345")
        self.gpm.cdp_state.return_value = "unknown"
        self.assertEqual(self.service.reconcile_leases(), {"released": 0, "kept": 1})
        self.assertEqual(self.service.reconcile_leases(True, True), {"released": 1, "kept": 0})

    def test_automatic_recovery_never_releases_active_job(self):
        account = self.account()
        job = self.store.new_job(account["key"], "upload")
        self.store.job(job, "running")
        self.store.acquire(resources_for(account), job)
        self.assertEqual(self.service.reconcile_leases(True), {"released": 0, "kept": 1})

    def test_explicit_idle_recovery_retains_checkpoint_and_interrupts_stale_job(self):
        account = self.account()
        job = self.store.new_job(account["key"], "upload")
        self.store.job(job, "running")
        self.store.checkpoint(job, {"done": ["login"]})
        self.store.claim_media("reserved", account["key"], job, "a.mp4", "", True)
        self.store.claim_media("sent", account["key"], job, "b.mp4", "", True)
        with self.store.db:
            self.store.db.execute("UPDATE media_claims SET state='submitted' WHERE digest='sent'")
        self.store.acquire(resources_for(account), job)
        self.assertEqual(self.service.reconcile_leases(True, True)["released"], 1)
        self.assertEqual(self.store.checkpoint(job), {"done": ["login"]})
        self.assertEqual([(r["digest"], r["state"]) for r in self.store.media_history()], [("sent", "submitted")])
        self.assertEqual(self.store.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0], "interrupted")

    def test_recovery_snapshot_cannot_clear_newly_opened_session(self):
        account = self.account()
        self.store.acquire(resources_for(account), "manual:old")
        snapshot = self.store.lease_snapshots()[0]
        self.store.save_session("p1", "http://127.0.0.1:12345")
        self.assertFalse(self.store.release_idle_lease(snapshot, engine_idle=True))
        self.assertTrue(self.store.leases())

    def test_recovery_snapshot_cannot_clear_changed_resource_group(self):
        account = self.account()
        self.store.acquire(resources_for(account), "manual:old")
        snapshot = self.store.lease_snapshots()[0]
        self.store.acquire(["proxy:new"], "manual:old")
        self.assertFalse(self.store.release_idle_lease(snapshot, engine_idle=True))

    def test_cleanup_reservation_blocks_manual_adoption_and_monitor_release(self):
        account = self.account()
        self.store.acquire(resources_for(account), "manual:old")
        self.store.save_session("p1", "http://127.0.0.1:12345")
        snapshot = self.store.lease_snapshots()[0]
        self.assertTrue(self.store.claim_lease_cleanup(snapshot))
        try:
            job = self.store.new_job(account["key"], "login")
            self.assertFalse(self.store.adopt_manual(resources_for(account), job, account["key"]))
            self.assertFalse(self.store.externally_closed("p1", "http://127.0.0.1:12345"))
            self.assertFalse(self.store.release_idle_lease(snapshot))
        finally:
            self.store.end_lease_cleanup(snapshot["owner"])

    def test_cleanup_never_closes_intentional_manual_session(self):
        account = self.account()
        self.store.acquire(resources_for(account), "manual:old")
        self.store.save_session("p1", "http://127.0.0.1:12345")
        self.gpm.cdp_state.return_value = "open"
        snapshot = self.store.lease_snapshots()[0]
        self.assertFalse(self.service.cleanup_finished_lease(snapshot))
        self.gpm.close.assert_not_called()
        self.assertTrue(self.store.leases())
        self.assertEqual(self.store.closing_owners, set())

    def test_finished_automatic_session_is_closed_and_all_resources_released(self):
        account = self.account()
        job = self.store.new_job(account["key"], "full")
        self.store.job(job, "needs_manual", "OTP failed")
        self.store.acquire(resources_for(account), job)
        self.store.save_session("p1", "http://127.0.0.1:12345")
        self.assertTrue(self.service.cleanup_finished_lease(self.store.lease_snapshots()[0]))
        self.gpm.close.assert_called_once()
        self.assertEqual(self.store.leases(), [])
        self.assertEqual(self.store.sessions(), [])

    def test_failed_cleanup_does_not_unlock_a_still_running_browser(self):
        account = self.account()
        job = self.store.new_job(account["key"], "full")
        self.store.job(job, "completed")
        self.store.acquire(resources_for(account), job)
        self.store.save_session("p1", "http://127.0.0.1:12345")
        with patch("autotik.profiles.stop_profile", side_effect=AppError("Still open")):
            self.assertFalse(self.service.cleanup_finished_lease(self.store.lease_snapshots()[0]))
        self.assertTrue(self.store.leases())
        self.assertEqual(self.store.closing_owners, set())

    def test_failed_ready_does_not_close_existing_browser(self):
        account = self.account()
        self.gpm.ready.side_effect = AppError("offline")
        with self.assertRaises(AppError):
            self.service.open(account)
        self.gpm.close.assert_not_called()
        self.assertEqual(self.store.leases(), [])

    def test_delete_removes_account_immediately_and_finishes_gpm_request(self):
        account = self.account()
        self.gpm.profiles.side_effect = [[{"id": "p1", "name": "one"}], []]
        self.gpm.delete.side_effect = lambda profile: self.assertIsNone(self.store.account(account["key"]))
        result = self.service.delete(account)
        self.gpm.delete.assert_called_once_with("p1")
        self.assertIsNone(self.store.account(account["key"]))
        self.assertEqual(result, {"done": 1, "pending": 0})

    def test_empty_gpm_finishes_100_deletion_requests_with_one_listing(self):
        self.store.import_accounts([parse_account(f"gone{i}|gone{i}@example.com|pass") for i in range(100)])
        for i, account in enumerate(self.store.accounts()):
            self.store.update(account["key"], profile_id=f"gone-{i}")
            self.store.request_profile_delete(self.store.account(account["key"]), DEFAULT_SETTINGS)
        events = []
        self.assertEqual(self.service.process_deletions(progress=events.append), {"done": 100, "pending": 0})
        self.gpm.profiles.assert_called_once()
        self.gpm.close.assert_not_called()
        self.gpm.delete.assert_not_called()
        self.assertEqual(events[-1]["current"], 100)
        self.assertEqual(events[-1]["total"], 100)
        self.assertEqual(events[-1]["phase"], "absent")
        self.assertEqual(self.store.profile_deletion_requests(), [])

    def test_absent_profile_finishes_even_when_old_cdp_is_unreachable(self):
        account = self.account()
        self.store.acquire(["profile:p1"], "manual:old")
        self.store.save_session("p1", "http://127.0.0.1:12345")
        self.gpm.cdp_state.return_value = "unknown"
        self.gpm.close.side_effect = AppError("profile not found")
        self.assertEqual(self.service.delete(account), {"done": 1, "pending": 0})
        self.gpm.close.assert_not_called()
        self.assertTrue(self.store.leases())
        self.assertEqual(self.store.db.execute("SELECT state FROM profile_deletions").fetchone()[0], "done")

    def test_offline_batch_checks_connection_once_and_keeps_retry_requests(self):
        self.store.import_accounts(self.credentials)
        for account in self.store.accounts():
            self.store.request_profile_delete(account, DEFAULT_SETTINGS)
        self.gpm.detect.side_effect = AppError("offline")
        events = []
        self.assertEqual(self.service.process_deletions(progress=events.append), {"done": 0, "pending": 2})
        self.gpm.detect.assert_called_once()
        self.assertEqual(events[-1]["phase"], "waiting")
        self.assertEqual(events[-1]["current"], 2)

    def test_duplicate_profiles_report_each_actual_target(self):
        self.store.import_accounts(self.credentials[:1])
        self.store.request_profile_delete(self.store.accounts()[0], DEFAULT_SETTINGS)
        self.gpm.profiles.side_effect = [
            [{"id": "x", "name": "one"}, {"id": "y", "name": "one"}],
            [{"id": "y", "name": "one"}], []]
        events = []
        self.assertEqual(self.service.process_deletions(progress=events.append)["done"], 1)
        deleting = [v for v in events if v["phase"] == "deleting"]
        self.assertEqual([(v["current"], v["total"], v["name"]) for v in deleting],
                         [(1, 2, "one (x)"), (2, 2, "one (y)")])

    def test_gpm_delete_failure_keeps_background_request_not_account_row(self):
        account = self.account()
        self.gpm.profiles.return_value = [{"id": "p1", "name": "one"}]
        self.gpm.delete.side_effect = AppError("cannot delete")
        self.assertEqual(self.service.delete(account)["pending"], 1)
        self.assertIsNone(self.store.account(account["key"]))
        self.assertEqual(self.store.db.execute("SELECT state FROM profile_deletions").fetchone()[0], "pending")

    def test_change_proxy_never_sends_rotation_to_gpm(self):
        account = self.account()
        self.service.proxy(account, "proxy:8080:user:pass|https://rotate.example/token")
        self.gpm.update.assert_called_once_with("p1", proxy="proxy:8080:user:pass")
        self.assertTrue(self.store.account(account["key"])["proxy"].endswith("|https://rotate.example/token"))

    def test_error_after_create_recovers_new_id_without_second_post(self):
        def create(name, proxy, note, core_version=None):
            self.gpm.profiles.return_value = [{"id": "new", "name": name, "note": note}]
            raise AppError("Object reference not set")
        self.gpm.create.side_effect = create
        result = self.service.import_and_create(self.credentials[:1])
        self.assertEqual(result[0][1], "recovered")
        self.assertEqual(self.store.accounts()[0]["profile_id"], "new")
        self.gpm.create.assert_called_once()

    def test_legacy_null_note_can_reconcile_unique_new_id(self):
        def create(name, proxy, note, core_version=None):
            self.gpm.profiles.return_value = [{"id": "new", "name": name, "note": None}]
            self.gpm.profile.return_value = {"note": None}
            raise AppError("error after database write")
        self.gpm.create.side_effect = create
        self.service.import_and_create(self.credentials[:1])
        self.assertEqual(self.store.accounts()[0]["profile_id"], "new")

    def test_uncertain_creation_survives_restart_and_is_not_replayed(self):
        self.gpm.create.side_effect = AppError("unconfirmed")
        with self.assertRaises(AppError):
            self.service.import_and_create(self.credentials[:1])
        self.store.close()
        self.store = Store(Path(self.temp.name) / "test.db")
        self.service = Profiles(self.store, DEFAULT_SETTINGS, self.gpm)
        with self.assertRaises(AppError):
            self.service.ensure_profiles(self.store.accounts())
        self.assertEqual(self.gpm.create.call_count, 1)

    def test_preexisting_name_requires_explicit_recovery_instead_of_create(self):
        self.gpm.profiles.return_value = [{"id": "old", "name": "one"}]
        with self.assertRaises(AppError):
            self.service.import_and_create(self.credentials[:1])
        self.gpm.create.assert_not_called()
        self.assertEqual(self.service.recovery_candidates(self.store.accounts())[0][1], [{"id": "old", "name": "one"}])

    def test_multiple_new_matches_remain_unlinked(self):
        def create(name, proxy, note, core_version=None):
            self.gpm.profiles.return_value = [{"id": i, "name": name, "note": note} for i in ("x", "y")]
            raise AppError("ambiguous")
        self.gpm.create.side_effect = create
        with self.assertRaises(AppError):
            self.service.import_and_create(self.credentials[:1])
        self.assertEqual(self.store.accounts()[0]["profile_id"], "")

    def test_successful_delete_response_but_profile_remains_is_queued(self):
        account = self.account()
        self.gpm.profiles.return_value = [{"id": "p1", "name": "one"}]
        self.assertEqual(self.service.delete(account)["pending"], 1)
        self.assertIsNone(self.store.account(account["key"]))

    def test_already_closed_unowned_profile_can_be_deleted(self):
        account = self.account()
        self.gpm.profiles.side_effect = [[{"id": "p1", "name": "one"}], []]
        self.gpm.close.side_effect = AppError("not running")
        self.service.delete(account)
        self.gpm.delete.assert_called_once_with("p1")
        self.assertIsNone(self.store.account(account["key"]))

    def test_failed_close_of_owned_profile_never_deletes(self):
        account = self.account()
        self.gpm.profiles.return_value = [{"id": "p1", "name": "one"}]
        self.store.save_session("p1", "http://localhost:1234")
        self.gpm.close.side_effect = AppError("still running")
        self.assertEqual(self.service.delete(account)["pending"], 1)
        self.assertIsNone(self.store.account(account["key"]))
        self.gpm.delete.assert_not_called()

    def test_unlinked_uncertain_row_can_be_deleted_without_recovery(self):
        self.store.import_accounts(self.credentials[:1])
        account = self.store.accounts()[0]
        self.store.begin_creation(account["key"], "old-attempt", DEFAULT_SETTINGS["gpm_url"], [])
        result = self.service.delete(account)
        self.assertEqual(result["done"], 1)
        self.assertIsNone(self.store.account(account["key"]))
        self.assertIsNone(self.store.creation_attempt(account["key"]))

    def test_unlinked_row_deletes_all_unclaimed_same_name_profiles(self):
        self.store.import_accounts(self.credentials[:1]); account = self.store.accounts()[0]
        self.gpm.profiles.side_effect = [[{"id": "x", "name": "one"}, {"id": "y", "name": "one"}], [{"id": "y", "name": "one"}], []]
        self.assertEqual(self.service.delete(account)["done"], 1)
        self.assertEqual([c.args[0] for c in self.gpm.delete.call_args_list], ["x", "y"])
        self.assertIsNone(self.store.account(account["key"]))

    def test_offline_delete_survives_restart_and_finishes_when_gpm_returns(self):
        account = self.account()
        self.gpm.detect.side_effect = AppError("offline")
        self.assertEqual(self.service.delete(account)["pending"], 1)
        self.assertIsNone(self.store.account(account["key"]))
        self.store.close(); self.store = Store(Path(self.temp.name)/"test.db")
        self.service = Profiles(self.store, DEFAULT_SETTINGS, self.gpm)
        self.gpm.detect.side_effect = None
        self.gpm.profiles.side_effect = [[{"id": "p1", "name": "one"}], []]
        with patch("autotik.store.time.time", return_value=10**12):
            result = self.service.process_deletions()
        self.assertEqual(result["done"], 1)
        self.gpm.delete.assert_called_once_with("p1")

    def test_unlinked_delete_does_not_delete_a_profile_bound_to_another_account(self):
        self.store.import_accounts(self.credentials)
        accounts = self.store.accounts()
        self.store.update(accounts[1]["key"], profile_id="other-profile")
        self.gpm.profiles.return_value = [{"id": "other-profile", "name": "one"}]
        self.assertEqual(self.service.delete(accounts[0])["done"], 1)
        self.gpm.delete.assert_not_called()
        self.assertIsNotNone(self.store.account(accounts[1]["key"]))

    def test_explicit_retry_checks_gpm_then_replaces_old_attempt(self):
        self.store.import_accounts(self.credentials[:1])
        account = self.store.accounts()[0]
        self.store.begin_creation(account["key"], "old", DEFAULT_SETTINGS["gpm_url"], [], core_version="139.0.7258.139")
        self.gpm.create.return_value = {"id": "new"}
        self.service.retry_missing_profiles([account], confirmed=True)
        attempt = self.store.creation_attempt(account["key"])
        self.assertNotEqual(attempt["token"], "old")
        self.assertEqual(attempt["core_version"], "111.0.5563.50")
        self.assertEqual(attempt["state"], "linked")
        self.gpm.create.assert_called_once()

    def test_retry_without_confirmation_never_sends_create(self):
        self.store.import_accounts(self.credentials[:1])
        with self.assertRaises(AppError):
            self.service.retry_missing_profiles(self.store.accounts())
        self.gpm.create.assert_not_called()

    def test_retry_with_existing_profile_recovers_instead_of_creating(self):
        self.store.import_accounts(self.credentials[:1])
        account = self.store.accounts()[0]
        self.store.begin_creation(account["key"], "old", DEFAULT_SETTINGS["gpm_url"], [])
        self.gpm.profiles.return_value = [{"id": "already-created", "name": "one", "note": "old"}]
        self.service.retry_missing_profiles([account], confirmed=True)
        self.gpm.create.assert_not_called()
        self.assertEqual(self.store.account(account["key"])["profile_id"], "already-created")

    def test_failed_core_version_is_persisted(self):
        from autotik.gpm import GPMError
        self.gpm.create.side_effect = GPMError("rejected", kind="rejected")
        with self.assertRaises(AppError):
            self.service.import_and_create(self.credentials[:1])
        attempt = self.store.creation_attempt(self.store.accounts()[0]["key"])
        self.assertEqual((attempt["core_version"], attempt["state"], attempt["error_kind"]), ("111.0.5563.50", "rejected", "rejected"))

    def test_manual_external_close_releases_locks(self):
        account = self.account()
        self.gpm.start.return_value = "http://127.0.0.1:12345"
        self.service.open(account)
        self.assertTrue(self.store.externally_closed("p1", self.store.session("p1")))
        self.assertIsNone(self.store.session("p1"))
        self.assertEqual(self.store.leases(), [])

    def test_monitor_cannot_release_active_worker_or_changed_session(self):
        account = self.account()
        job = self.store.new_job(account["key"], "upload")
        self.store.job(job, "running")
        self.store.acquire(resources_for(account), job)
        self.store.save_session("p1", "http://127.0.0.1:12345")
        self.assertFalse(self.store.externally_closed("p1", "http://127.0.0.1:12345"))
        self.assertFalse(self.store.externally_closed("p1", "http://127.0.0.1:9999"))
        self.assertTrue(self.store.leases())

    def test_private_bootstrap_is_consumed_and_encrypted(self):
        self.store.close()
        root = Path(self.temp.name)
        (root / "mail-bootstrap.enc").write_text(SecretBox(root).seal("test_private_key"), encoding="ascii")
        self.store = Store(root / "test.db")
        self.assertEqual(self.store.settings()["mail_api_key"], "test_private_key")
        self.assertFalse((root / "mail-bootstrap.enc").exists())

    def test_machine_bootstrap_can_be_imported_by_application(self):
        self.store.close()
        root = Path(self.temp.name)
        (root / "mail-bootstrap-machine.enc").write_text(seal_machine("test_machine_key"), encoding="ascii")
        self.store = Store(root / "test.db")
        self.assertEqual(self.store.settings()["mail_api_key"], "test_machine_key")
        self.assertFalse((root / "mail-bootstrap-machine.enc").exists())

    def test_assigned_workflows_use_each_accounts_saved_choice(self):
        self.store.import_accounts(self.credentials)
        accounts = self.store.accounts()
        for i, account in enumerate(accounts):
            self.store.update(account["key"], profile_id=f"p{i}", workflow=("interact" if i == 0 else "upload"), proxy=f"host{i}:80:u:p")
        calls = []
        class TestEngine(Engine):
            def _worker(inner, account, job, mode, slot):
                calls.append((account["account_id"], mode))
                inner.store.release(job)
        engine = TestEngine(self.store, dict(DEFAULT_SETTINGS, threads=2), lambda *a: None, lambda: None)
        engine.start(self.store.accounts(), "assigned")
        engine.thread.join(5)
        self.assertEqual(sorted(calls), [("one", "interact"), ("two", "upload")])


class CoreTests(unittest.TestCase):
    def test_known_gpm_catalog_filters_disk_only_cores_and_maps_129(self):
        digest = next(iter(LEGACY_API_CATALOGS))
        with patch("autotik.cores.installation_digest", return_value=digest), patch("autotik.cores.installed_versions", return_value=["107.0.5304.8", "129.0.6668.59", "139.0.7258.139"]):
            self.assertEqual(api_versions(DEFAULT_SETTINGS, "legacy"), ["107.0.5304.8", "129.0.6533.73"])

    def test_catalog_rule_never_applies_to_a_different_gpm_binary(self):
        with patch("autotik.cores.installation_digest", return_value="unknown-build"), patch("autotik.cores.installed_versions", return_value=["139.0.7258.139"]):
            self.assertEqual(api_versions(DEFAULT_SETTINGS, "legacy"), ["139.0.7258.139"])

    def test_explicit_incompatible_core_never_sends_create(self):
        from test_core import Session
        http = Session([])
        gpm = GPM(dict(DEFAULT_SETTINGS, gpm_mode="legacy"), http)
        with patch.object(gpm, "available_cores", return_value=["129.0.6533.73"]):
            with self.assertRaises(AppError):
                gpm.create("fixture", core_version="129.0.6668.59")
        self.assertEqual(http.calls, [])

    def test_two_gpm_installations_do_not_launch_a_third_or_allow_mutation(self):
        with tempfile.TemporaryDirectory() as root:
            first, second = Path(root) / "main", Path(root) / "other"
            first.mkdir(); second.mkdir()
            (first / "GPMLogin.exe").touch()
            (first / "api_port.dat").write_text("19995")
            (second / "api_port.dat").write_text("19995")
            gpm = GPM(dict(DEFAULT_SETTINGS, gpm_mode="legacy", gpm_path=str(first / "GPMLogin.exe")))
            with patch("autotik.gpm.running_roots", return_value=[first, second]), patch.object(gpm, "_call", return_value={"success": True}), patch.object(gpm, "launch") as launch:
                with self.assertRaises(AppError):
                    gpm.ready()
                with self.assertRaises(AppError):
                    gpm.delete("never-delete")
                launch.assert_not_called()

    def test_create_accepts_legacy_created_id_and_string_id(self):
        from test_core import Session, Response
        for data in ({"created_id": "new"}, "new"):
            http = Session([Response({"success": True, "data": data})])
            gpm = GPM(dict(DEFAULT_SETTINGS, gpm_mode="legacy"), http)
            with patch("autotik.cores.installation_digest", return_value=None), patch("autotik.cores.installed_versions", return_value=["111.0.0.0"]):
                self.assertEqual(gpm.create("test")["id"], "new")

    def test_failed_delete_is_only_accepted_after_confirming_absence(self):
        from test_core import Session, Response
        from autotik.gpm import GPMError
        for rows in ([], [{"id": "p1"}]):
            http = Session([Response({"success": False, "data": None}), Response({"success": True, "data": rows})])
            gpm = GPM(dict(DEFAULT_SETTINGS, gpm_mode="legacy"), http)
            if rows:
                with self.assertRaises(GPMError):
                    gpm.delete("p1")
            else:
                gpm.delete("p1")
            self.assertEqual(sum('/delete/' in c[1] for c in http.calls), 1)

    def test_only_installed_chrome_executables_are_selected(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / "GPMLogin.exe").touch()
            for name in ("gpm_browser/chrome_111", "gpm_browser/chrome_139", "profiles/fake_999", "gpm_browser/firefox_888"):
                directory = root / name
                directory.mkdir(parents=True)
                (directory / "chrome.exe").touch()
            with patch("autotik.cores.running_roots", return_value=[]), patch("autotik.cores.file_version", side_effect=lambda p: p.parent.name.split("_")[-1] + ".0.0.0"):
                versions = installed_versions(dict(DEFAULT_SETTINGS, gpm_path=str(root / "GPMLogin.exe")), "legacy")
            self.assertEqual(versions, ["111.0.0.0", "139.0.0.0"])

    def test_remote_gpm_never_uses_local_cores(self):
        self.assertEqual(installed_versions(dict(DEFAULT_SETTINGS, gpm_url="http://gpm.remote:19995"), "legacy"), [])

    def test_create_ignores_old_static_version_and_picks_installed_core(self):
        from test_core import Session, Response
        for mode in ("legacy", "global"):
            http = Session([Response({"success": True, "data": {"id": "new"}})])
            gpm = GPM(dict(DEFAULT_SETTINGS, gpm_mode=mode, browser_version="999.0.0.0"), http)
            with patch("autotik.cores.installation_digest", return_value=None), patch("autotik.cores.installed_versions", return_value=["111.0.0.0", "139.0.0.0"]), patch("autotik.gpm.random.choice", return_value="139.0.0.0"):
                gpm.create("name", "proxy:80:u:p|https://rotate.example/")
            self.assertEqual(http.calls[0][2]["json"]["browser_version"], "139.0.0.0")
            self.assertEqual(http.calls[0][2]["json"]["raw_proxy"], "proxy:80:u:p")

    def test_cdp_timeout_is_not_treated_as_closed(self):
        http = MagicMock()
        http.get.side_effect = requests.Timeout()
        self.assertEqual(GPM(DEFAULT_SETTINGS, http).cdp_state("http://127.0.0.1:12345"), "unknown")
        http.get.side_effect = requests.ConnectionError(ConnectionRefusedError(10061, "refused"))
        self.assertEqual(GPM(DEFAULT_SETTINGS, http).cdp_state("http://127.0.0.1:12345"), "closed")


if __name__ == "__main__":
    unittest.main()
