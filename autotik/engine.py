from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import random
import threading
import time
import uuid

import requests
from playwright.sync_api import sync_playwright

from .gpm import GPM
from .media import reserve_media
from .media import queue_posted_video_cleanup, queue_posted_photo_cleanup, cleanup_posted_videos
from .browser import connect_ready, existing_page, restore_window, browser_process
from .models import AppError, Cancelled, NeedsManual, UpdateCheckpoint, parse_proxy
from . import tiktok
from .lifecycle import stop_profile
from .window import placement

CLEANUP_RETRY_SECONDS = 3


class Control:
    def __init__(self):
        self.stopped = threading.Event()
        self.paused = threading.Event()
        self.update_requested = threading.Event()
        self.local = threading.local()

    def bind_account(self, cancellation):
        self.local.cancellation = cancellation

    def account_cancelled(self):
        event = getattr(self.local, "cancellation", None)
        return event is not None and event.is_set()

    def boundary(self):
        if self.account_cancelled():
            raise Cancelled("Tài khoản đã được yêu cầu xóa")
        if self.update_requested.is_set():
            raise UpdateCheckpoint("Đã lưu tiến độ để cập nhật")
        self.check()

    def check(self):
        if self.account_cancelled():
            raise Cancelled("Tài khoản đã được yêu cầu xóa")
        if self.stopped.is_set():
            raise Cancelled("Đã dừng theo yêu cầu")
        while self.paused.is_set():
            if self.stopped.wait(0.2) or self.account_cancelled():
                raise Cancelled("Đã dừng theo yêu cầu")

    def wait(self, seconds):
        remaining = seconds
        while remaining > 0:
            self.check()
            start = time.monotonic()
            self.stopped.wait(min(0.2, remaining))
            remaining -= time.monotonic() - start
        self.check()


def deep_nurture_plan(settings):
    if settings.get("deep_nurture_default", True):
        return [(int(settings["watch_min"]), int(settings["watch_max"])), (3, 5)]
    posts = int(settings.get("deep_nurture_posts", 2))
    low = int(settings.get("deep_nurture_watch_min", 3))
    high = int(settings.get("deep_nurture_watch_max", 5))
    if posts < 1:
        raise AppError("Số video đăng nuôi chuyên sâu phải từ 1 trở lên.")
    if low < 1 or high < 1 or low > high:
        raise AppError("Số video xem tối thiểu không được lớn hơn tối đa.")
    return [(low, high) for _ in range(posts)]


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
            raise AppError(f"API xoay proxy trả lỗi HTTP {response.status_code}.")
        try:
            data = response.json()
        except ValueError:
            data = None
        if isinstance(data, dict):
            error = data.get("error")
            failed = (str(data.get("success", "")).strip().lower() in {"false", "0"}
                      or str(data.get("status", "")).strip().lower() in {"false", "error", "failed", "fail"}
                      or (bool(error) and str(error).strip().lower() not in {"", "0", "false", "none", "null"}))
            if failed:
                raise AppError("API báo xoay proxy thất bại.")
        elif response.text.strip().lower() in {"false", "error", "failed"}:
            raise AppError("API báo xoay proxy thất bại.")
    except requests.RequestException:
        raise AppError("Không xác nhận được yêu cầu xoay proxy.") from None


