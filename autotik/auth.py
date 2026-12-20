"""Email/password, Email verification, OTP, stabilization and /profile discovery."""
import random
import re
from urllib.parse import urlsplit
from playwright.sync_api import Error as BrowserError
from . import tiktok as web
from .mail import mail_configured
from .models import NeedsManual, OTPTimeout, AppError

PROFILE_URL = "https://www.tiktok.com/profile"
OTP_DELIVERY_WAIT = 15
OTP_MAX_ATTEMPTS = 3
OTP_RESEND_POLL_SECONDS = 45
LOGIN_SETTLE_RANGE = (30, 60)
OTP_SELECTORS = [
    "input[autocomplete='one-time-code']", "input[name='code']",
    "input[placeholder*='Nhập mã gồm 6 chữ số']", "input[placeholder*='6-digit']",
    "input[placeholder*='chữ số']", "input[placeholder*='Enter code']",
    "input[placeholder*='Nhập mã']", "input[placeholder*='mã xác minh']",
    "input[placeholder*='verification code' i]", "input[maxlength='6']:not([type='password'])",
]
CONFIRM_TEXT = re.compile(r"^\s*(?:Tiếp|Next|Xác\s+nhận|Tiếp\s+tục|Continue|Verify)\s*$", re.I)
SEND_CODE_TEXT = re.compile(r"^\s*(?:Send\s+code|Gửi\s+mã)\s*$", re.I)
RESEND_CODE_TEXT = re.compile(r"^\s*(?:Resend\s+code|Gửi\s+lại\s+mã|Resend|Gửi\s+lại|Send\s+code|Gửi\s+mã)\s*$", re.I)


def scopes(page):
    return list(page.frames)


def ready_control(element):
    try:
        if not element.is_visible() or not element.is_enabled():
            return False
        if element.get_attribute("disabled") is not None:
            return False
        if any((element.get_attribute(name) or "").lower() == "true"
               for name in ("aria-disabled", "data-disabled", "data-loading")):
            return False
        if re.search(r"(?:^|[\s_-])disabled(?:$|[\s_-])", (element.get_attribute("class") or "").lower()):
            return False
        return not element.evaluate("el => !!el.closest(\"[aria-disabled='true'],[disabled]\")")
    except BrowserError:
        return False


def type_value(locator, text, control):
    control.check()
    locator.click()
    locator.fill("")
    for character in str(text):
        control.check()
        locator.press_sequentially(character, delay=random.randint(45, 130))


def otp_boxes(page):
    for frame in scopes(page):
        try:
            split = [e for e in frame.locator("input[maxlength='1']").all() if e.is_visible()]
            if 4 <= len(split) <= 8:
                return split
            box = web.visible(frame, OTP_SELECTORS)
            if box:
                return [box]
            dialog = web.visible(frame, ["[role='dialog']:has-text('code')", "[role='dialog']:has-text('chữ số')",
                                         "[role='dialog']:has-text('xác minh')", "[role='dialog']:has-text('Verify')"])
            if dialog:
                box = web.visible(dialog, ["input[class*='tux-input']:not([type='password'])",
                                           "input:not([type='password']):not([type='hidden'])"])
                if box:
                    return [box]
        except BrowserError:
            continue
    return []


def email_method(page):
    for frame in scopes(page):
        found = web.visible(frame, [
            "div[class*='pc-home-item']:has-text('Email')",
            "div[class*='pc-home-item-content']:has-text('Email')",
            "[role='dialog'] button:has-text('Email')",
            "[role='dialog'] [role='button']:has-text('Email')",
            "[role='dialog'] [role='radio']:has-text('Email')",
            "[role='dialog'] li:has-text('Email')",
            "[role='dialog'] label:has-text('Email')",
        ])
        if found:
            return found
    return None


def _action_by_text(page, pattern):
    for frame in scopes(page):
        try:
            candidates = frame.get_by_role("button", name=pattern).or_(
                frame.locator("button, [role='button'], a").filter(has_text=pattern))
            for item in candidates.all()[:8]:
                if not ready_control(item):
                    continue
                try:
                    item.click(trial=True, timeout=600)
                    return item
                except BrowserError:
                    continue
            for item in frame.get_by_text(pattern).all()[:8]:
                if not ready_control(item):
                    continue
                allowed = item.evaluate(r"""el => {
                    if (el.closest('input, textarea, [contenteditable=true]')) return false;
                    const style = window.getComputedStyle(el);
                    if (style.pointerEvents === 'none') return false;
                    return style.cursor === 'pointer'
                        || !!el.closest('[role=dialog], [class*=verify], [class*=Verify], [class*=code], [class*=Code], [class*=btn], [class*=button]');
                }""")
                if not allowed:
                    continue
                try:
                    item.click(trial=True, timeout=600)
                    return item
                except BrowserError:
                    continue
        except BrowserError:
            continue
    return None


