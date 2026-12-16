"""Browser operations. Selectors must be validated against the installed TikTok UI."""
from datetime import datetime, timezone
import json
import random
import re
import time

from .mail import mail_provider
from .models import AppError, NeedsManual

LOGIN_URL = "https://www.tiktok.com/login/phone-or-email/email"
HOME_URL = "https://www.tiktok.com/foryou"
UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload?from=webapp"


def visible(scope, selectors):
    for selector in selectors:
        loc = scope.locator(selector)
        for i in range(min(loc.count(), 12)):
            item = loc.nth(i)
            if item.is_visible():
                return item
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
        result = predicate()
        if result:
            return result
        # Let Playwright dispatch page events while staying responsive to stop/pause.
        page.wait_for_timeout(250)
    return None


def login(page, account, settings, control, report):
    page.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
    if wait_for(page, lambda: logged_in(page), control, 6):
        report("Phiên đăng nhập còn hiệu lực")
        return
    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
    control.wait(2)
    challenge(page)
    mail_input = visible(page, ["input[name='username']", "input[type='email']",
                                "input[placeholder*='Email']", "input[placeholder*='email']"])
    password_input = visible(page, ["input[type='password']"])
    if not mail_input or not password_input:
        raise NeedsManual("Không tìm thấy form email/mật khẩu. Dùng đăng nhập thủ công để kiểm tra giao diện.")
    # account_id is deliberately never used as a login credential.
    mail_input.fill(account["email"])
    password_input.fill(account["password"])
    provider, baseline = None, None
    if settings["mail_api_key"]:
        provider = mail_provider(account, settings)
        baseline = provider.baseline(control)
    button = visible(page, ["button[data-e2e='login-button']", "button[type='submit']"])
    if button is None or not button.is_enabled():
        raise NeedsManual("Nút đăng nhập chưa sẵn sàng. Kiểm tra tài khoản và form.")
    report("Đang đăng nhập bằng email")
    control.check()
    button.click()
    otp_selectors = ["input[autocomplete='one-time-code']", "input[name='code']", "input[placeholder*='6-digit']",
                     "input[placeholder*='6 chữ số']", "input[placeholder*='Enter code']"]
    result = wait_for(page, lambda: logged_in(page) or visible(page, otp_selectors), control, 25)
    if logged_in(page):
        return
    if result:
        if provider is None or baseline is None:
            provider = mail_provider(account, settings)
            raise NeedsManual("OTP đã được yêu cầu nhưng chưa có mốc thư mới. Đăng nhập thủ công hoặc chạy lại.")
        send = visible(page, ["button:has-text('Send code')", "button:has-text('Gửi mã')"])
        if send and send.is_enabled():
            baseline = provider.baseline(control)
            control.check()
            send.click()
        report("Đang chờ OTP email mới")
        code = provider.wait_code(baseline, control, settings["otp_timeout"])
        box = visible(page, otp_selectors)
        if not box:
            raise NeedsManual("Form OTP đã thay đổi. Kiểm tra profile.")
        box.fill(code)
        confirm = visible(page, ["button[data-e2e='verify-button']", "button[type='submit']",
                                  "button:has-text('Continue')", "button:has-text('Tiếp tục')"])
        if confirm is None or not confirm.is_enabled():
            raise NeedsManual("Đã nhận OTP nhưng chưa tìm thấy nút xác nhận.")
        control.check()
        confirm.click()
        if wait_for(page, lambda: logged_in(page), control, 25):
            return
    raise NeedsManual("Chưa xác nhận đăng nhập thành công. Kiểm tra mật khẩu, OTP hoặc xác minh trong profile.")


def require_login(page, control):
    page.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
    if not wait_for(page, lambda: logged_in(page), control, 10):
        raise NeedsManual("Tài khoản chưa đăng nhập. Chạy đăng nhập tự động hoặc thủ công trước.")