class Engine:
    def __init__(self, store, settings, notify, finished):
        self.store, self.settings = store, dict(settings)
        self.notify, self.finished = notify, finished
        self.control = Control()
        self.thread = None
        self.run_id = ""
        self.update_was_paused = False
        self.account_guard = threading.RLock()
        self.account_cancellations = {}
        self.active_account_keys = set()
        self.progress = {}
        self.window_count = 1

    def account_cancellation(self, key):
        with self.account_guard:
            return self.account_cancellations.setdefault(key, threading.Event())

    def cancel_accounts(self, keys):
        for key in keys:
            self.account_cancellation(key).set()

    def active_accounts(self):
        with self.account_guard:
            return set(self.active_account_keys)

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
        active, closing, retry_after = {}, {}, {}
        owned_jobs = {job for _, job in pending}
        total = len(pending)
        try:
            self.store.run_state(self.run_id, "active", self.control.paused.is_set())
            try:
                cleanup_posted_videos(self.store)
            except Exception:
                self.notify("", "Chưa dọn được video cũ; vẫn tiếp tục hàng đợi profile")
            for account in accounts:
                job_mode = account.get("workflow", "full") if mode == "assigned" else mode
                account = dict(account, _job_mode=job_mode)
                job = self.store.new_job(account["key"], job_mode, self.run_id)
                owned_jobs.add(job)
                pending.append((account, job))
                self.report(account["key"], "Đang chờ profile/proxy rảnh")
            total = len(pending)
            threads = max(1, int(self.settings["threads"]))
            # Plan for simultaneously usable profiles, not the length of the queue.
            locks = [resources_for(a)[1:] for a, _ in pending]
            self.window_count = max(1, min(threads, len({r[0] for r in locks}),
                                           len({r[-1] for r in locks})))
            with ThreadPoolExecutor(max_workers=threads) as pool, ThreadPoolExecutor(max_workers=min(8, threads)) as closer:
                while True:
                    for future in list(active):
                        if not future.done():
                            continue
                        slot, account, job = active.pop(future)
                        try:
                            future.result()
                        except Exception:
                            self.store.job(job, "failed", "Lỗi riêng profile; các profile còn lại vẫn tiếp tục")
                            self.report(account["key"], "Lỗi riêng profile; đang thu hồi phiên")
                    for future in list(closing):
                        if future.done():
                            owner = closing.pop(future)
                            try:
                                future.result()
                            except Exception:
                                pass
                            retry_after[owner] = time.monotonic() + CLEANUP_RETRY_SECONDS
                    if self.control.update_requested.is_set():
                        for account, job in pending:
                            self.store.job(job, "update_wait", "Chờ tiếp tục sau cập nhật")
                        pending.clear()
                    if self.control.stopped.is_set():
                        for future in closing:
                            future.cancel()
                        for account, job in pending:
                            self.store.job(job, "cancelled", "Đã dừng trước khi chạy")
                            self.report(account["key"], "Đã dừng trước khi chạy")
                        pending.clear()
                    active_owners = {item[2] for item in active.values()}
                    snapshots = self.store.lease_snapshots()
                    unfinished = [s for s in snapshots if s["owner"] in owned_jobs
                                  and s["mode"] != "manual" and s["owner"] not in active_owners]
                    if not pending and not active and not closing and (not unfinished or self.control.stopped.is_set()):
                        self.progress = {"total": total, "processed": total, "running": 0,
                                         "waiting": 0, "closing": 0, "threads": threads}
                        self.notify("", f"Đã xử lý {total}/{total} profile; lượt chạy đã kết thúc")
                        break
                    wanted = {r for account, _ in pending for r in self.store.conflict_resources(resources_for(account))}
                    recovering = set(closing.values())
                    for snapshot in snapshots:
                        owner = snapshot["owner"]
                        if (snapshot["active"] or owner in active_owners or owner in recovering
                                or time.monotonic() < retry_after.get(owner, 0)):
                            continue
                        if not (owner in owned_jobs or wanted.intersection(snapshot["resources"])):
                            continue
                        if self.control.stopped.is_set():
                            continue
                        from .profiles import Profiles
                        future = closer.submit(Profiles(self.store, self.settings).cleanup_finished_lease, snapshot)
                        closing[future] = owner
                    if not (self.control.paused.is_set() or self.control.stopped.is_set() or self.control.update_requested.is_set()):
                        for account, job in list(pending):
                            if self.account_cancellation(account["key"]).is_set():
                                self.store.job(job, "cancelled", "Người dùng đã xóa tài khoản")
                                pending.remove((account, job))
                                continue
                            if len(active) >= threads:
                                break
                            resources = resources_for(account)
                            if self.store.acquire(resources, job) or self.store.adopt_manual(resources, job, account["key"]):
                                held = {r["owner"] for r in self.store.leases()}
                                occupied = {item[0] for item in active.values() if item[2] in held}
                                slot = next(i for i in range(threads) if i not in occupied)
                                pending.remove((account, job))
                                future = pool.submit(self._worker, account, job, account.get("_job_mode", mode), slot)
                                active[future] = (slot, account, job)
                    progress = {"total": total, "processed": total-len(pending)-len(active),
                                "running": len(active), "waiting": len(pending), "closing": len(closing), "threads": threads}
                    if progress != self.progress:
                        self.progress = progress
                        self.notify("", f"Đã xử lý {progress['processed']}/{total} | đang chạy {len(active)}/{threads} | chờ {len(pending)} | đang thu hồi {len(closing)} phiên")
                    if active:
                        wait(active, timeout=.2, return_when=FIRST_COMPLETED)
                    else:
                        time.sleep(.2)
        except Exception:
            for account, job in pending:
                self.store.job(job, "failed", "Lỗi điều phối; chưa chạy profile này")
                self.report(account["key"], "Lỗi điều phối; chưa chạy profile này")
        finally:
            if self.run_id:
                self.store.run_state(self.run_id, "update_ready" if self.control.update_requested.is_set() else
                                     "cancelled" if self.control.stopped.is_set() else "completed", self.update_was_paused)
            self.finished()

    def _worker(self, account, job, mode, slot):
        key = account["key"]
        with self.account_guard:
            self.active_account_keys.add(key)
        self.control.bind_account(self.account_cancellation(key))
        try:
            return self._worker_run(account, job, mode, slot)
        except Exception:
            self.store.job(job, "failed", "Lỗi khởi tạo profile; đang thu hồi phiên")
            self.report(key, "Lỗi khởi tạo profile; đang thu hồi phiên")
            try:
                stop_profile(GPM(self.settings), account["profile_id"], self.store.session(account["profile_id"]),
                             self.store.session_process(account["profile_id"]))
                self.store.remove_session(account["profile_id"])
                self.store.release(job)
            except Exception:
                self.report(key, "Đang chờ xác nhận đóng Chrome; hàng đợi sẽ tự thử lại")
        finally:
            with self.account_guard:
                self.active_account_keys.discard(key)

    def _worker_run(self, account, job, mode, slot):
        key = account["key"]
        gpm = GPM(self.settings)
        opened = False
        attempted_open = False
        keep_open = False
        submitted = False
        unconfirmed_submit = False
        cdp = self.store.session(account["profile_id"])
        attempted_open = bool(cdp or self.store.session_process(account["profile_id"]))
        yielded = False
        stage = "preflight"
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
            media_kind = "photo" if mode == "upload_photo" else self.settings["media_kind"]
            deep_cycles = deep_nurture_plan(self.settings) if mode == "deep_nurture" else []
            if mode == "deep_nurture":
                has_actions = any(f"dn_interact_{i}" not in done or f"dn_upload_{i}" not in done
                                  for i in range(1, len(deep_cycles) + 1))
            else:
                has_actions = (mode in ("interact", "full") and "interact" not in done) or (mode in ("upload", "upload_photo", "full") and "upload" not in done)
            previous_cdp = self.store.session(account["profile_id"])
            previous_process = self.store.session_process(account["profile_id"])
            if (previous_cdp or previous_process) and (gpm.cdp_state(previous_cdp, previous_process) if previous_process else gpm.cdp_state(previous_cdp)) == "closed":
                self.store.remove_session(account["profile_id"])
                previous_cdp = None
                previous_process, cdp, attempted_open = None, None, False
            if (previous_cdp or previous_process) and has_actions:
                report("Đóng phiên do app đang giữ trước khi xoay proxy")
                attempted_open, opened = True, True
                stop_profile(gpm, account["profile_id"], previous_cdp, previous_process)
                self.store.remove_session(account["profile_id"])
                previous_cdp, attempted_open, opened = None, False, False
            if has_actions:
                report("Đang xoay proxy")
                try:
                    rotate_proxy(spec)
                except AppError as exc:
                    if not spec.raw or not spec.rotate_url:
                        raise
                    warning = f"{exc} Tiếp tục dùng proxy đã gán, IP có thể chưa đổi."
                    self.store.record_error(key, "rotate", warning)
                    report(warning)
                delay = random.uniform(5, 10)
                report(f"Đợi proxy ổn định {delay:.1f}s")
                self.control.wait(delay)
            self.control.boundary()
            stage = "open"
            report("Đang mở profile GPM")
            attempted_open = True
            tile = placement(slot, self.window_count)
            cdp = previous_cdp or gpm.start(account["profile_id"], tile)
            opened = True
            self.store.save_session(account["profile_id"], cdp, gpm.processes.get(str(account["profile_id"])))
            with sync_playwright() as playwright:
                browser = connect_ready(playwright.chromium, cdp, self.control, report)
                identity = browser_process(browser, cdp)
                try:
                    context, page = existing_page(browser)
                    if gpm.detect() == "global":
                        restore_window(context, page, tile, report)
                finally:
                    if identity:
                        self.store.save_session(account["profile_id"], cdp, identity)
                page.set_default_timeout(15000)
                if mode == "manual":
                    page.goto(tiktok.LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
                    keep_open = True
                    report("Đăng nhập thủ công: profile đang mở, proxy được giữ")
                    self.store.job(job, "manual", "Đóng profile từ app sau khi đăng nhập xong")
                    return
                if mode == "login" and "login" not in done:
                    stage = "login"
                    identity = tiktok.login(page, account, self.settings, self.control, report)
                    if isinstance(identity, dict) and identity.get("username"):
                        info = dict(account.get("info", {}), **identity)
                        self.store.update(key, info=info)
                        account = self.store.account(key)
                    completed("login")
                elif mode not in ("upload", "upload_photo") and not (mode == "full" and "interact" in done):
                    # Upload checks the Studio session directly, without relying on feed icons.
                    stage = "session"
                    tiktok.require_login(page, self.control)
                if mode not in ("login", "manual") and not progress.get("public_checked") and (has_actions or mode == "info"):
                    stage = "privacy"
                    is_private = tiktok.ensure_public_account(
                        page, self.control, report,
                        known_private=account.get("info", {}).get("is_private"),
                    )
                    if isinstance(is_private, bool):
                        info = dict(account.get("info", {}), is_private=is_private)
                        self.store.update(key, info=info)
                        account = self.store.account(key)
                    progress["public_checked"] = True
                    self.store.checkpoint(job, progress)
                self.control.boundary()
                def run_upload_step(claim_id, upload_key, settle_key, settle_progress_key, kind):
                    nonlocal stage, submitted, unconfirmed_submit
                    if upload_key not in done:
                        stage = upload_key
                        media = self.store.job_media(claim_id)
                        if any(r["state"] == "submitted" for r in media):
                            raise NeedsManual("Bài đã gửi trước cập nhật: cần xác minh kết quả, không tự đăng lại.")
                        if media and all(r["state"] in ("confirmed", "confirmed_manual") for r in media):
                            completed(upload_key)
                        elif media:
                            from pathlib import Path
                            from .media import digest_file
                            files, caption = [Path(r["path"]) for r in media], media[0]["caption"]
                            for record, path in zip(media, files):
                                if not path.is_file() or digest_file(path, self.control.check) != record["digest"]:
                                    raise NeedsManual("File đã chọn trước cập nhật bị đổi hoặc mất. Kiểm tra nội dung.")
                        else:
                            files, caption = reserve_media(self.store, account, dict(self.settings, media_kind=kind), claim_id, self.control.check)
                        def on_submit():
                            nonlocal submitted, unconfirmed_submit
                            self.store.media_state(claim_id, "submitted")
                            submitted = True
                            unconfirmed_submit = True
                        if upload_key not in done:
                            extra = {}
                            if kind == "photo" and self.settings.get("photo_sound_enabled"):
                                names = [n.strip() for n in self.settings.get("photo_sounds", "").splitlines() if n.strip()]
                                extra["sound"] = random.choice(names) if names else ""
                            tiktok.upload(page, files, caption, kind, self.control, report, on_submit, **extra)
                            self.store.media_state(claim_id, "confirmed")
                            completed(upload_key)
                            unconfirmed_submit = False
                    if upload_key in done:
                        stage = settle_key
                        # Older run snapshots never opted into deleting source files.
                        if self.settings.get("delete_video_after_post", False) and kind == "video":
                            queue_posted_video_cleanup(self.store, claim_id)
                        elif self.settings.get("delete_photo_after_post", False) and kind == "photo":
                            queue_posted_photo_cleanup(self.store, claim_id)
                        if settle_key not in done:
                            tiktok.finish_upload(page, self.control, report,
                                                 progress.setdefault(settle_progress_key, {}),
                                                 lambda: self.store.checkpoint(job, progress))
                            completed(settle_key)
                        cleanup_posted_videos(self.store, report)

                if mode == "deep_nurture":
                    total_cycles = len(deep_cycles)
                    for idx, (watch_low, watch_high) in enumerate(deep_cycles, 1):
                        interact_key = f"dn_interact_{idx}"
                        if interact_key not in done:
                            stage = interact_key
                            report(f"Nuôi chuyên sâu ({idx}/{total_cycles}): lướt {watch_low}–{watch_high} video")
                            cycle_settings = dict(self.settings, watch_min=watch_low, watch_max=watch_high)
                            tiktok.interact(page, cycle_settings, self.control, report,
                                            progress=progress.setdefault(f"dn_interaction_{idx}", {}),
                                            save_progress=lambda: self.store.checkpoint(job, progress))
                            completed(interact_key)
                        self.control.boundary()
                        report(f"Nuôi chuyên sâu ({idx}/{total_cycles}): đăng bài")
                        run_upload_step(f"{job}:p{idx}", f"dn_upload_{idx}", f"dn_settle_{idx}",
                                        f"dn_settle_{idx}", media_kind)
                        self.control.boundary()
                else:
                    if mode in ("interact", "full") and "interact" not in done:
                        stage = "interact"
                        tiktok.interact(page, self.settings, self.control, report,
                                        progress=progress.setdefault("interaction", {}),
                                        save_progress=lambda: self.store.checkpoint(job, progress))
                        completed("interact")
                    self.control.boundary()
                    if mode in ("upload", "upload_photo", "full"):
                        run_upload_step(job, "upload", "post_settle", "post_settle", media_kind)
                self.control.boundary()
                stage = "info"
                try:
                    info = dict(tiktok.account_info(page, self.control) or {})
                    previous = account.get("info", {})
                    if previous.get("username") == info.get("username"):
                        for field in ("user_id", "created_date", "name", "avatar"):
                            if previous.get(field) and not info.get(field):
                                info[field] = previous[field]
                        if "is_private" not in info and isinstance(previous.get("is_private"), bool):
                            info["is_private"] = previous["is_private"]
                    elif "is_private" not in info and isinstance(previous.get("is_private"), bool):
                        info["is_private"] = previous["is_private"]
                    if not info.get("created_date") and info.get("user_id"):
                        created = tiktok.creation_date_from_user_id(info["user_id"])
                        if created:
                            info["created_date"] = created
                    self.store.update(key, info=info)
                    completed("info")
                except (Cancelled, UpdateCheckpoint, NeedsManual):
                    raise
                except Exception as exc:
                    if mode == "info":
                        raise
                    detail = str(exc) if isinstance(exc, AppError) else f"Không cập nhật được hồ sơ ({type(exc).__name__})."
                    self.store.record_error(key, "info", detail)
                    report("Tác vụ xong; " + detail)
            report("Hoàn tất")
            self.store.job(job, "completed")
        except UpdateCheckpoint as exc:
            yielded = True
            self.store.checkpoint(job, progress)
            self.store.job(job, "update_wait", str(exc))
            report(str(exc))
        except NeedsManual as exc:
            keep_open = opened and mode == "manual"
            message = str(exc)
            report(message)
            self.store.job(job, "needs_manual", message)
        except Cancelled as exc:
            any_confirmed = ("upload" in done) or any(s.startswith("dn_upload_") for s in done)
            report("Đã dừng; cần kiểm tra bài vừa gửi" if unconfirmed_submit else "Đã dừng sau khi bài đăng được xác nhận" if any_confirmed else str(exc))
            self.store.job(job, "uncertain" if unconfirmed_submit else "cancelled", str(exc))
        except Exception as exc:
            any_confirmed = ("upload" in done) or any(s.startswith("dn_upload_") for s in done)
            if isinstance(exc, AppError):
                message = str(exc)
            elif any_confirmed and not unconfirmed_submit:
                message = f"Bài đã đăng thành công; lỗi sau khi đăng ({stage}: {type(exc).__name__})."
            else:
                message = f"Lỗi trình duyệt/hệ thống ({stage}: {type(exc).__name__}). Kiểm tra profile và kết quả trước khi chạy lại."
            report(message)
            self.store.job(job, "uncertain" if unconfirmed_submit else "failed", message)
        finally:
            if not yielded:
                self.store.release_unsubmitted(job)
            if not keep_open and attempted_open:
                try:
                    stop_profile(gpm, account["profile_id"], cdp, self.store.session_process(account["profile_id"]))
                    self.store.remove_session(account["profile_id"])
                except Exception:
                    keep_open = True
                    identity = gpm.processes.get(str(account["profile_id"]))
                    if not self.store.session(account["profile_id"]) and isinstance(identity, dict):
                        self.store.save_session(account["profile_id"], cdp or "", identity)
                    self.store.record_error(key, "close", "Chưa xác nhận đóng Chrome, đang thử lại")
                    report("Chưa xác nhận đóng Chrome; đang tự thử đóng lại, giữ nguyên các profile chờ")
                    if yielded:
                        self.store.job(job, "update_close_wait", "Đang tự đóng profile trước cập nhật")
            if not keep_open:
                self.store.release(job)
            try:
                cleanup_posted_videos(self.store, report)
            except Exception:
                self.store.record_error(key, "cleanup", "Chưa dọn được video đã đăng; giữ yêu cầu để kiểm tra lại")
