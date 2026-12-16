from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import random
import threading
import time
import uuid

import requests
from playwright.sync_api import sync_playwright, Error as BrowserError

from .gpm import GPM
from .media import reserve_media
from .models import AppError, Cancelled, NeedsManual, UpdateCheckpoint, parse_proxy
from . import tiktok


class Control:
    def __init__(self):
        self.stopped = threading.Event()
        self.paused = threading.Event()
        self.update_requested = threading.Event()

    def boundary(self):
        if self.update_requested.is_set():
            raise UpdateCheckpoint("Đã lưu tiến độ để cập nhật")
        self.check()

    def check(self):
        if self.stopped.is_set():
            raise Cancelled("Đã dừng theo yêu cầu")
        while self.paused.is_set():
            if self.stopped.wait(0.2):
                raise Cancelled("Đã dừng theo yêu cầu")

    def wait(self, seconds):
        remaining = seconds
        while remaining > 0:
            self.check()
            start = time.monotonic()
            self.stopped.wait(min(0.2, remaining))
            remaining -= time.monotonic() - start
        self.check()


def resources_for(account):
    resources = ["profile:" + account["profile_id"]]
    proxy = parse_proxy(account["proxy"], allow_empty=True)
    if proxy.raw:
        resources += proxy.locks
    else:
        resources.append("proxy:direct")
    return resources


def rotate_proxy(spec, http=None):
    if not spec.raw or not spec.rotate_url:
        raise AppError("Thiếu proxy/link xoay. Gán IP:Port:tk:mk|link xoay trước khi chạy đăng bài hoặc tương tác.")
    try:
        # One request only. Never send browser proxy credentials as URL parameters.
        response = (http or requests).get(spec.rotate_url, timeout=(5, 30), allow_redirects=False)
        if not 200 <= response.status_code < 300:
            raise AppError("API xoay proxy trả lỗi HTTP. Tác vụ chưa được chạy.")
        try:
            data = response.json()
        except ValueError:
            data = None
        if isinstance(data, dict):
            failed = (data.get("success") is False or data.get("status") is False
                      or str(data.get("status", "")).lower() in {"error", "failed", "fail"}
                      or bool(data.get("error")))
            if failed:
                raise AppError("API báo xoay proxy thất bại. Tác vụ chưa được chạy.")
        elif response.text.strip().lower() in {"false", "error", "failed"}:
            raise AppError("API báo xoay proxy thất bại. Tác vụ chưa được chạy.")
    except requests.RequestException:
        raise AppError("Không xác nhận được yêu cầu xoay proxy. Chưa chạy tác vụ; không tự gửi lại lệnh xoay.") from None


