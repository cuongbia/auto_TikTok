"""Browser operations. Selectors must be validated against the installed TikTok UI."""
from datetime import datetime, timezone
import json
import random
import re
import time
from urllib.parse import urlsplit
from playwright.sync_api import Error as BrowserError

from .mail import mail_provider
from .models import AppError, NeedsManual

LOGIN_URL = "https://www.tiktok.com/login/phone-or-email/email"
HOME_URL = "https://www.tiktok.com/foryou"
SETTINGS_URL = "https://www.tiktok.com/setting"
UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload?from=webapp"


def visible(scope, selectors):
    for selector in selectors:
        try:
            loc = scope.locator(selector)
            for i in range(min(loc.count(), 12)):
                item = loc.nth(i)
                if item.is_visible():
                    return item
        except BrowserError:
            continue
    return None


def challenge(page):
    if visible(page, ["[id*='captcha-verify']", "[class*='captcha_verify']", "iframe[src*='captcha']"]):
        raise NeedsManual("Có CAPTCHA/xác minh. Giải thủ công trong profile rồi đóng bằng app để chạy lại.")
    if visible(page, ["text=/account (is |has been )?(banned|suspended)/i", "text=/tài khoản.*bị (cấm|đình chỉ)/i"]):
        raise NeedsManual("TikTok thông báo tài khoản bị hạn chế. Kiểm tra thủ công.")


def logged_in(page):
    return visible(page, ["[data-e2e='profile-icon']", "[data-e2e='nav-profile']", "[data-e2e='top-avatar']",
                          "a[data-e2e='profile-anchor']"]) is not None


