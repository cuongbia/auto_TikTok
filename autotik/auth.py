"""Email/password, Email verification, OTP, stabilization and /profile discovery."""
import random
import re
from urllib.parse import urlsplit
from playwright.sync_api import TimeoutError as BrowserTimeout
from . import tiktok as web
from .models import NeedsManual, AppError

PROFILE_URL = "https://www.tiktok.com/profile"
OTP_DELIVERY_WAIT = 15
LOGIN_SETTLE_RANGE = (30, 60)
OTP_SELECTORS = [
    "input[autocomplete='one-time-code']", "input[name='code']",
    "input[placeholder*='Nhập mã gồm 6 chữ số']", "input[placeholder*='6-digit']",
    "input[placeholder*='chữ số']", "input[placeholder*='Enter code']",
]


def type_value(locator, text, control):
    control.check()
    locator.click()
    locator.fill("")
    for character in str(text):
        control.check()
        locator.press_sequentially(character, delay=random.randint(45, 130))


def otp_boxes(page):
    split = [e for e in page.locator("input[maxlength='1']").all() if e.is_visible()]
    if 4 <= len(split) <= 8:
        return split
    box = web.visible(page, OTP_SELECTORS)
    if box:
        return [box]
    dialog = web.visible(page, ["[role='dialog']:has-text('code')", "[role='dialog']:has-text('chữ số')",
                               "[role='dialog']:has-text('xác minh')"])
    if dialog:
        box = web.visible(dialog, ["input[class*='tux-input']:not([type='password'])"])
        if box:
            return [box]
    return []


def email_method(page):
    return web.visible(page, ["div[class*='pc-home-item']:has-text('Email')",
                              "div[class*='pc-home-item-content']:has-text('Email')",
                              "[role='dialog'] button:has-text('Email')",
                              "[role='dialog'] [role='button']:has-text('Email')"])


def session_cookie(page):
    return any(c.get("name", "").lower() in ("sessionid", "sessionid_ss", "sid_tt") and c.get("value")
               and str(c.get("domain", "")).lstrip(".").lower() in ("tiktok.com", "www.tiktok.com")
               for c in page.context.cookies())


def authenticated(page):
    if email_method(page) or otp_boxes(page):
        return False
    path = urlsplit(page.url).path.lower()
    return web.logged_in(page) or (session_cookie(page) and "/login" not in path and "2sv" not in path)


def profile_identity(page, control, report, settle):
    if settle:
        remaining = random.randint(*LOGIN_SETTLE_RANGE)
        while remaining > 0:
            report(f"[85%] Đăng nhập thành công; chờ ổn định cookie ({remaining}s)")
            step = min(5, remaining)
            control.wait(step)
            remaining -= step
    report("[95%] Vào /profile để lấy đúng TikTok ID")
    page.goto(PROFILE_URL, wait_until="domcontentloaded", timeout=25000)
    control.wait(3)
    web.challenge(page)
    if "/login" in urlsplit(page.url).path.lower() or "2sv" in page.url or email_method(page) or otp_boxes(page):
        raise NeedsManual("TikTok yêu cầu đăng nhập lại khi mở /profile; giữ profile để kiểm tra.")
    match = re.search(r"/@([^/?&#]+)", page.url)
    if not match:
        anchor = web.visible(page, ["a[data-e2e='nav-profile']", "a[data-e2e='profile-anchor']",
                                    "a[href^='/@'][aria-label='Profile']"])
        if anchor:
            match = re.search(r"/@([^/?&#]+)", anchor.get_attribute("href") or "")
    report("[100%] Đã đăng nhập và kiểm tra trang cá nhân")
    return {"username": match.group(1)} if match else {}


