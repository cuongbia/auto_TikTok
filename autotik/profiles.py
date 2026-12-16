"""Account/profile lifecycle shared by table buttons and context actions."""
import uuid
from .engine import resources_for
from .gpm import GPM
from .models import AppError, parse_proxy


class Profiles:
    def __init__(self, store, settings, gpm=None):
        self.store, self.settings = store, settings
        self.gpm = gpm or GPM(settings)

    def import_and_create(self, credentials):
        self.store.import_accounts(credentials)
        self.gpm.ready()
        by_email = {a["email"].lower(): a for a in self.store.accounts()}
        outcomes = []
        for credential in credentials:
            account = by_email[credential.email.lower()]
            if account["profile_id"]:
                outcomes.append((account["key"], "existing"))
                continue
            try:
                profile = self.gpm.create(account["account_id"], account["proxy"])
                self.store.update(account["key"], profile_id=profile["id"], profile_name=account["account_id"], status="Đã tạo profile")
                outcomes.append((account["key"], "created"))
            except AppError:
                self.store.update(account["key"], status="Tạo profile chưa được xác nhận; kiểm tra GPM trước khi thử lại")
                # No automatic replay of an ambiguous create operation.
                raise
        return outcomes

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
        if account["profile_id"]:
            self.close(account)
            self.gpm.delete(account["profile_id"])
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