def wait_for(page, predicate, control, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        control.check()
        challenge(page)
        try:
            result = predicate()
        except BrowserError:
            if page.is_closed():
                raise NeedsManual("Cửa sổ TikTok đã đóng trong khi chờ; kiểm tra profile GPM.") from None
            result = None
        if result:
            return result
        # Let Playwright dispatch page events while staying responsive to stop/pause.
        try:
            page.wait_for_timeout(250)
        except BrowserError:
            if page.is_closed():
                raise NeedsManual("Cửa sổ TikTok đã đóng trong khi chờ; kiểm tra profile GPM.") from None
            control.wait(0.25)
    return None


def login(page, account, settings, control, report):
    from .auth import login as reference_login
    return reference_login(page, account, settings, control, report, provider_factory=mail_provider)


def require_login(page, control):
    try:
        page.goto(HOME_URL, wait_until="commit", timeout=60000)
    except BrowserError:
        raise NeedsManual("TikTok không phản hồi kịp khi kiểm tra đăng nhập. Kiểm tra mạng hoặc proxy.") from None
    if not wait_for(page, lambda: logged_in(page), control, 20):
        raise NeedsManual("Tài khoản chưa đăng nhập. Chạy đăng nhập tự động hoặc thủ công trước.")


def interact(page, settings, control, report, progress=None, save_progress=None):
    progress = progress if progress is not None else {}
    save_progress = save_progress or (lambda: None)
    try:
        page.goto(HOME_URL, wait_until="commit", timeout=60000)
    except BrowserError:
        raise NeedsManual("TikTok không phản hồi kịp khi mở bảng tin For You. Kiểm tra mạng hoặc proxy.") from None
    control.wait(3)
    watched, likes, comments = progress.get("watched", 0), progress.get("likes", 0), progress.get("comments", 0)
    used_comments = set(progress.get("used_comments", []))
    templates = [s.strip() for s in settings["comments"].splitlines() if s.strip()]
    count = progress.setdefault("total", random.randint(settings["watch_min"], settings["watch_max"]))
    save_progress()
    for index in range(watched, count):
        if hasattr(control, "boundary"):
            control.boundary()
        control.check()
        challenge(page)
        report(f"Đang xem video {index + 1}/{count}")
        video = wait_for(page, lambda: visible(page, ["video"]), control, 15)
        if not video:
            raise AppError("Không tìm thấy video đang phát trong bảng tin.")
        control.wait(random.uniform(settings["watch_seconds_min"], settings["watch_seconds_max"]))
        # Limit actions to the feed item centered in the viewport, never a random off-screen item.
        active = page.locator("[data-e2e='recommend-list-item-container'], article")
        scope = None
        for i in range(active.count()):
            candidate = active.nth(i)
            box = candidate.bounding_box()
            height = page.evaluate("window.innerHeight")
            if box and box["y"] <= height / 2 <= box["y"] + box["height"]:
                scope = candidate
                break
        if scope is None:
            report("Đã xem video; chưa nhận diện vùng tương tác")
        else:
            if settings["like_enabled"] and random.random() * 100 < settings["like_percent"]:
                like = visible(scope, ["[data-e2e='like-icon']", "button[aria-label='Like']"])
                if like and like.get_attribute("aria-pressed") != "true":
                    control.check()
                    like.click()
                    likes += 1
            candidates = [s for s in templates if s not in used_comments]
            if (settings["comment_enabled"] and comments < settings["comment_max"] and candidates
                    and random.random() * 100 < settings["comment_percent"]):
                opener = visible(scope, ["[data-e2e='comment-icon']", "button[aria-label='Comments']"])
                if opener:
                    opener.click()
                    control.wait(1)
                    editor = visible(page, ["[data-e2e='comment-input'] [contenteditable='true']",
                                            "[contenteditable='true'][data-e2e='comment-input']"])
                    submit = visible(page, ["[data-e2e='comment-post']"])
                    if editor and submit:
                        text = random.choice(candidates)
                        editor.fill(text)
                        if submit.is_enabled():
                            control.check()
                            submit.click()
                            used_comments.add(text)
                            comments += 1
                    page.keyboard.press("Escape")
        watched += 1
        page.keyboard.press("ArrowDown")
        control.wait(1)
        progress.update(watched=watched, likes=likes, comments=comments, used_comments=sorted(used_comments))
        save_progress()
    report(f"Đã xem {watched} video; bấm tim {likes}; gửi bình luận {comments}")


def upload(page, files, caption, kind, control, report, on_submit, sound=None):
    from .publishing import upload as reference_upload
    return reference_upload(page, files, caption, kind, control, report, on_submit, sound)


def finish_upload(page, control, report, progress, save_progress):
    from .publishing import finish_upload as reference_finish
    return reference_finish(page, control, report, progress, save_progress)


def creation_date(value):
    try:
        timestamp = int(value)
        if timestamp >= 10**12:
            timestamp /= 1000
        if 0 < timestamp <= time.time():
            return datetime.fromtimestamp(timestamp).strftime("%d/%m/%Y")
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return ""


def creation_date_from_user_id(user_id):
    try:
        raw = str(user_id or "").strip()
        if not raw.isdecimal():
            return ""
        timestamp = int(raw) >> 32
        if 1451606400 <= timestamp <= time.time():
            return creation_date(timestamp)
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return ""


def _read_hydration(page):
    try:
        payload = page.locator("script#__UNIVERSAL_DATA_FOR_REHYDRATION__")
        if payload.count():
            return json.loads(payload.first.text_content() or "{}")
    except (BrowserError, ValueError, TypeError):
        pass
    return {}


def _extract_private_flag(user):
    if not isinstance(user, dict):
        return None
    for key in ("privateAccount", "secret", "isPrivate", "is_private"):
        if key in user:
            value = user[key]
            if isinstance(value, bool):
                return value
            if value in (0, 1):
                return bool(value)
    return None


def _hydration_private_state(data, username="", own_only=False):
    scope = data.get("__DEFAULT_SCOPE__", {}) if isinstance(data, dict) else {}
    target = str(username or "").strip().lstrip("@").lower()
    if not own_only:
        detail_user = scope.get("webapp.user-detail", {}).get("userInfo", {}).get("user", {})
        if isinstance(detail_user, dict):
            uid = str(detail_user.get("uniqueId") or "").strip().lower()
            if not target or uid == target:
                flag = _extract_private_flag(detail_user)
                if flag is not None:
                    return flag
    ctx_user = scope.get("webapp.app-context", {}).get("user", {})
    if isinstance(ctx_user, dict):
        uid = str(ctx_user.get("uniqueId") or "").strip().lower()
        if not target or not uid or uid == target:
            flag = _extract_private_flag(ctx_user)
            if flag is not None:
                return flag
    return None


def _apply_hydration(result, data, username):
    scope = data.get("__DEFAULT_SCOPE__", {}) if isinstance(data, dict) else {}
    detail = scope.get("webapp.user-detail", {}).get("userInfo", {})
    user, stats = detail.get("user", {}), detail.get("stats", {})
    if isinstance(user, dict) and user.get("uniqueId", "").lower() == username.lower():
        uid = str(user.get("id", "") or "")
        created = creation_date(user.get("createTime") or user.get("create_time")) or creation_date_from_user_id(uid)
        if created:
            result["created_date"] = created
        if uid:
            result["user_id"] = uid
        if user.get("nickname"):
            result["name"] = user.get("nickname", "")
        avatar = user.get("avatarThumb") or user.get("avatarMedium") or user.get("avatarLarger") or ""
        if avatar:
            result["avatar"] = avatar
        private_flag = _extract_private_flag(user)
        if private_flag is not None:
            result["is_private"] = private_flag
        if isinstance(stats, dict):
            for field, sources in (("followers", ("followerCount",)), ("following", ("followingCount",)), ("likes", ("heartCount", "heart"))):
                for source in sources:
                    if source in stats and stats[source] is not None:
                        result[field] = int(stats[source])
                        break
        return True
    ctx_user = scope.get("webapp.app-context", {}).get("user", {})
    if isinstance(ctx_user, dict) and ctx_user.get("uniqueId", "").lower() == username.lower():
        uid = str(ctx_user.get("uid") or ctx_user.get("id") or "")
        if uid and not result.get("user_id"):
            result["user_id"] = uid
        created = creation_date(ctx_user.get("createTime") or ctx_user.get("create_time")) or creation_date_from_user_id(uid)
        if created and not result.get("created_date"):
            result["created_date"] = created
        if ctx_user.get("nickName") and not result.get("name"):
            result["name"] = ctx_user["nickName"]
        private_flag = _extract_private_flag(ctx_user)
        if private_flag is not None and "is_private" not in result:
            result["is_private"] = private_flag
    return False


_PRIVATE_SWITCH_SELECTOR = (
    "[role='switch'], input[type='checkbox'], [aria-checked='true'], [aria-checked='false'], "
    "button[class*='Switch'], div[class*='SwitchWrapper'], div[class*='Switch'], "
    "label[class*='Switch'], div[class*='Toggle'], button[class*='Toggle']"
)


def _switch_candidates(scope):
    found = []
    try:
        loc = scope.locator(_PRIVATE_SWITCH_SELECTOR)
        count = min(loc.count(), 16)
        for i in range(count):
            item = loc.nth(i)
            try:
                usable = item.evaluate("""el => {
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden') return false;
                    if (el.tagName === 'INPUT' && el.type === 'checkbox') {
                        const rect = el.getBoundingClientRect();
                        if (rect.width > 0 && rect.height > 0) return true;
                        const host = el.closest('label, [role=switch], [class*=Switch], [class*=switch], [class*=Toggle], [class*=toggle]') || el.parentElement;
                        if (!host) return false;
                        const hRect = host.getBoundingClientRect();
                        return hRect.width >= 16 && hRect.height >= 12;
                    }
                    const rect = el.getBoundingClientRect();
                    return rect.width >= 16 && rect.height >= 12 && rect.width <= 120 && rect.height <= 64;
                }""")
            except BrowserError:
                continue
            if usable:
                found.append(item)
    except BrowserError:
        return []
    return found


def _find_private_switch(page):
    frames = [page]
    try:
        frames.extend(f for f in page.frames if f != page.main_frame)
    except BrowserError:
        pass
    direct_selectors = (
        "[data-e2e='private-account-switch']",
        "[data-e2e='private-account-toggle']",
        "[data-e2e*='private-account'] [role='switch']",
        "[data-e2e*='private-account'] input[type='checkbox']",
        "[data-e2e*='private'] [role='switch']",
        "[data-e2e*='private'] input[type='checkbox']",
    )
    for frame in frames:
        for selector in direct_selectors:
            try:
                loc = frame.locator(selector)
                for i in range(min(loc.count(), 4)):
                    item = loc.nth(i)
                    if item.is_visible() or item.evaluate("el => el.tagName === 'INPUT' && el.type === 'checkbox'"):
                        return item
            except BrowserError:
                continue
        try:
            labels = frame.get_by_text(re.compile(r"^\s*(Tài khoản riêng tư|Private account)\s*$", re.I))
            for i in range(min(labels.count(), 8)):
                lbl = labels.nth(i)
                try:
                    if not lbl.is_visible():
                        continue
                except BrowserError:
                    continue
                for depth in range(1, 6):
                    ancestor = lbl.locator("xpath=" + "/".join([".."] * depth))
                    try:
                        text_len = ancestor.evaluate("el => (el.innerText || '').length")
                    except BrowserError:
                        break
                    if text_len > 600:
                        break
                    candidates = _switch_candidates(ancestor)
                    if len(candidates) == 1:
                        return candidates[0]
                    if len(candidates) > 1:
                        # Prefer a single input[type=checkbox] or [role=switch] inside the same control wrapper.
                        primary = []
                        for c in candidates:
                            try:
                                if c.evaluate("el => el.getAttribute('role') === 'switch' || (el.tagName === 'INPUT' && el.type === 'checkbox')"):
                                    primary.append(c)
                            except BrowserError:
                                continue
                        if len(primary) == 1:
                            return primary[0]
                        break
        except BrowserError:
            continue
    return None


def _switch_state(switch):
    try:
        return switch.evaluate("""el => {
            const read = node => {
                if (!node) return null;
                if (node.tagName === 'INPUT' && node.type === 'checkbox') return Boolean(node.checked);
                const ac = node.getAttribute('aria-checked');
                if (ac === 'true') return true;
                if (ac === 'false') return false;
                const ap = node.getAttribute('aria-pressed');
                if (ap === 'true') return true;
                if (ap === 'false') return false;
                const ds = (node.getAttribute('data-state') || node.getAttribute('data-checked') || '').toLowerCase();
                if (['checked', 'on', 'true'].includes(ds)) return true;
                if (['unchecked', 'off', 'false'].includes(ds)) return false;
                return null;
            };
            const direct = read(el);
            if (direct !== null) return direct;
            const nested = el.querySelector("input[type='checkbox'], [role='switch'], [aria-checked]");
            const nestedState = read(nested);
            if (nestedState !== null) return nestedState;
            const host = el.closest("[role='switch'], [aria-checked], label");
            const hostState = read(host);
            if (hostState !== null) return hostState;
            const cls = String(el.className || '');
            if (/(?:^|[-_ ])(unchecked|off|inactive)(?:$|[-_ ])/i.test(cls)) return false;
            if (/(?:^|[-_ ])(checked|active|selected|on)(?:$|[-_ ])/i.test(cls)) return true;
            return null;
        }""")
    except BrowserError:
        return None


def _click_switch(switch):
    try:
        switch.scroll_into_view_if_needed(timeout=3000)
    except BrowserError:
        pass
    try:
        if switch.is_visible():
            switch.click(timeout=5000)
            return True
    except BrowserError:
        pass
    try:
        switch.evaluate("""el => {
            const target = el.closest("label, [role='switch'], button, [class*=Switch], [class*=Toggle]") || el;
            target.click();
        }""")
        return True
    except BrowserError:
        return False


def _confirm_public_modal(page):
    frames = [page]
    try:
        frames.extend(f for f in page.frames if f != page.main_frame)
    except BrowserError:
        pass
    confirm_re = re.compile(
        r"^(Xác nhận|Chuyển đổi|Chuyển|Tắt|Tiếp tục|Switch|Confirm|Turn off|Continue|Switch to public)$",
        re.I,
    )
    cancel_re = re.compile(r"^(Hủy|Huỷ|Cancel|Đóng|Close)$", re.I)
    for frame in frames:
        try:
            dialogs = frame.locator("[role='dialog'], [aria-modal='true'], div[class*='Modal'], div[class*='Dialog']")
            for i in range(min(dialogs.count(), 8)):
                dialog = dialogs.nth(i)
                try:
                    if not dialog.is_visible():
                        continue
                    body = dialog.inner_text(timeout=1000)
                except BrowserError:
                    continue
                if not re.search(r"công khai|public|riêng tư|private", body, re.I):
                    continue
                buttons = dialog.locator("button, [role='button']")
                for j in range(min(buttons.count(), 10)):
                    btn = buttons.nth(j)
                    try:
                        if not btn.is_visible():
                            continue
                        label = re.sub(r"\s+", " ", btn.inner_text(timeout=800)).strip()
                    except BrowserError:
                        continue
                    if not label or cancel_re.match(label):
                        continue
                    if confirm_re.match(label):
                        try:
                            btn.click(timeout=5000)
                            return True
                        except BrowserError:
                            try:
                                btn.evaluate("el => el.click()")
                                return True
                            except BrowserError:
                                continue
        except BrowserError:
            continue
    return False


def ensure_public_account(page, control, report, known_private=None):
    """Ensure the signed-in TikTok account is public before running non-login workflows.

    Returns False when the account is confirmed public. Raises NeedsManual if the account is
    not logged in or the Private Account toggle cannot be verified/disabled.
    """
    if known_private is not True:
        live_private = _hydration_private_state(_read_hydration(page), own_only=True)
        if live_private is False:
            return False
    report("Kiểm tra chế độ riêng tư trong Cài đặt TikTok...")
    try:
        page.goto(SETTINGS_URL, wait_until="commit", timeout=60000)
    except BrowserError:
        raise NeedsManual("TikTok không phản hồi kịp khi mở trang Cài đặt riêng tư. Kiểm tra mạng hoặc proxy.") from None

    def settings_login_required():
        path = urlsplit(page.url or "").path.lower()
        return "/login" in path or visible(page, ["input[type='password']"]) is not None

    scrolled = False
    started = time.monotonic()

    def ready_or_login():
        nonlocal scrolled
        if settings_login_required():
            return "login"
        switch = _find_private_switch(page)
        if switch is not None:
            return switch
        if not scrolled and time.monotonic() - started >= 6:
            scrolled = True
            nav = visible(page, [
                "text=/^Quyền riêng tư$/i",
                "text=/^Privacy$/i",
                "[data-e2e='privacy-nav']",
            ])
            if nav:
                try:
                    nav.click(timeout=3000)
                except BrowserError:
                    pass
            try:
                page.evaluate("window.scrollBy(0, 320)")
            except BrowserError:
                pass
        return None

    report("Chờ nút Tài khoản riêng tư hiển thị trong Cài đặt...")
    found = wait_for(page, ready_or_login, control, 35)
    if found == "login":
        raise NeedsManual("Tài khoản chưa đăng nhập khi kiểm tra cài đặt riêng tư. Chạy đăng nhập trước.")
    if found is None:
        raise NeedsManual("Không thấy nút Tài khoản riêng tư trong Cài đặt TikTok sau khi chờ; kiểm tra thủ công.")

    state = _switch_state(found)
    if state is None:
        raise NeedsManual("Không xác định được trạng thái nút Tài khoản riêng tư trong Cài đặt; kiểm tra thủ công.")
    if state is False:
        report("Tài khoản đang ở chế độ công khai")
        return False

    report("Tài khoản đang để riêng tư; đang tắt chế độ riêng tư...")
    if not _click_switch(found):
        raise NeedsManual("Không bấm được nút tắt Tài khoản riêng tư; kiểm tra thủ công.")

    confirmed_dialog = False

    def turned_off():
        nonlocal confirmed_dialog
        if not confirmed_dialog and _confirm_public_modal(page):
            confirmed_dialog = True
        current = _find_private_switch(page)
        if current is None:
            return False
        return _switch_state(current) is False

    if not wait_for(page, turned_off, control, 15):
        raise NeedsManual("Chưa tắt được chế độ Tài khoản riêng tư trong Cài đặt TikTok; kiểm tra thủ công.")
    control.wait(1.5)
    latest = _find_private_switch(page)
    if latest is not None and _switch_state(latest) is True:
        raise NeedsManual("TikTok tự bật lại chế độ Tài khoản riêng tư sau khi tắt; kiểm tra thủ công.")
    report("Đã tắt chế độ riêng tư (chuyển sang công khai)")
    return False


def account_info(page, control):
    try:
        if not re.search(r"tiktok\.com/@([^/?]+)", page.url):
            page.goto("https://www.tiktok.com/profile", wait_until="domcontentloaded", timeout=45000)
        control.wait(2)
        if not re.search(r"tiktok\.com/@([^/?]+)", page.url):
            anchor = visible(page, ["a[data-e2e='nav-profile']", "a[data-e2e='profile-anchor']", "a[href^='/@'][aria-label='Profile']"])
            if anchor:
                anchor.click()
                control.wait(2)
        match = re.search(r"tiktok\.com/@([^/?]+)", page.url)
        username = match.group(1) if match else ""
        data = _read_hydration(page)
        if not username:
            scope = data.get("__DEFAULT_SCOPE__", {}) if isinstance(data, dict) else {}
            username = str(scope.get("webapp.app-context", {}).get("user", {}).get("uniqueId") or "").strip()
        if not username:
            raise AppError("Chưa xác định được trang hồ sơ của tài khoản đang đăng nhập.")
        result = {"username": username, "updated": datetime.now(timezone.utc).isoformat()}
        # Hydration data gives exact numeric values, user_id and creation date.
        # SPA navigation from /foryou or /profile leaves stale SSR JSON; reload /@username once if needed.
        if not _apply_hydration(result, data, username):
            try:
                page.goto(f"https://www.tiktok.com/@{username}", wait_until="domcontentloaded", timeout=45000)
                control.wait(2)
                _apply_hydration(result, _read_hydration(page), username)
            except BrowserError:
                pass
        for field, selector in (("followers", "followers-count"), ("following", "following-count"), ("likes", "likes-count")):
            loc = visible(page, [f"[data-e2e='{selector}']"])
            if field not in result and loc:
                result[field] = loc.inner_text().strip()
        avatar = visible(page, ["[data-e2e='user-avatar'] img", "img[class*='ImgAvatar']"])
        if not result.get("avatar") and avatar:
            result["avatar"] = avatar.get_attribute("src") or ""
        name = visible(page, ["[data-e2e='user-subtitle']"])
        if not result.get("name") and name:
            result["name"] = name.inner_text().strip()
        if "is_private" not in result:
            if visible(page, ["[data-e2e='private-account']", "text=/This account is private/i",
                              "text=/Tài khoản này là riêng tư/i", "text=/Tài khoản riêng tư/i"]):
                result["is_private"] = True
        if not result.get("created_date") and result.get("user_id"):
            created = creation_date_from_user_id(result["user_id"])
            if created:
                result["created_date"] = created
        return result
    except BrowserError:
        raise AppError("Không tải được trang hồ sơ TikTok để cập nhật thông tin.") from None
