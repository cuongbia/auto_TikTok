import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from autotik.engine import resources_for
from autotik.models import AppError, DEFAULT_SETTINGS, parse_account
from autotik.profiles import Profiles
from autotik.store import Store

LINE = "demo|demo@example.com|example_password"


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.store = Store(Path(self.root.name) / "test.db")
        self.addCleanup(self.store.close)
        self.store.import_accounts([parse_account(LINE)])
        key = self.store.accounts()[0]["key"]
        self.store.update(key, profile_id="p1", profile_name="demo", proxy="host.example:8080:u:p")
        self.account = self.store.accounts()[0]


class TrashTests(Base):
    def test_restore_brings_back_the_same_account_and_profile(self):
        self.assertEqual(self.store.move_to_trash([self.account["key"]]), 1)
        self.assertEqual(self.store.accounts(), [])
        self.assertEqual(self.store.profile_deletion_requests(), [])
        self.assertEqual(self.store.trashed_profile_ids(), {"p1"})
        self.assertEqual(self.store.restore_from_trash([self.account["key"]]), 1)
        restored = self.store.accounts()[0]
        for field in ("key", "email", "password", "profile_id", "proxy"):
            self.assertEqual(restored[field], self.account[field])
        self.assertEqual(self.store.trash(), [])

    def test_import_is_refused_while_the_account_is_in_the_trash(self):
        self.store.move_to_trash([self.account["key"]])
        with self.assertRaises(AppError):
            self.store.import_accounts([parse_account(LINE)])

    def test_permanent_delete_queues_the_gpm_profile(self):
        self.store.move_to_trash([self.account["key"]])
        self.assertEqual(self.store.purge_from_trash([self.account["key"]], DEFAULT_SETTINGS), 1)
        self.assertEqual(self.store.trash(), [])
        self.assertEqual([r["profile_id"] for r in self.store.profile_deletion_requests()], ["p1"])


class StuckLeaseTests(Base):
    def lease(self):
        self.assertTrue(self.store.acquire(resources_for(self.account), "job-x"))
        return self.store.lease_snapshots()[0]

    def test_failed_close_is_released_only_after_the_grace_period(self):
        gpm = MagicMock()
        gpm.processes = {}
        gpm.close.side_effect = AppError("not running")
        snapshot = self.lease()
        snapshot["mode"] = "full"
        with patch.object(self.store, "lease_snapshots", return_value=[snapshot]):
            service = Profiles(self.store, DEFAULT_SETTINGS, gpm)
            with patch("autotik.profiles.time.monotonic", return_value=1000):
                self.assertFalse(service.cleanup_finished_lease(snapshot))
            self.assertTrue(self.store.leases())
            with patch("autotik.profiles.time.monotonic", return_value=1200):
                self.assertTrue(service.cleanup_finished_lease(snapshot))
        self.assertEqual(self.store.leases(), [])

    def test_unreachable_gpm_keeps_the_lease(self):
        gpm = MagicMock()
        gpm.processes = {}
        gpm.close.side_effect = gpm.profiles.side_effect = AppError("offline")
        snapshot = self.lease()
        snapshot["mode"] = "full"
        with patch.object(self.store, "lease_snapshots", return_value=[snapshot]):
            service = Profiles(self.store, DEFAULT_SETTINGS, gpm)
            for now in (1000, 5000):
                with patch("autotik.profiles.time.monotonic", return_value=now):
                    self.assertFalse(service.cleanup_finished_lease(snapshot))
        self.assertTrue(self.store.leases())


if __name__ == "__main__":
    unittest.main()