def send_code_button(page):
    return _action_by_text(page, SEND_CODE_TEXT)


def resend_code_button(page):
    return _action_by_text(page, RESEND_CODE_TEXT)


def _click_control(element):
    try:
        element.click(timeout=5000, no_wait_after=True)
        return True
    except BrowserError:
        try:
            element.evaluate("el => el.click()")
            return True
        except BrowserError:
            return False


def confirm_button(page):
    for frame in scopes(page):
        try:
            priority = [
                frame.locator("[role='dialog'] button, [role='dialog'] [role='button']").filter(has_text=CONFIRM_TEXT),
                frame.locator("button[data-e2e='verify-button'], [role='dialog'] button[type='submit']"),
                frame.get_by_role("button", name=CONFIRM_TEXT),
                frame.locator("button, [role='button'], a").filter(has_text=CONFIRM_TEXT),
            ]
            for locator in priority:
                for candidate in locator.all()[:12]:
                    if not ready_control(candidate):
                        continue
                    try:
                        candidate.click(trial=True, timeout=600)
                        return candidate
                    except BrowserError:
                        continue
            for candidate in frame.get_by_text(CONFIRM_TEXT).all()[:12]:
                if not ready_control(candidate):
                    continue
                is_action = candidate.evaluate(r"""el => {
                    if (el.closest('input, textarea, [contenteditable=true]')) return false;
                    const style = window.getComputedStyle(el);
                    const clickable = style.cursor === 'pointer' || !!el.closest('[class*=btn],[class*=button],[class*=Button],[role=button]');
                    for (let box = el.parentElement; box && box !== document.body; box = box.parentElement) {
                        const text = box.innerText || '';
                        if (box.getAttribute('role') === 'dialog'
                            || (/Verify|Xác\s*minh|Resend|Gửi\s*lại|6-digit|chữ\s*số|code/i.test(text)
                                && !box.querySelector('input[type=password]'))) {
                            return true;
                        }
                    }
                    return clickable;
                }""")
                if not is_action:
                    continue
                try:
                    candidate.click(trial=True, timeout=600)
                    return candidate
                except BrowserError:
                    continue
            if not web.visible(page, ["input[type='password']"]):
                for candidate in frame.locator("button[type='submit']").all()[:6]:
                    if not ready_control(candidate):
                        continue
                    try:
                        candidate.click(trial=True, timeout=600)
                        return candidate
                    except BrowserError:
                        continue
        except BrowserError:
            continue
    return None


def session_cookie(page):
    return any(c.get("name", "").lower() in ("sessionid", "sessionid_ss", "sid_tt") and c.get("value")
               and str(c.get("domain", "")).lstrip(".").lower() in ("tiktok.com", "www.tiktok.com")
               for c in page.context.cookies())


def authenticated(page):
    if email_method(page) or otp_boxes(page):
        return False
    path = urlsplit(page.url).path.lower()
    return web.logged_in(page) or (session_cookie(page) and "/login" not in path and "2sv" not in path)


def _goto(page, url, timeout=60000):
    try:
        page.goto(url, wait_until="commit", timeout=timeout)
    except BrowserError:
        raise NeedsManual("TikTok không phản hồi kịp (quá thời gian tải trang). Kiểm tra mạng hoặc proxy.") from None


def _page_username(page):
    match = re.search(r"/@([^/?&#]+)", page.url or "")
    if match:
        return match.group(1)
    anchor = web.visible(page, ["a[data-e2e='nav-profile']", "a[data-e2e='profile-anchor']",
                                "a[href^='/@'][aria-label='Profile']"])
    if anchor:
        try:
            match = re.search(r"/@([^/?&#]+)", anchor.get_attribute("href") or "")
            if match:
                return match.group(1)
        except BrowserError:
            pass
    data = web._read_hydration(page)
    if isinstance(data, dict):
        scope = data.get("__DEFAULT_SCOPE__", {})
        for candidate in (
            scope.get("webapp.user-detail", {}).get("userInfo", {}).get("user", {}).get("uniqueId"),
            scope.get("webapp.app-context", {}).get("user", {}).get("uniqueId"),
        ):
            name = str(candidate or "").strip().lstrip("@")
            if name:
                return name
    return ""


