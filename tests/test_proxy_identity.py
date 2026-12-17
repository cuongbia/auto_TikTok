"""Credential-aware proxy identity and upgrades from the endpoint-only inventory."""
from pathlib import Path
import tempfile
import unittest

from autotik.models import parse_account, parse_proxy
from autotik.store import Store


class ProxyIdentityTests(unittest.TestCase):
    def test_username_and_password_each_distinguish_same_gateway(self):
        a = parse_proxy("gateway.example:8080:user-a:demo-pass-a")
        b = parse_proxy("gateway.example:8080:user-b:demo-pass-a")
        c = parse_proxy("gateway.example:8080:user-a:demo-pass-b")
        self.assertEqual(a.endpoint, b.endpoint)
        self.assertEqual(a.endpoint, c.endpoint)
        self.assertEqual(len({a.locks[0], b.locks[0], c.locks[0]}), 3)
        for key in a.locks:
            self.assertNotIn("user-a", key)
            self.assertNotIn("demo-pass-a", key)

    def test_host_and_port_normalize_but_credentials_keep_case(self):
        a = parse_proxy("GATEWAY.example:08080:User:PaSs")
        self.assertEqual(a.identity, parse_proxy("gateway.example:8080:User:PaSs").identity)
        self.assertNotEqual(a.identity, parse_proxy("gateway.example:8080:user:PaSs").identity)
        self.assertNotEqual(a.identity, parse_proxy("gateway.example:8080:User:pass").identity)

    def test_exact_credentials_still_share_a_lock_and_shared_rotation_is_preserved(self):
        a = parse_proxy("gateway.example:8080:user-a:demo-pass|https://rotate.example/shared")
        b = parse_proxy("gateway.example:8080:user-b:demo-pass|https://rotate.example/shared")
        self.assertNotEqual(a.locks[0], b.locks[0])
        self.assertEqual(a.locks[1], b.locks[1])
        self.assertEqual(a.locks[0], parse_proxy(a.raw).locks[0])

    def test_display_distinguishes_users_and_password_variants_without_exposing_passwords(self):
        a = parse_proxy("gateway.example:8080:user-a:demo-pass-a")
        b = parse_proxy("gateway.example:8080:user-a:demo-pass-b")
        self.assertNotEqual(a.display_name, b.display_name)
        self.assertIn("user-a", a.display_name)
        self.assertNotIn("demo-pass-a", a.display_name)


class ProxyInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "test.db"
        self.store = Store(self.path)
        self.a = parse_proxy("gateway.example:8080:user-a:demo-pass-a")
        self.b = parse_proxy("gateway.example:8080:user-b:demo-pass-a")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_inventory_retains_all_credential_variants_after_restart(self):
        c = parse_proxy("gateway.example:8080:user-a:demo-pass-b")
        self.store.add_proxies([self.a, self.b, c, self.a])
        self.store.close()
        self.store = Store(self.path)
        self.assertCountEqual([p.raw for p in self.store.proxies()], [self.a.raw, self.b.raw, c.raw])
        self.assertTrue(self.store.acquire(["profile:a"] + self.a.locks, "a"))
        self.assertTrue(self.store.acquire(["profile:b"] + self.b.locks, "b"))
        self.assertFalse(self.store.acquire(["profile:c"] + self.a.locks, "c"))

    def legacy_database(self, orphan=False):
        self.store.import_accounts([parse_account("a|a@example.com|pass"), parse_account("b|b@example.com|pass")])
        for account, spec, pid in zip(self.store.accounts(), (self.a, self.b), ("pa", "pb")):
            self.store.update(account["key"], profile_id=pid, proxy=spec.raw)
        with self.store.db:
            self.store.db.execute("DELETE FROM schema_migrations WHERE name='proxy_credentials_v2'")
            self.store.db.execute("DELETE FROM proxies")
            # v0.4.5 overwrote user-a with user-b because both had the same endpoint key.
            self.store.db.execute("INSERT INTO proxies VALUES(?,?)", (self.b.endpoint, self.store.vault.seal(self.b.raw)))
        self.store.acquire(["profile:unknown" if orphan else "profile:pa", "proxy:" + self.a.endpoint], "manual:legacy")
        self.store.close()
        self.store = Store(self.path)

    def test_upgrade_restores_overwritten_proxy_from_account_and_migrates_owned_lock(self):
        self.legacy_database()
        self.assertCountEqual([p.raw for p in self.store.proxies()], [self.a.raw, self.b.raw])
        locks = {r["resource"] for r in self.store.leases()}
        self.assertIn(self.a.locks[0], locks)
        self.assertNotIn("proxy:" + self.a.endpoint, locks)
        self.assertTrue(self.store.acquire(["profile:new-b"] + self.b.locks, "new-b"))
        self.assertFalse(self.store.acquire(["profile:new-a"] + self.a.locks, "new-a"))
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(len(self.store.proxies()), 2)

    def test_unidentified_legacy_owner_is_kept_until_its_session_is_recovered(self):
        self.legacy_database(orphan=True)
        self.assertFalse(self.store.acquire(["profile:new-b"] + self.b.locks, "new-b"))
        self.assertIn("proxy:" + self.b.endpoint, self.store.conflict_resources(self.b.locks))

    def test_rotation_variants_do_not_overwrite_each_other(self):
        a = parse_proxy(self.a.raw + "|https://rotate.example/one")
        b = parse_proxy(self.a.raw + "|https://rotate.example/two")
        self.store.add_proxies([a, b])
        self.assertEqual(len(self.store.proxies()), 2)
        self.assertEqual(a.locks[0], b.locks[0])
