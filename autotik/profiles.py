"""Account/profile lifecycle shared by table buttons and context actions."""
import uuid
import json
from .engine import resources_for
from .gpm import GPM
from .models import AppError, parse_proxy


class Profiles:
    def __init__(self, store, settings, gpm=None):
        self.store, self.settings = store, settings
        self.gpm = gpm or GPM(settings)

    def import_and_create(self, credentials):
        self.store.import_accounts(credentials)
        emails = {c.email.lower() for c in credentials}
        return self.ensure_profiles([a for a in self.store.accounts() if a["email"].lower() in emails])

    def ensure_profiles(self, accounts):
        self.gpm.ready()
        profiles = self.gpm.profiles()
        outcomes = []
        for saved in accounts:
            account = self.store.account(saved["key"])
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
            self.store.begin_creation(account["key"], token, self.settings["gpm_url"].rstrip("/"), before_ids, core_version=core)
            try:
                profile = self.gpm.create(account["account_id"], account["proxy"], note=token, core_version=core)
                if str(profile["id"]) in before_ids:
                    raise AppError("GPM trả ID đã tồn tại trước lần tạo; chưa gắn vào tài khoản.")
                self.store.link_created_profile(account["key"], profile["id"], account["account_id"])
                profiles.append(dict(profile, name=account["account_id"]))
                outcomes.append((account["key"], "created"))
            except AppError as exc:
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
        claimed = {a["profile_id"] for a in self.store.accounts() if a["profile_id"]}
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
        return [(a, [{"id": str(p["id"]), "name": self._name(p)} for p in profiles
                     if str(p["id"]) not in claimed and self._name(p) == a["account_id"]])
                for a in accounts if not a["profile_id"]]

    def open(self, account):
        if not account["profile_id"]:
            raise AppError("Tài khoản chưa có profile. Nhập lại tài khoản để tạo profile.")
        owner = "manual:" + uuid.uuid4().hex
        if not self.store.acquire(resources_for(account), owner):
            raise AppError("Profile hoặc proxy đang được sử dụng.")
        attempted = False
        try:
            self.gpm.ready()
            attempted = True
            cdp = self.gpm.start(account["profile_id"])
            self.store.save_session(account["profile_id"], cdp)
            self.store.update(account["key"], status="Profile đang mở")
        except Exception:
            if not attempted:
                self.store.release(owner)
                raise
            try:
                self.gpm.close(account["profile_id"])
                self.store.release(owner)
            except Exception:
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
        self.gpm.close(profile_id, cdp=self.store.session(profile_id))
        self.store.remove_session(profile_id)
        for owner in owners:
            self.store.release(owner)
            self.store.job(owner, "closed", "Đã đóng profile")
        self.store.update(account["key"], status="Profile đã đóng")

    def delete(self, account):
        self.gpm.ready()
        if account["profile_id"]:
            owned = self.store.session(account["profile_id"]) or any(
                r["resource"] == "profile:" + account["profile_id"] for r in self.store.leases())
            try:
                self.close(account)
            except AppError:
                if owned:
                    raise
            self.gpm.delete(account["profile_id"])
            if any(str(p["id"]) == account["profile_id"] for p in self.gpm.profiles()):
                raise AppError("GPM vẫn còn profile sau lệnh xóa. Giữ tài khoản trong app để kiểm tra.")
        elif self.store.creation_attempt(account["key"]) or any(
                self._name(p) == account["account_id"] for p in self.gpm.profiles()):
            raise AppError("Tài khoản chưa gắn ID nhưng có thể đã tạo profile. Khôi phục liên kết profile trước khi xóa.")
        self.store.delete_account(account["key"])

    def proxy(self, account, value):
        spec = parse_proxy(value)
        if any(r["resource"] == "profile:" + account["profile_id"] for r in self.store.leases()):
            raise AppError("Đóng profile trước khi đổi proxy.")
        if account["profile_id"]:
            self.gpm.update(account["profile_id"], proxy=spec.raw)
            self.gpm.verify_proxy(account["profile_id"], spec.raw)
        self.store.update(account["key"], proxy=spec.raw + ("|" + spec.rotate_url if spec.rotate_url else ""), status="Đã lưu proxy")
        self.store.add_proxies([spec])