def profile_identity(page, control, report, settle, require_profile_session=False):
    if settle:
        remaining = random.randint(*LOGIN_SETTLE_RANGE)
        while remaining > 0:
            report(f"[85%] Đăng nhập thành công; chờ ổn định cookie ({remaining}s)")
            step = min(5, remaining)
            control.wait(step)
            remaining -= step
    if not settle and not require_profile_session:
        existing = _page_username(page)
        if existing:
            report("[100%] Đã có phiên đăng nhập sẵn")
            return {"username": existing}
    report("[95%] Vào /profile để lấy đúng TikTok ID")
    try:
        _goto(page, PROFILE_URL, timeout=45000)
    except NeedsManual:
        if not settle and not require_profile_session and authenticated(page):
            report("[100%] Đã có phiên đăng nhập; bỏ qua tải /profile chậm")
            return {}
        raise
    web.wait_for(
        page,
        lambda: bool(_page_username(page))
        or "/login" in urlsplit(page.url).path.lower()
        or "2sv" in page.url
        or email_method(page)
        or otp_boxes(page)
        or (require_profile_session and web.visible(page, ["input[type='password']"])),
        control,
        15,
    )
    control.wait(2)
    web.challenge(page)
    if ("/login" in urlsplit(page.url).path.lower()
            or "2sv" in page.url
            or email_method(page)
            or otp_boxes(page)
            or web.visible(page, ["input[type='password']"])):
        raise NeedsManual("TikTok yêu cầu đăng nhập lại khi mở /profile; giữ profile để kiểm tra.")
    username = _page_username(page)
    if require_profile_session and not username and not authenticated(page):
        raise NeedsManual("Không tìm thấy form email/mật khẩu và chưa xác nhận được tài khoản đã đăng nhập tại /profile; giữ profile để kiểm tra.")
    report("[100%] Đã đăng nhập và kiểm tra trang cá nhân")
    return {"username": username} if username else {}


