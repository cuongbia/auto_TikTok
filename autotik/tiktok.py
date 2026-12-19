"""Browser operations. Selectors must be validated against the installed TikTok UI."""
from datetime import datetime, timezone
import json
import random
import re
import time
from playwright.sync_api import Error as BrowserError

from .mail import mail_provider
from .models import AppError, NeedsManual

LOGIN_URL = "https://www.tiktok.com/login/phone-or-email/email"
HOME_URL = "https://www.tiktok.com/foryou"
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


def upload(page, files, caption, kind, control, report, on_submit):
    from .publishing import upload as reference_upload
    return reference_upload(page, files, caption, kind, control, report, on_submit)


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
        if not result.get("created_date") and result.get("user_id"):
            created = creation_date_from_user_id(result["user_id"])
            if created:
                result["created_date"] = created
        return result
    except BrowserError:
        raise AppError("Không tải được trang hồ sơ TikTok để cập nhật thông tin.") from None
