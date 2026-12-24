"""Account/profile lifecycle shared by table buttons and context actions."""
import uuid
import json
import time
from concurrent.futures import ThreadPoolExecutor
from .engine import resources_for
from .gpm import GPM
from .models import AppError, parse_proxy
from .lifecycle import stop_profile
from .processes import terminate_process

# Longer than GPM's 90s start timeout, so a slow open is never mistaken for a dead lease.
LEASE_FORCE_SECONDS = 180


class Profiles:
    def __init__(self, store, settings, gpm=None):
        self.store, self.settings = store, settings
        self.gpm = gpm or GPM(settings)
        self.injected_gpm = gpm is not None

    def import_and_create(self, credentials):
        self.store.import_accounts(credentials)
        emails = {c.email.lower() for c in credentials}
        return self.ensure_profiles([a for a in self.store.accounts() if a["email"].lower() in emails])

    def reconcile_leases(self, confirmed_closed=False, engine_idle=False):
        result = {"released": 0, "kept": 0}
        snapshots = self.store.lease_snapshots()
        endpoints = {s["cdp"] for item in snapshots if not item["active"] or engine_idle for s in item["sessions"]}
        def inspect(cdp):
            client = self.gpm if self.injected_gpm else GPM(self.settings)
            process = next((json.loads(s["process"]) for item in snapshots for s in item["sessions"]
                            if s["cdp"] == cdp and s.get("process")), None)
            return cdp, client.cdp_state(cdp, process) if process else client.cdp_state(cdp)
        # Old machines can leave many unreachable addresses; avoid serial timeouts.
        with ThreadPoolExecutor(max_workers=8) as pool:
            observed = dict(pool.map(inspect, endpoints))
        for snapshot in snapshots:
            if snapshot["active"] and not engine_idle:
                result["kept"] += 1
                continue
            profiles = [r[8:] for r in snapshot["resources"] if r.startswith("profile:")]
            states = [observed[s["cdp"]] for s in snapshot["sessions"]]
            unknown = len(snapshot["sessions"]) != len(profiles) or any(s != "closed" for s in states)
            if "open" in states or (unknown and not confirmed_closed):
                result["kept"] += 1
                continue
            if self.store.release_idle_lease(snapshot, engine_idle=engine_idle):
                result["released"] += 1
            else:
                result["kept"] += 1
        return result

    def cleanup_finished_lease(self, snapshot):
        """Finish a previous automatic task without closing an intentional manual session."""
        if not self.store.claim_lease_cleanup(snapshot):
            return False
        try:
            sessions = {s["profile_id"]: s["cdp"] for s in snapshot["sessions"]}
            processes = {s["profile_id"]: json.loads(s["process"]) for s in snapshot["sessions"] if s.get("process")}
            profiles = [r[8:] for r in snapshot["resources"] if r.startswith("profile:")]
            manual = snapshot["mode"] == "manual" or snapshot["owner"].startswith("manual:")
            for pid in profiles:
                cdp = sessions.get(pid)
                if manual:
                    process = processes.get(pid)
                    if (not cdp and not process) or (self.gpm.cdp_state(cdp, process) if process else self.gpm.cdp_state(cdp)) != "closed":
                        return self._force_release(snapshot, sessions, processes, manual)
                else:
                    process = processes.get(pid)
                    if process:
                        stop_profile(self.gpm, pid, cdp, process)
                    else:
                        stop_profile(self.gpm, pid, cdp)
            return self.store.release_idle_lease(snapshot, finishing_cleanup=True)
        except Exception:
            try:
                return self._force_release(snapshot, sessions, processes, manual)
            except Exception:
                return False
        finally:
            self.store.end_lease_cleanup(snapshot["owner"])

    def _force_release(self, snapshot, sessions, processes, manual):
        """Last resort for a lease that can never be confirmed closed, so the proxy is not held forever."""
        owner = snapshot["owner"]
        since = self.store.cleanup_failures.setdefault(owner, time.monotonic())
        if time.monotonic() - since < LEASE_FORCE_SECONDS:
            return False
        for pid in (r[8:] for r in snapshot["resources"] if r.startswith("profile:")):
            cdp, process = sessions.get(pid), processes.get(pid)
            if not cdp and not process:
                # Failed open/close left nothing to inspect: require a reachable GPM.
                self.gpm.profiles()
                continue
            state = self.gpm.cdp_state(cdp, process) if process else self.gpm.cdp_state(cdp)
            if state == "closed":
                continue
            # An open manual window is intentional and is never killed.
            if manual:
                return False
            if state == "open" and not (process and terminate_process(process)):
                return False
        if not self.store.release_idle_lease(snapshot, finishing_cleanup=True):
            return False
        self.store.record_error(snapshot["account_key"], "close",
                                "Không đóng được Chrome theo cách thường; đã tự gỡ khóa profile/proxy")
        return True

    def close_trashed(self, accounts):
        """Best effort: close browsers of accounts that were just moved to the trash."""
        for account in accounts:
            if account["profile_id"] and self.store.session(account["profile_id"]):
                try:
                    self.close(account)
                except Exception:
                    pass  # A running worker closes its own browser after cancellation.

    def ensure_profiles(self, accounts):
        self.gpm.ready()
        profiles = self.gpm.profiles()
        outcomes = []
        for saved in accounts:
            account = self.store.account(saved["key"])
            if not account:
                continue
            if self.store.profile_deletion_pending(account["account_id"], self.settings["gpm_url"]):
                raise AppError("Profile cũ đang được xóa khỏi GPM. Đợi hoàn tất xóa trước khi tạo lại tài khoản này.")
            if account["profile_id"]:
                outcomes.append((account["key"], "existing"))
                continue
            attempt = self.store.creation_attempt(account["key"])
            if attempt:
                profile = self._reconcile(account, attempt, profiles)
                if not profile:
                    raise AppError("Có lần tạo profile chưa rõ kết quả. Dùng chuột phải > Khôi phục liên kết profile; app không tự tạo thêm bản trùng.")
                self.store.link_created_profile(account["key"], profile["id"], self._name(profile))
                outcomes.append((account["key"], "recovered"))
                continue
            if any(self._name(p) == account["account_id"] for p in profiles):
                raise AppError("GPM đã có profile trùng tên tài khoản. Dùng Khôi phục liên kết profile để chọn đúng profile, tránh tạo trùng.")
            token = "auto_TikTok:" + uuid.uuid4().hex
            before_ids = [str(p["id"]) for p in profiles]
            core = self.gpm.select_core()
            if not self.store.begin_creation(account["key"], token, self.settings["gpm_url"].rstrip("/"), before_ids, core_version=core):
                continue
            if not self.store.creation_started(account["key"]):
                continue
            try:
                if self.store.account(account["key"]) is None:
                    continue
                profile = self.gpm.create(account["account_id"], account["proxy"], note=token, core_version=core)
                if self.store.account(account["key"]) is None:
                    continue
                if str(profile["id"]) in before_ids:
                    raise AppError("GPM trả ID đã tồn tại trước lần tạo; chưa gắn vào tài khoản.")
                self.store.link_created_profile(account["key"], profile["id"], account["account_id"])
                profiles.append(dict(profile, name=account["account_id"]))
                outcomes.append((account["key"], "created"))
            except AppError as exc:
                if self.store.account(account["key"]) is None:
                    continue
                try:
                    profiles = self.gpm.profiles()
                    recovered = self._reconcile(account, self.store.creation_attempt(account["key"]), profiles)
                    if recovered:
                        self.store.link_created_profile(account["key"], recovered["id"], self._name(recovered))
                        outcomes.append((account["key"], "recovered"))
                        continue
                except AppError:
                    pass
                self.store.failed_creation(account["key"], getattr(exc, "kind", "uncertain"))
                self.store.update(account["key"], status="Tạo profile chưa được xác nhận; kiểm tra GPM trước khi thử lại")
                # No automatic replay of an ambiguous create operation.
                raise
            finally:
                self.store.creation_finished(account["key"])
        return outcomes

    def retry_missing_profiles(self, accounts, confirmed=False):
        if not confirmed:
            raise AppError("Cần xác nhận đối chiếu và thử tạo lại profile.")
        self.gpm.ready()
        profiles = self.gpm.profiles()
        for account in accounts:
            current = self.store.account(account["key"])
            if current["profile_id"]:
                continue
            attempt = self.store.creation_attempt(current["key"])
            if not attempt:
                continue
            recovered = self._reconcile(current, attempt, profiles)
            if recovered:
                self.store.link_created_profile(current["key"], recovered["id"], self._name(recovered))
                continue
            if any(self._name(p) == current["account_id"] for p in profiles):
                raise AppError("GPM có profile trùng tên chưa xác định. Khôi phục liên kết trước; chưa tạo thêm.")
            self.store.clear_creation_after_check(current["key"], attempt["token"])
        return self.ensure_profiles(accounts)

    @staticmethod
    def _name(profile):
        return profile.get("name") or profile.get("profile_name") or ""

    def _reconcile(self, account, attempt, profiles):
        if attempt["endpoint"] != self.settings["gpm_url"].rstrip("/"):
            raise AppError("Local API đã đổi so với lần tạo. Kiểm tra đúng GPM trước khi khôi phục.")
        before = set(json.loads(attempt["before_ids"]))
        candidates = []
        claimed = {a["profile_id"] for a in self.store.accounts() if a["profile_id"]} | self.store.trashed_profile_ids()
        for profile in profiles:
            if str(profile["id"]) in before | claimed or self._name(profile) != account["account_id"]:
                continue
            note = profile.get("note")
            if note is None:
                note = self.gpm.profile(profile["id"]).get("note")
            # Legacy GPM drops note on create. Its fallback is a unique exact name
            # absent before the recorded request and a new, unclaimed ID; never
            # match an old profile or choose among duplicate results.
            if note == attempt["token"] or note in (None, ""):
                candidates.append(profile)
        return candidates[0] if len(candidates) == 1 else None

    def recovery_candidates(self, accounts):
        self.gpm.ready()
        profiles = self.gpm.profiles()
        claimed = {a["profile_id"] for a in self.store.accounts() if a["profile_id"]}
        claimed.update(self.store.deleting_profile_ids(self.settings["gpm_url"]))
        claimed.update(self.store.trashed_profile_ids())
        return [(a, [{"id": str(p["id"]), "name": self._name(p)} for p in profiles
                     if str(p["id"]) not in claimed and self._name(p) == a["account_id"]])
                for a in accounts if not a["profile_id"] and not self.store.profile_deletion_pending(a["account_id"], self.settings["gpm_url"])]

    def sync_from_gpm(self):
        """Relink accounts to the profiles of this machine's GPM. Never creates or deletes a GPM profile.

        Returns counts plus the GPM profiles that no account in the app uses.
        """
        self.gpm.ready()
        profiles = {str(p["id"]): p for p in self.gpm.profiles()}
        accounts = self.store.accounts()
        leased = {r["resource"][8:] for r in self.store.leases() if r["resource"].startswith("profile:")}
        reserved = self.store.trashed_profile_ids() | self.store.deleting_profile_ids(self.settings["gpm_url"])
        claimed = {a["profile_id"] for a in accounts if a["profile_id"] in profiles}
        by_name = {}
        for pid, profile in profiles.items():
            if pid not in claimed | reserved:
                by_name.setdefault(self._name(profile), []).append(pid)
        names = [a["account_id"] for a in accounts]
        result = {"linked": 0, "updated": 0, "unmatched": []}
        for account in accounts:
            pid = account["profile_id"]
            if pid not in profiles:
                # Only an unambiguous exact name is safe to link automatically.
                candidates = by_name.get(account["account_id"], [])
                if pid in leased or len(candidates) != 1 or names.count(account["account_id"]) != 1:
                    result["unmatched"].append(account["account_id"])
                    continue
                pid = candidates[0]
                self.store.relink_profile(account["key"], pid, self._name(profiles[pid]))
                claimed.add(pid)
                result["linked"] += 1
            else:
                name = self._name(profiles[pid]) or pid
                if name != account["profile_name"]:
                    self.store.update(account["key"], profile_name=name)
                    result["updated"] += 1
            proxy = self._proxy_of(profiles[pid])
            if proxy and not account["proxy"]:
                self.store.update(account["key"], proxy=proxy)
        # A name already used by an app account or a trashed one is not a new account.
        known = set(names) | {e["account_id"] for e in self.store.trash()}
        result["new"] = [{"id": pid, "name": self._name(p) or pid, "proxy": self._proxy_of(p)}
                         for pid, p in profiles.items()
                         if pid not in claimed | reserved and self._name(p) not in known]
        return result

    @staticmethod
    def _proxy_of(profile):
        raw = str(profile.get("raw_proxy") or "").strip()
        for scheme in ("http://", "https://"):
            if raw.lower().startswith(scheme):
                raw = raw[len(scheme):]
        try:
            return parse_proxy(raw, allow_empty=True).raw
        except AppError:
            return ""

    def open(self, account, slot=0):
        if not account["profile_id"]:
            raise AppError("Tài khoản chưa có profile. Nhập lại tài khoản để tạo profile.")
        owner = "manual:" + uuid.uuid4().hex
        if not self.store.acquire(resources_for(account), owner):
            raise AppError("Profile hoặc proxy đang được sử dụng.")
        attempted = False
        try:
            self.gpm.ready()
            attempted = True
            cdp = self.gpm.start(account["profile_id"], slot)
            identity = self.gpm.processes.get(str(account["profile_id"]))
            if not identity and not self.injected_gpm:
                from .browser import cdp_process
                try:
                    identity = cdp_process(cdp)
                except Exception:
                    # A missing PID only disables native reflow. Keep the launched profile.
                    pass
            self.store.save_session(account["profile_id"], cdp, identity)
            self.store.update(account["key"], status="Profile đang mở")
        except Exception:
            if not attempted:
                self.store.release(owner)
                raise
            try:
                self.gpm.close(account["profile_id"])
                self.store.release(owner)
            except Exception:
                identity = self.gpm.processes.get(str(account["profile_id"]))
                if isinstance(identity, dict):
                    self.store.save_session(account["profile_id"], "", identity)
                self.store.update(account["key"], status="Chưa xác nhận mở/đóng profile; cần kiểm tra")
            raise

    def close(self, account):
        profile_id = account["profile_id"]
        leases = self.store.leases()
        owners = {r["owner"] for r in leases if r["resource"] == "profile:" + profile_id}
        with self.store.guard:
            for owner in owners:
                row = self.store.db.execute("SELECT state FROM jobs WHERE id=?", (owner,)).fetchone()
                if row and row[0] in ("running", "queued", "update_wait"):
                    raise AppError("Profile đang chạy tác vụ; dừng tác vụ trước khi đóng.")
        stop_profile(self.gpm, profile_id, self.store.session(profile_id), self.store.session_process(profile_id))
        self.store.remove_session(profile_id)
        for owner in owners:
            self.store.release(owner)
            self.store.job(owner, "closed", "Đã đóng profile")
        self.store.update(account["key"], status="Profile đã đóng")

    def delete(self, account):
        request = self.store.request_profile_delete(account, self.settings)
        return self.process_deletions([request])

    def process_deletions(self, request_ids=None, busy_accounts=(), progress=None):
        result = {"done": 0, "pending": 0}
        requests = self.store.profile_deletion_requests(request_ids)
        snapshots = {}
        completed, total = 0, len(requests)
        def report(request, phase, name=None, finished=False):
            if progress:
                progress({"current": completed if finished else completed + 1,
                          "total": total, "completed": completed, "phase": phase,
                          "name": name or request["profile_name"] or request["account_id"] or request["profile_id"]})
        for request in requests:
            targets, request_completed = [], 0
            report(request, "checking")
            if request["account_key"] in busy_accounts or not self.store.claim_profile_deletion(request):
                result["pending"] += 1
                completed += 1
                report(request, "waiting", finished=True)
                continue
            settings = dict(self.settings, gpm_url=request["endpoint"], gpm_path=request["gpm_path"], gpm_mode=request["gpm_mode"])
            same_target = all(settings[k] == self.settings.get(k, "") for k in ("gpm_url", "gpm_path", "gpm_mode"))
            try:
                target = (request["endpoint"], request["gpm_path"], request["gpm_mode"])
                if target not in snapshots:
                    try:
                        client = self.gpm if self.injected_gpm or same_target else GPM(settings)
                        client.detect()
                        client.check_target()
                        snapshots[target] = (client, client.profiles())
                    except Exception as exc:
                        # An unavailable API must not cost one timeout per queued row.
                        snapshots[target] = exc
                if isinstance(snapshots[target], Exception):
                    raise snapshots[target]
                client, profiles = snapshots[target]
                excluded = set(json.loads(request["excluded_ids"]))
                currently_bound = {a["profile_id"] for a in self.store.accounts() if a["profile_id"]} | self.store.trashed_profile_ids()
                if request["profile_id"] and request["profile_id"] in currently_bound:
                    raise AppError("Profile đã được gắn sang tài khoản khác; chưa xóa profile ngoài phạm vi đã chọn")
                excluded.update(currently_bound)
                names = {request["account_id"], request["profile_name"]} - {""}
                targets = [p for p in profiles if str(p["id"]) == request["profile_id"]
                           or (str(p["id"]) not in excluded and self._name(p) in names)]
                total += max(0, len(targets) - 1)
                for profile in targets:
                    pid = str(profile["id"])
                    display = f"{self._name(profile)} ({pid})" if self._name(profile) else pid
                    report(request, "deleting", display)
                    cdp = self.store.session(pid)
                    owners = {r["owner"] for r in self.store.leases() if r["resource"] == "profile:" + pid}
                    try:
                        process = self.store.session_process(pid)
                        if process:
                            client.close(pid, cdp=cdp, process=process)
                        else:
                            client.close(pid, cdp=cdp)
                    except AppError:
                        if cdp and client.cdp_state(cdp) != "closed":
                            raise
                    client.delete(pid)
                    remaining = client.profiles()
                    snapshots[target] = (client, remaining)
                    if any(str(p["id"]) == pid for p in remaining):
                        raise AppError("GPM chưa hoàn tất xóa; yêu cầu được giữ để tiếp tục tự động")
                    self.store.remove_session(pid)
                    for owner in owners:
                        self.store.release(owner)
                    completed += 1
                    request_completed += 1
                    report(request, "deleted", display, finished=True)
                pid = request["profile_id"]
                if pid and not any(str(p["id"]) == pid for p in targets):
                    cdp = self.store.session(pid)
                    # The successful listing already proves the GPM profile is gone.
                    # A stale/unreachable CDP endpoint must not keep deletion pending.
                    # Keep any uncertain browser lease for the separate session monitor.
                    if not cdp or client.cdp_state(cdp) == "closed":
                        self.store.remove_session(pid)
                        owners = {r["owner"] for r in self.store.leases() if r["resource"] == "profile:" + pid}
                        for owner in owners:
                            self.store.release(owner)
                self.store.profile_deletion_result(request["id"], True)
                result["done"] += 1
                if not targets:
                    completed += 1
                    report(request, "absent", finished=True)
            except Exception:
                self.store.profile_deletion_result(request["id"], False, "Chờ GPM kết nối/hoàn tất xóa; tự thử lại, không cần khôi phục liên kết")
                result["pending"] += 1
                completed += max(1, len(targets) - request_completed)
                report(request, "waiting", finished=True)
        from .media import cleanup_posted_videos
        try:
            if progress and self.store.pending_cleanup():
                progress({"current": completed, "completed": completed, "total": total,
                          "phase": "cleanup", "name": "Video đã đăng"})
            cleanup_posted_videos(self.store)
        except Exception:
            pass
        return result

    def proxy(self, account, value):
        spec = parse_proxy(value)
        if any(r["resource"] == "profile:" + account["profile_id"] for r in self.store.leases()):
            raise AppError("Đóng profile trước khi đổi proxy.")
        if account["profile_id"]:
            self.gpm.update(account["profile_id"], proxy=spec.raw)
            self.gpm.verify_proxy(account["profile_id"], spec.raw)
        self.store.update(account["key"], proxy=spec.raw + ("|" + spec.rotate_url if spec.rotate_url else ""), status="Đã lưu proxy")
        self.store.add_proxies([spec])