def login(page, account, settings, control, report, provider_factory):
    report("[30%] Mở trang đăng nhập email/mật khẩu TikTok")
    _goto(page, web.LOGIN_URL, timeout=60000)
    if web.wait_for(page, lambda: authenticated(page) or web.visible(page, ["input[type='password']"]), control, 30) and authenticated(page):
        return profile_identity(page, control, report, settle=False)
    password = web.visible(page, ["input[type='password']"])
    if not password:
        method = web.visible(page, ["text=/Sử dụng số điện thoại.*email/i", "text=/Use phone.*email/i",
                                   "a:has-text('Email / Username')", "a:has-text('Email/Tên người dùng')"])
        if method:
            _click_control(method)
            password = web.wait_for(page, lambda: web.visible(page, ["input[type='password']"]), control, 15)
    username = web.visible(page, ["input[name='username']", "input[type='email']", "input[placeholder*='Email']",
                                 "input[placeholder*='tên người dùng']", "input[placeholder*='username']"])
    if not username or not password:
        report("[80%] Không thấy ô nhập tài khoản/mật khẩu; thử vào tiktok.com/profile để lấy thông tin")
        return profile_identity(page, control, report, settle=False, require_profile_session=True)
    report("[40%] Nhập email và mật khẩu TikTok")
    type_value(username, account["email"], control)
    control.wait(random.uniform(.4, .8))
    type_value(password, account["password"], control)
    control.wait(random.uniform(.5, 1))
    provider, baseline = None, None
    if mail_configured(account, settings):
        try:
            provider = provider_factory(account, settings)
            baseline = provider.baseline(control)
        except AppError:
            report("[45%] Chưa đọc được mốc thư; vẫn thử đăng nhập, chỉ lấy OTP khi có yêu cầu xác minh")
    submit = web.visible(page, ["button[data-e2e='login-button']", "button[type='submit']",
                                "button:text-is('Đăng nhập')", "button:text-is('Log in')"])
    report("[50%] Gửi đăng nhập; chờ lựa chọn xác minh hoặc OTP")
    control.check()
    if submit:
        if not submit.is_enabled():
            raise NeedsManual("Nút đăng nhập chưa sẵn sàng; giữ profile để kiểm tra.")
        if not _click_control(submit):
            password.press("Enter")
    else:
        password.press("Enter")
    control.wait(4)

    def response():
        return authenticated(page) or email_method(page) or otp_boxes(page)
    if not web.wait_for(page, response, control, 25):
        raise NeedsManual("TikTok chưa xác nhận đăng nhập; kiểm tra thông tin hoặc cửa sổ xác minh.")
    if authenticated(page):
        return profile_identity(page, control, report, settle=True)
    method = email_method(page)
    if provider is None:
        provider = provider_factory(account, settings)
    if method:
        baseline = provider.baseline(control)
        report("[60%] Popup xác minh: chọn Email")
        if not _click_control(method):
            raise NeedsManual("Không bấm được chọn phương thức Email; giữ profile để kiểm tra.")
    boxes = web.wait_for(page, lambda: otp_boxes(page), control, 15)
    if not boxes or provider is None:
        raise NeedsManual("Chưa có form OTP hoặc mốc thư mới; giữ profile để kiểm tra.")
    send = send_code_button(page)
    if send:
        baseline = provider.baseline(control)
        control.check()
        _click_control(send)
    if baseline is None:
        raise NeedsManual("Chưa có mốc thư mới an toàn cho OTP đã gửi; giữ profile để xác minh thủ công.")
    code = None
    for attempt in range(1, OTP_MAX_ATTEMPTS + 1):
        suffix = f" (lần {attempt}/{OTP_MAX_ATTEMPTS})" if attempt > 1 else ""
        for remaining in range(OTP_DELIVERY_WAIT, 0, -3):
            report(f"[65%] Chờ TikTok gửi OTP email mới{suffix} ({remaining}s)")
            control.wait(min(3, remaining))
        report(f"[70%] Đang lấy OTP mới từ hộp thư đã cấu hình{suffix}")
        poll_seconds = min(settings["otp_timeout"], OTP_RESEND_POLL_SECONDS) if attempt < OTP_MAX_ATTEMPTS else settings["otp_timeout"]
        try:
            code = provider.wait_code(baseline, control, poll_seconds)
            break
        except OTPTimeout:
            if attempt >= OTP_MAX_ATTEMPTS:
                raise OTPTimeout(f"Hết thời gian chờ OTP mới sau {OTP_MAX_ATTEMPTS} lần gửi mã. Kiểm tra email rồi chạy lại đăng nhập.") from None
            report(f"[65%] Chưa có OTP ở lần {attempt}/{OTP_MAX_ATTEMPTS}; chờ nút Gửi lại mã")
            resend = web.wait_for(page, lambda: resend_code_button(page), control, 25)
            if not resend:
                raise
            baseline = provider.baseline(control)
            control.check()
            if not _click_control(resend):
                raise NeedsManual("Không bấm được nút Gửi lại mã; giữ profile để kiểm tra.") from None
            report(f"[65%] Đã bấm gửi lại mã lần {attempt + 1}/{OTP_MAX_ATTEMPTS}")
    boxes = otp_boxes(page)
    if len(boxes) == 1:
        type_value(boxes[0], code, control)
    elif len(boxes) == len(code):
        for box, character in zip(boxes, code):
            type_value(box, character, control)
    else:
        raise NeedsManual("Số ô OTP không khớp mã nhận được; giữ profile để kiểm tra.")
    control.wait(1)
    if authenticated(page):
        return profile_identity(page, control, report, settle=True)
    confirm = web.wait_for(page, lambda: confirm_button(page), control, 10)
    if confirm:
        report("[80%] Xác nhận OTP bằng Tiếp/Next")
        control.check()
        try:
            confirm.click(timeout=5000, no_wait_after=True)
        except BrowserError:
            try:
                confirm.evaluate("el => el.click()")
            except BrowserError:
                confirm = None
    if not confirm or not web.wait_for(page, lambda: authenticated(page), control, 30):
        report("[80%] Cần thao tác thủ công. Bấm Tiếp trong Chrome để hoàn tất xác minh trong 120 giây.")
        if not web.wait_for(page, lambda: authenticated(page), control, 120):
            raise NeedsManual("Hết thời gian chờ xác nhận thủ công. Chưa lấy được TikTok ID.")
    return profile_identity(page, control, report, settle=True)
