import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from autotik.models import DEFAULT_SETTINGS, parse_account
from autotik.profiles import Profiles
from autotik.store import Store


class GpmSyncTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(Path(root.name) / "test.db")
        self.addCleanup(self.store.close)
        self.gpm = MagicMock()

    def sync(self, *profiles):
        self.gpm.profiles.return_value = list(profiles)
        return Profiles(self.store, DEFAULT_SETTINGS, self.gpm).sync_from_gpm()

    def test_relinks_by_exact_name_and_never_touches_gpm(self):
        self.store.import_accounts([parse_account("a|a@example.com|pw"), parse_account("b|b@example.com|pw")])
        first = self.store.accounts()[0]["key"]
        self.store.update(first, profile_id="old-machine-id")
        result = self.sync({"id": "n1", "name": "a", "raw_proxy": "host.example:8080:u:p"})
        a, b = self.store.accounts()
        self.assertEqual((a["profile_id"], a["proxy"]), ("n1", "host.example:8080:u:p"))
        self.assertEqual((result["linked"], result["unmatched"], b["profile_id"]), (1, ["b"], ""))
        self.gpm.create.assert_not_called()
        self.gpm.delete.assert_not_called()

    def test_duplicate_names_are_not_guessed_or_added_again(self):
        self.store.import_accounts([parse_account("a|a@example.com|pw")])
        result = self.sync({"id": "1", "name": "a"}, {"id": "2", "name": "a"})
        self.assertEqual((result["linked"], result["new"]), (0, []))

    def test_unknown_profiles_are_listed_then_completed_by_import(self):
        result = self.sync({"id": "p9", "name": "old", "raw_proxy": "host.example:8080:u:p"})
        self.assertEqual(self.store.add_gpm_accounts(result["new"]), 1)
        self.assertEqual(self.store.add_gpm_accounts(result["new"]), 0)
        self.store.import_accounts([parse_account("old|old@example.com|pw")])
        rows = self.store.accounts()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["email"], rows[0]["password"], rows[0]["profile_id"], rows[0]["proxy"]),
                         ("old@example.com", "pw", "p9", "host.example:8080:u:p"))


if __name__ == "__main__":
    unittest.main()