def login(page, account, settings, control, report, provider_factory):
    report("[30%] Mở trang đăng nhập email/mật khẩu TikTok")
    page.goto(web.LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
    if web.wait_for(page, lambda: authenticated(page) or web.visible(page, ["input[type='password']"]), control, 15) and authenticated(page):
        return profile_identity(page, control, report, settle=False)
    password = web.visible(page, ["input[type='password']"])
    if not password:
        method = web.visible(page, ["text=/Sử dụng số điện thoại.*email/i", "text=/Use phone.*email/i",
                                   "a:has-text('Email / Username')", "a:has-text('Email/Tên người dùng')"])
        if method:
            method.click()
        password = web.wait_for(page, lambda: web.visible(page, ["input[type='password']"]), control, 15)
    username = web.visible(page, ["input[name='username']", "input[type='email']", "input[placeholder*='Email']",
                                 "input[placeholder*='tên người dùng']", "input[placeholder*='username']"])
    if not username or not password:
        raise NeedsManual("Không tìm thấy form email/mật khẩu như app tham khảo; giữ profile để kiểm tra.")
    report("[40%] Nhập email và mật khẩu TikTok")
    type_value(username, account["email"], control)
    control.wait(random.uniform(.4, .8))
    type_value(password, account["password"], control)
    control.wait(random.uniform(.5, 1))
    provider, baseline = None, None
    if settings.get("mail_api_key"):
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
        submit.click()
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
    if not settings.get("mail_api_key", "").strip():
        raise NeedsManual("TikTok yêu cầu OTP nhưng máy này chưa có API key mail. Vào Cài đặt > API key 1Mail rồi chạy lại đăng nhập.")
    if method:
        if provider is None:
            provider = provider_factory(account, settings)
        baseline = provider.baseline(control)
        report("[60%] Popup xác minh: chọn Email")
        method.click()
    boxes = web.wait_for(page, lambda: otp_boxes(page), control, 15)
    if not boxes or provider is None:
        raise NeedsManual("Chưa có form OTP hoặc mốc thư mới; giữ profile để kiểm tra.")
    send = web.visible(page, ["button:has-text('Send code')", "button:has-text('Gửi mã')"])
    if send and send.is_enabled():
        baseline = provider.baseline(control)
        control.check()
        send.click()
    if baseline is None:
        raise NeedsManual("Chưa có mốc thư mới an toàn cho OTP đã gửi; giữ profile để xác minh thủ công.")
    for remaining in range(OTP_DELIVERY_WAIT, 0, -3):
        report(f"[65%] Chờ TikTok gửi OTP email mới ({remaining}s)")
        control.wait(min(3, remaining))
    report("[70%] Đang lấy OTP mới từ hộp thư đã cấu hình")
    code = provider.wait_code(baseline, control, settings["otp_timeout"])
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
    selectors = ["[role='dialog'] button:text-is('Tiếp')", "[role='dialog'] button:text-is('Next')",
                 "button:text-is('Tiếp')", "button:text-is('Next')", "button:text-is('Xác nhận')",
                 "button:text-is('Tiếp tục')", "button:text-is('Continue')",
                 "button[data-e2e='verify-button']", "[role='dialog'] button[type='submit']"]
    if not web.visible(page, ["input[type='password']"]):
        selectors.append("button[type='submit']")
    confirm = web.wait_for(page, lambda: next((b for s in selectors for b in page.locator(s).all()
                                             if b.is_visible() and b.is_enabled()), None), control, 10)
    if confirm:
        report("[80%] Xác nhận OTP bằng Tiếp/Next")
        control.check()
        try:
            confirm.click()
        except BrowserTimeout:
            confirm = None
    if not confirm or not web.wait_for(page, lambda: authenticated(page), control, 30):
        report("[80%] Cần thao tác thủ công. Bấm Tiếp trong Chrome để hoàn tất xác minh trong 120 giây.")
        if not web.wait_for(page, lambda: authenticated(page), control, 120):
            raise NeedsManual("Hết thời gian chờ xác nhận thủ công. Chưa lấy được TikTok ID.")
    return profile_identity(page, control, report, settle=True)