class Engine:
    def __init__(self, store, settings, notify, finished):
        self.store, self.settings = store, dict(settings)
        self.notify, self.finished = notify, finished
        self.control = Control()
        self.thread = None
        self.run_id = ""
        self.update_was_paused = False

    def prepare_update(self):
        self.update_was_paused = self.control.paused.is_set()
        self.control.update_requested.set()
        self.control.paused.clear()

    def resume(self, run_id):
        run = self.store.run(run_id)
        if run["state"] not in ("update_ready", "active"):
            raise AppError("Lượt chạy này không ở trạng thái chờ tiếp tục sau cập nhật.")
        self.run_id, self.settings = run_id, run["settings"]
        entries = []
        for job in self.store.resume_jobs(run_id):
            account = self.store.account(job["account_key"])
            if account and account["profile_id"]:
                account["_job_mode"] = job["mode"]
                entries.append((account, job["id"]))
        if run["paused"]:
            self.control.paused.set()
        self.thread = threading.Thread(target=self._schedule, args=([], run["mode"], entries), daemon=True)
        self.thread.start()

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def report(self, key, text):
        self.store.update(key, status=text)
        self.store.event(key, text)
        self.notify(key, text)

    def start(self, accounts, mode):
        if self.running:
            raise AppError("Đang có lượt chạy.")
        if not accounts or any(not a["profile_id"] for a in accounts):
            raise AppError("Chọn tài khoản và gắn profile GPM trước khi chạy.")
        self.run_id = self.store.create_run(self.settings, mode)
        self.thread = threading.Thread(target=self._schedule, args=(accounts, mode), daemon=True)
        self.thread.start()

    def _schedule(self, accounts, mode, resume_entries=None):
        pending = list(resume_entries or [])
        try:
            self.store.run_state(self.run_id, "active", self.control.paused.is_set())
            for account in accounts:
                job_mode = account.get("workflow", "full") if mode == "assigned" else mode
                account = dict(account, _job_mode=job_mode)
                job = self.store.new_job(account["key"], job_mode, self.run_id)
                pending.append((account, job))
                self.report(account["key"], "Đang chờ profile/proxy rảnh")
            with ThreadPoolExecutor(max_workers=self.settings["threads"]) as pool:
                active = {}
                slots = list(range(self.settings["threads"]))
                while pending or active:
                    if self.control.update_requested.is_set():
                        for account, job in pending:
                            self.store.job(job, "update_wait", "Chờ tiếp tục sau cập nhật")
                        pending.clear()
                    if self.control.stopped.is_set():
                        for account, job in pending:
                            self.store.job(job, "cancelled", "Đã dừng trước khi chạy")
                            self.report(account["key"], "Đã dừng trước khi chạy")
                        pending.clear()
                    if not self.control.paused.is_set() and not self.control.stopped.is_set() and not self.control.update_requested.is_set():
                        for account, job in list(pending):
                            if not slots:
                                break
                            if self.store.acquire(resources_for(account), job):
                                slot = slots.pop(0)
                                pending.remove((account, job))
                                active[pool.submit(self._worker, account, job, account.get("_job_mode", mode), slot)] = slot
                        # Persistent/manual leases need an explicit close, rather than waiting forever.
                        if pending and not active:
                            for account, job in pending:
                                self.store.job(job, "blocked", "Profile/proxy đang được giữ bởi phiên thủ công hoặc lượt gián đoạn")
                                self.report(account["key"], "Đang bị giữ proxy/profile: đóng profile bằng app rồi chạy lại")
                            pending.clear()
                    if active:
                        done, _ = wait(active, timeout=0.2, return_when=FIRST_COMPLETED)
                        for future in done:
                            slots.append(active.pop(future))
                            future.result()
                    else:
                        self.control.stopped.wait(0.2)
        except Exception:
            for account, job in pending:
                self.store.job(job, "failed", "Lỗi điều phối")
                self.report(account["key"], "Lỗi điều phối; xem lại cấu hình và lịch sử")
        finally:
            if self.run_id:
                self.store.run_state(self.run_id, "update_ready" if self.control.update_requested.is_set() else "completed",
                                     self.update_was_paused)
            self.finished()

    def _worker(self, account, job, mode, slot):
        key = account["key"]
        gpm = GPM(self.settings)
        opened = False
        attempted_open = False
        keep_open = False
        submitted = False
        cdp = None
        yielded = False
        progress = self.store.checkpoint(job)
        done = progress.setdefault("done", [])
        def completed(step):
            if step not in done:
                done.append(step)
            self.store.checkpoint(job, progress)
        report = lambda text: self.report(key, text)
        try:
            self.store.job(job, "running")
            self.control.boundary()
            spec = parse_proxy(account["proxy"], allow_empty=True)
            gpm.detect()
            gpm.check_target()
            if spec.raw:
                gpm.verify_proxy(account["profile_id"], spec.raw)
            has_actions = (mode in ("interact", "full") and "interact" not in done) or (mode in ("upload", "full") and "upload" not in done)
            if has_actions:
                report("Đang xoay proxy")
                rotate_proxy(spec)
                delay = random.uniform(5, 10)
                report(f"Đợi proxy ổn định {delay:.1f}s")
                self.control.wait(delay)
            self.control.boundary()
            report("Đang mở profile GPM")
            attempted_open = True
            cdp = gpm.start(account["profile_id"], slot)
            opened = True
            self.store.save_session(account["profile_id"], cdp)
            with sync_playwright() as playwright:
                browser = None
                for attempt in range(12):
                    self.control.check()
                    try:
                        browser = playwright.chromium.connect_over_cdp(cdp, timeout=5000)
                        break
                    except BrowserError:
                        self.control.wait(1)
                if browser is None:
                    raise AppError("Không kết nối được CDP của profile đã mở.")
                context = browser.contexts[0] if browser.contexts else browser.new_context()
                # Leave user tabs untouched. Control a dedicated task tab only.
                page = context.new_page()
                page.set_default_timeout(15000)
                if mode == "manual":
                    page.goto(tiktok.LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
                    keep_open = True
                    report("Đăng nhập thủ công: profile đang mở, proxy được giữ")
                    self.store.job(job, "manual", "Đóng profile từ app sau khi đăng nhập xong")
                    return
                if mode in ("login", "full") and "login" not in done:
                    tiktok.login(page, account, self.settings, self.control, report)
                    completed("login")
                else:
                    tiktok.require_login(page, self.control)
                self.control.boundary()
                if mode in ("interact", "full") and "interact" not in done:
                    tiktok.interact(page, self.settings, self.control, report,
                                    progress=progress.setdefault("interaction", {}),
                                    save_progress=lambda: self.store.checkpoint(job, progress))
                    completed("interact")
                self.control.boundary()
                if mode in ("upload", "full") and "upload" not in done:
                    media = self.store.job_media(job)
                    if any(r["state"] == "submitted" for r in media):
                        raise NeedsManual("Bài đã gửi trước cập nhật: cần xác minh kết quả, không tự đăng lại.")
                    if media and all(r["state"] in ("confirmed", "confirmed_manual") for r in media):
                        completed("upload")
                    elif media:
                        from pathlib import Path
                        from .media import digest_file
                        files, caption = [Path(r["path"]) for r in media], media[0]["caption"]
                        for record, path in zip(media, files):
                            if not path.is_file() or digest_file(path, self.control.check) != record["digest"]:
                                raise NeedsManual("File đã chọn trước cập nhật bị đổi hoặc mất. Kiểm tra nội dung.")
                    else:
                        files, caption = reserve_media(self.store, account, self.settings, job, self.control.check)
                    def on_submit():
                        nonlocal submitted
                        self.store.media_state(job, "submitted")
                        submitted = True
                    if "upload" not in done:
                        tiktok.upload(page, files, caption, self.settings["media_kind"], self.control, report, on_submit)
                        self.store.media_state(job, "confirmed")
                        completed("upload")
                self.control.boundary()
                try:
                    info = tiktok.account_info(page, self.control)
                    self.store.update(key, info=info)
                    completed("info")
                except AppError as exc:
                    if mode == "info":
                        raise
                    report("Tác vụ xong; " + str(exc))
                page.close()
            report("Hoàn tất")
            self.store.job(job, "completed")
        except UpdateCheckpoint as exc:
            yielded = True
            self.store.checkpoint(job, progress)
            self.store.job(job, "update_wait", str(exc))
            report(str(exc))
        except NeedsManual as exc:
            keep_open = opened
            message = str(exc)
            report(message)
            self.store.job(job, "needs_manual", message)
        except Cancelled as exc:
            report("Đã dừng; cần kiểm tra bài vừa gửi" if submitted else str(exc))
            self.store.job(job, "uncertain" if submitted else "cancelled", str(exc))
        except Exception as exc:
            message = str(exc) if isinstance(exc, AppError) else "Lỗi trình duyệt/hệ thống. Kiểm tra profile và kết quả trước khi chạy lại."
            report(message)
            self.store.job(job, "uncertain" if submitted else "failed", message)
        finally:
            if not yielded:
                self.store.release_unsubmitted(job)
            if not keep_open and attempted_open:
                try:
                    gpm.close(account["profile_id"], cdp=cdp)
                    self.store.remove_session(account["profile_id"])
                except Exception:
                    keep_open = True
                    report("Chưa xác nhận đóng profile; giữ khóa proxy để tránh xoay nhầm")
                    if yielded:
                        self.store.job(job, "needs_manual", "Chưa xác nhận đóng profile trước cập nhật")
            if not keep_open:
                self.store.release(job)