def interact(page, settings, control, report, progress=None, save_progress=None):
    progress = progress if progress is not None else {}
    save_progress = save_progress or (lambda: None)
    page.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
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
    page.goto(UPLOAD_URL, wait_until="domcontentloaded", timeout=45000)
    control.wait(3)
    challenge(page)
    if kind == "photo":
        photos = visible(page, ["button:has-text('Upload photos')", "button:has-text('Tải ảnh lên')",
                                "[role='tab']:has-text('Photo')", "[role='tab']:has-text('Ảnh')"])
        if photos:
            photos.click()
            control.wait(1)
    target = None
    for frame in page.frames:
        for element in frame.locator("input[type='file']").all():
            accept = (element.get_attribute("accept") or "").lower()
            if kind == "photo" and not any(t in accept for t in ("image", ".jpg", ".jpeg", ".png")):
                continue
            if kind == "video" and "image" in accept and "video" not in accept:
                continue
            target = element
            break
        if target is not None:
            break
    if target is None:
        if kind == "photo":
            raise NeedsManual("Giao diện TikTok này chưa có ô tải ảnh. Cần kiểm chứng hỗ trợ đăng ảnh trên profile này.")
        raise NeedsManual("Không tìm thấy ô tải video. Kiểm tra TikTok Studio hoặc phiên đăng nhập.")
    if len(files) > 1 and target.get_attribute("multiple") is None:
        raise NeedsManual("Ô tải ảnh hiện chỉ nhận một file; không thể đăng bộ ảnh ở giao diện này.")
    control.check()
    report("Đang tải nội dung lên TikTok")
    target.set_input_files([str(f.resolve()) for f in files], timeout=90000)
    editor = None
    work = None
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        control.check()
        challenge(page)
        for frame in page.frames:
            editor = visible(frame, ["[contenteditable='true'][data-text='true']", ".public-DraftEditor-content",
                                     "[contenteditable='true'][role='textbox']", "[contenteditable='true']"])
            if editor:
                work = frame
                break
        if editor:
            break
        page.wait_for_timeout(500)
    if not editor:
        raise NeedsManual("Tải file chưa hoàn tất hoặc chưa tìm thấy ô caption.")
    editor.fill(caption)
    report("Đang chờ nút đăng sẵn sàng")
    def post_button():
        for button in work.get_by_role("button", name=re.compile(r"^(Post|Đăng)$", re.I)).all():
            if button.is_visible() and button.is_enabled():
                return button
        return None
    button = wait_for(page, post_button, control, 180)
    if not button:
        raise NeedsManual("Nút Đăng chưa sẵn sàng. Kiểm tra lỗi file, bản quyền hoặc trường bắt buộc.")
    control.check()
    # Persist before the click: an ambiguous network error must not make this content retryable.
    on_submit()
    report("Đã gửi lệnh đăng; đang xác nhận")
    button.click(timeout=15000)
    def confirmed():
        for frame in page.frames:
            success = visible(frame, ["text=/Your (video|post) (has been |was )?(uploaded|published|posted)/i",
                                       "text=/Video của bạn đã được (đăng|tải lên)/i",
                                       "text=/Bài (viết|đăng) của bạn đã được đăng/i"])
            if success:
                return True
        return False
    if not wait_for(page, confirmed, control, 90):
        raise NeedsManual("Chưa xác nhận kết quả đăng. Nội dung được giữ lại, kiểm tra bài thực tế trước khi đăng lại.")
    report("TikTok xác nhận đã đăng bài")


def account_info(page, control):
    page.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)
    control.wait(2)
    anchor = visible(page, ["a[data-e2e='nav-profile']", "a[data-e2e='profile-anchor']", "a[href^='/@'][aria-label='Profile']"])
    if not anchor:
        icon = visible(page, ["[data-e2e='nav-profile']", "[data-e2e='profile-icon']"])
        if icon:
            icon.click()
            control.wait(2)
    else:
        anchor.click()
        control.wait(2)
    match = re.search(r"tiktok\.com/@([^/?]+)", page.url)
    if not match:
        raise AppError("Chưa xác định được trang hồ sơ của tài khoản đang đăng nhập.")
    username = match.group(1)
    result = {"username": username, "updated": datetime.now(timezone.utc).isoformat()}
    # Hydration data gives exact numeric values instead of abbreviated counters.
    payload = page.locator("script#__UNIVERSAL_DATA_FOR_REHYDRATION__")
    if payload.count():
        try:
            data = json.loads(payload.first.text_content())
            detail = data.get("__DEFAULT_SCOPE__", {}).get("webapp.user-detail", {}).get("userInfo", {})
            user, stats = detail.get("user", {}), detail.get("stats", {})
            if user.get("uniqueId", "").lower() == username.lower():
                result.update(user_id=str(user.get("id", "")), name=user.get("nickname", ""),
                              avatar=user.get("avatarThumb") or user.get("avatarMedium", ""))
                for field, source in (("followers", "followerCount"), ("following", "followingCount"), ("likes", "heartCount")):
                    if source in stats:
                        result[field] = int(stats[source])
        except (ValueError, TypeError, AttributeError):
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
    return result
