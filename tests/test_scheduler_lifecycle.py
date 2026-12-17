"""Whole queues under proxy contention, repeated runs and browser-close failures."""
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from autotik.engine import Engine, resources_for
from autotik.models import DEFAULT_SETTINGS, AppError, parse_account, parse_proxy
from autotik.store import Store


class SchedulerLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "queue.db")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def accounts(self, count=100, proxies=9):
        self.store.import_accounts([parse_account(f"a{i}|a{i}@example.com|pass") for i in range(count)])
        for i, account in enumerate(self.store.accounts()):
            n = i % proxies
            self.store.update(account["key"], profile_id=f"p{i}",
                              proxy=f"proxy{n}:80:u:p|https://rotate.example/{n}")
        return self.store.accounts()

    def wait_finished(self, engine, seconds=10):
        engine.thread.join(seconds)
        if engine.running:
            engine.control.stopped.set()
            engine.thread.join(10)
            self.fail("Queue did not finish in time")

    def test_20_threads_9_proxies_run_all_100_twice_and_release_every_lock(self):
        accounts = self.accounts()
        guard, gate = threading.Lock(), threading.Event()
        active, seen, peaks, collisions = set(), [], [0], []
        positions = []
        class Workload(Engine):
            def _worker_run(inner, account, job, mode, slot):
                endpoint = parse_proxy(account["proxy"]).endpoint
                inner.store.job(job, "running")
                with guard:
                    if endpoint in active:
                        collisions.append(endpoint)
                    active.add(endpoint)
                    peaks[0] = max(peaks[0], len(active))
                    seen.append(account["key"])
                    positions.append(slot)
                    if len(active) == 9:
                        gate.set()
                try:
                    if not gate.wait(3):
                        raise AssertionError("Nine independent proxy groups were not filled")
                    time.sleep(.01)
                    if int(account["profile_id"][1:]) % 13 == 0:
                        raise AppError("Preparation failed for this profile")
                    inner.store.job(job, "completed")
                    inner.store.release(job)
                finally:
                    with guard:
                        active.remove(endpoint)
        engine = Workload(self.store, dict(DEFAULT_SETTINGS, threads=20), lambda *a: None, lambda: None)
        with patch("autotik.engine.stop_profile"):
            for _ in range(2):
                seen.clear(); positions.clear(); peaks[0] = 0; gate.clear()
                engine.start(accounts, "info")
                self.wait_finished(engine)
                self.assertCountEqual(seen, [a["key"] for a in accounts])
                self.assertEqual(peaks[0], 9)
                self.assertLessEqual(max(positions), 8)
                self.assertEqual(collisions, [])
                self.assertEqual(self.store.leases(), [])
                self.assertEqual(self.store.sessions(), [])
                self.assertEqual(engine.progress["processed"], 100)
                states = self.store.db.execute("SELECT state,count(*) FROM jobs WHERE run_id=? GROUP BY state", (engine.run_id,)).fetchall()
                self.assertEqual(sum(r[1] for r in states), 100)
                self.assertNotIn("blocked", {r[0] for r in states})

    def test_failed_shutdown_is_retried_then_waiting_profiles_continue(self):
        accounts = self.accounts(6, 2)
        starts, stop_attempts = [], []
        class Workload(Engine):
            def _worker_run(inner, account, job, mode, slot):
                starts.append(account["profile_id"])
                inner.store.job(job, "completed")
                if account["profile_id"] == "p0":
                    inner.store.save_session("p0", "http://127.0.0.1:12345")
                else:
                    inner.store.release(job)
        def close(client, pid, cdp):
            stop_attempts.append(pid)
            if len(stop_attempts) == 1:
                raise AppError("Temporary GPM close failure")
        engine = Workload(self.store, dict(DEFAULT_SETTINGS, threads=20), lambda *a: None, lambda: None)
        with patch("autotik.profiles.stop_profile", side_effect=close), patch("autotik.engine.CLEANUP_RETRY_SECONDS", .05):
            engine.start(accounts, "info")
            self.wait_finished(engine)
        self.assertCountEqual(starts, [a["profile_id"] for a in accounts])
        self.assertGreaterEqual(len(stop_attempts), 2)
        self.assertEqual(self.store.leases(), [])
        self.assertEqual(self.store.sessions(), [])

    def test_queue_waits_instead_of_discarding_selected_profiles(self):
        accounts = self.accounts(3, 1)
        holder = self.store.new_job(accounts[0]["key"], "full")
        self.store.job(holder, "completed")
        self.store.acquire(resources_for(accounts[0]), holder)
        self.store.save_session(accounts[0]["profile_id"], "http://127.0.0.1:12345")
        notified = threading.Event()
        engine = Engine(self.store, dict(DEFAULT_SETTINGS, threads=20), lambda *a: notified.set(), lambda: None)
        with patch("autotik.profiles.stop_profile", side_effect=AppError("Browser still open")):
            engine.start(accounts, "info")
            try:
                self.assertTrue(notified.wait(3))
                time.sleep(.3)
                self.assertTrue(engine.running)
                states = [r[0] for r in self.store.db.execute("SELECT state FROM jobs WHERE run_id=?", (engine.run_id,))]
                self.assertEqual(states, ["queued"] * 3)
                self.assertTrue(self.store.leases())
            finally:
                engine.control.stopped.set()
                engine.thread.join(5)
        self.assertFalse(engine.running)

    def test_old_completed_run_is_cleaned_before_reusing_its_proxy(self):
        accounts = self.accounts(3, 1)
        old = self.store.new_job(accounts[0]["key"], "full")
        self.store.job(old, "completed")
        self.store.acquire(resources_for(accounts[0]), old)
        self.store.save_session(accounts[0]["profile_id"], "http://127.0.0.1:12345")
        starts = []
        class Workload(Engine):
            def _worker_run(inner, account, job, mode, slot):
                starts.append(account["key"])
                inner.store.job(job, "completed")
                inner.store.release(job)
        with patch("autotik.profiles.stop_profile") as close, patch("autotik.engine.cleanup_posted_videos", side_effect=AppError("Old media unavailable")):
            engine = Workload(self.store, dict(DEFAULT_SETTINGS, threads=20), lambda *a: None, lambda: None)
            engine.start(accounts, "info")
            self.wait_finished(engine)
        close.assert_called_once()
        self.assertCountEqual(starts, [a["key"] for a in accounts])
        self.assertEqual(self.store.leases(), [])

    def test_same_ip_port_different_credentials_run_in_parallel(self):
        accounts = self.accounts(9, 3)
        configs = ["gateway.example:8080:user-a:demo-pass-a", "gateway.example:8080:user-b:demo-pass-a",
                   "gateway.example:8080:user-a:demo-pass-b"]
        for i, account in enumerate(accounts):
            self.store.update(account["key"], proxy=configs[i % 3])
        accounts = self.store.accounts()
        guard, gate = threading.Lock(), threading.Event()
        active, started, errors, peak = set(), [], [], [0]
        class Workload(Engine):
            def _worker_run(inner, account, job, mode, slot):
                identity = parse_proxy(account["proxy"]).identity
                inner.store.job(job, "running")
                with guard:
                    if identity in active:
                        errors.append(identity)
                    active.add(identity)
                    started.append(account["key"])
                    peak[0] = max(peak[0], len(active))
                    if len(active) == 3:
                        gate.set()
                try:
                    self.assertTrue(gate.wait(3))
                    time.sleep(.01)
                    inner.store.job(job, "completed")
                finally:
                    with guard:
                        active.remove(identity)
                    inner.store.release(job)
        engine = Workload(self.store, dict(DEFAULT_SETTINGS, threads=20), lambda *a: None, lambda: None)
        with patch("autotik.engine.stop_profile"):
            engine.start(accounts, "info")
            self.wait_finished(engine)
        self.assertEqual(peak[0], 3)
        self.assertEqual(errors, [])
        self.assertCountEqual(started, [a["key"] for a in accounts])
        self.assertEqual(self.store.leases(), [])
