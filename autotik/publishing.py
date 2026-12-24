"""Reference Studio flow: file/frame/CDP, caption, Post, Post now, content page."""
import random
import re
import time
from urllib.parse import urlsplit
from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout
from . import tiktok as web
from .models import Cancelled, NeedsManual
from .browser import close_upload_tab

STUDIO_UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload?from=webapp&lang=vi-VN&tab=video"
STUDIO_PHOTO_UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload?from=webapp&lang=vi-VN"
CONTENT_URL = "https://www.tiktok.com/tiktokstudio/content"
POST_SETTLE_SECONDS = 60


def scopes(page):
    return list(page.frames)


def ready_button(button):
    return (button.is_visible() and button.is_enabled()
            and button.get_attribute("disabled") is None
            and "disabled" not in (button.get_attribute("class") or "").lower()
            and all((button.get_attribute(name) or "").lower() != "true"
                    for name in ("aria-disabled", "data-disabled", "data-loading")))


def content_page(page):
    parsed = urlsplit(page.url)
    return parsed.hostname in ("www.tiktok.com", "tiktok.com") and parsed.path.startswith("/tiktokstudio/content")


def login_required(page):
    path = urlsplit(page.url).path.lower()
    return ("/login" in path or "2sv" in path or
            any(web.visible(frame, ["input[type='password']", "input[autocomplete='one-time-code']",
                                    "[data-e2e='login-modal']"]) for frame in scopes(page)))


def check_login(page):
    if login_required(page):
        raise NeedsManual("TikTok Studio yêu cầu đăng nhập hoặc xác minh. Kiểm tra lại profile.")


def studio_page(page):
    url = urlsplit(page.url)
    return url.scheme == "https" and url.hostname in ("www.tiktok.com", "tiktok.com") and url.path.startswith("/tiktokstudio/")


def next_popup(page):
    for frame in scopes(page):
        try:
            cancel = web.visible(frame, ["[role='dialog']:has-text('muốn thoát') button:text-is('Hủy')",
                                         "[role='dialog']:has-text('không được lưu') button:text-is('Hủy')",
                                         "[role='dialog']:has-text('want to leave') button:text-is('Cancel')",
                                         "[role='dialog']:has-text('want to exit') button:text-is('Cancel')"])
            if cancel and cancel.is_enabled():
                return cancel
            # Studio also uses plain overlay divs and tooltips with nested spans.
            for button in frame.locator("button:visible").filter(
                    has_text=re.compile(r"^\s*(Bật|Turn on|Đã hiểu|Got it|Chấp nhận tất cả|Accept all)\s*$", re.I)).all():
                if not button.is_enabled():
                    continue
                if button.inner_text().strip().lower() in ("bật", "turn on"):
                    # Do not switch on unrelated settings elsewhere on the upload page.
                    if not button.evaluate("""el => {
                        for (let box = el.parentElement; box && box !== document.body; box = box.parentElement) {
                            if (/kiểm tra (nội dung|tự động)|bản quyền|content check|copyright|automatic checks|check.*content/i.test(box.innerText)
                                && !box.querySelector('input[type=file], [contenteditable=true]')) return true;
                        }
                        return false;
                    }"""):
                        continue
                try:
                    button.click(trial=True, timeout=400)
                except BrowserError:
                    # A higher overlay can cover another still-visible prompt.
                    continue
                return button
        except BrowserError:
            continue
    return None


def dismiss_popups(page, control):
    # Re-scan from the top after each click. New overlays can appear in another frame.
    for _ in range(6):
        control.check()
        popup = next_popup(page)
        if not popup:
            return
        control.check()
        try:
            popup.click(timeout=1000)
        except BrowserError:
            continue
        control.wait(1.5)


def file_target(page, kind):
    for frame in scopes(page):
        try:
            for target in frame.locator("input[type='file']").all():
                accept = (target.get_attribute("accept") or "").lower()
                if kind == "photo" and not any(t in accept for t in ("image", ".jpg", ".jpeg", ".png", ".webp")):
                    continue
                if kind == "video" and "image" in accept and "video" not in accept:
                    continue
                return frame, target
        except BrowserError:
            continue
    return None


def cdp_file(page, files, kind="video"):
    session = page.context.new_cdp_session(page)
    try:
        root = session.send("DOM.getDocument")["root"]["nodeId"]
        nodes = session.send("DOM.querySelectorAll", {"nodeId": root, "selector": "input[type='file']"}).get("nodeIds") or []
        for node in nodes:
            attributes = session.send("DOM.getAttributes", {"nodeId": node}).get("attributes", [])
            attrs = dict(zip(attributes[::2], attributes[1::2]))
            accept = attrs.get("accept", "").lower()
            if kind == "photo" and not any(t in accept for t in ("image", ".jpg", ".jpeg", ".png", ".webp")):
                continue
            if kind == "video" and "image" in accept and "video" not in accept:
                continue
            if len(files) > 1 and "multiple" not in attrs:
                continue
            session.send("DOM.setFileInputFiles", {"nodeId": node, "files": [str(p.resolve()) for p in files]})
            return True
        return False
    finally:
        try:
            session.detach()
        except BrowserError:
            pass


def ordered_scopes(page, preferred=None):
    frames = scopes(page)
    return ([preferred] if preferred else []) + [f for f in frames if f != preferred]


def caption_editor(page, preferred=None):
    for frame in ordered_scopes(page, preferred):
        editor = web.visible(frame, ["div.notranslate[contenteditable='true']",
                                     "[data-e2e='caption-input'] [contenteditable='true']",
                                     "[data-e2e='caption-editor'] [contenteditable='true']",
                                     ".public-DraftEditor-content[contenteditable='true']",
                                     "[contenteditable='true'][role='textbox']", "[contenteditable='true']"])
        if editor:
            return editor
    return None


def write_caption(editor, caption, control):
    control.check()
    editor.click(timeout=1000)
    try:
        editor.evaluate("""(el,text) => {
            el.focus(); const range=document.createRange(); range.selectNodeContents(el);
            const selection=window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
            document.execCommand('delete'); if (text) document.execCommand('insertText',false,text);
            el.dispatchEvent(new Event('input',{bubbles:true}));
        }""", caption)
        if editor.inner_text().strip() != caption.strip():
            editor.fill(caption)
    except BrowserError:
        editor.fill(caption)


def post_button(page, preferred=None):
    for frame in scopes(page):
        target = web.visible(frame, ["button[data-e2e='post_video_button']", "button[data-e2e='post_photo_button']"])
        if target:
            return target if ready_button(target) else None
    post_name = re.compile(r"^\s*(Đăng|Post)\s*$", re.I)
    for frame in ordered_scopes(page, preferred):
        try:
            candidates = frame.get_by_role("button", name=post_name).or_(
                frame.locator("button, [role='button']").filter(has_text=post_name))
            for target in reversed(candidates.all()):
                if ready_button(target):
                    return target
        except BrowserError:
            continue
    return None


def publication_evidence(page):
    evidence = set()
    for frame in scopes(page):
        for selector in ["text=/Your (video|post) (has been |was )?(uploaded|published|posted)/i",
                               "text=/Video của bạn đã được (đăng|tải lên)/i",
                               "text=/Bài (viết|đăng) của bạn đã được đăng/i",
                               "button:text-is('Quản lý bài đăng')", "button:text-is('Manage your posts')",
                         "button:text-is('Đăng một video khác')", "button:text-is('Upload another video')"]:
            try:
                for item in frame.locator(selector).all()[:16]:
                    if item.is_visible():
                        evidence.add(item.inner_text().strip())
            except BrowserError:
                continue
    return evidence


def success(page, baseline):
    return content_page(page) or bool(publication_evidence(page) - baseline)


POST_NOW = re.compile(r"^\s*(?:Đăng\s+ngay|Post\s+now)\s*$", re.I)


def post_now_target(page, control):
    """Studio may render the action as a nested label inside a custom button."""
    for frame in scopes(page):
        buttons = frame.get_by_role("button", name=POST_NOW).or_(
            frame.locator("button, [role=button]").filter(has_text=POST_NOW))
        # A plain clickable div is only valid inside the continuation prompt.
        labels = frame.get_by_text(POST_NOW)
        for candidates, plain in ((buttons, False), (labels, True)):
            for target in candidates.all():
                control.check()
                if not target.is_visible():
                    continue
                if plain:
                    if not target.evaluate(r"""el => {
                        if (el.closest('button,[role=button],[contenteditable=true]')) return false;
                        for (let box=el.parentElement; box && box!==document.body; box=box.parentElement) {
                            if (box.querySelector('[contenteditable=true],input[type=file]')) return false;
                            const text=box.innerText || '';
                            if (/Tiếp\s+tục\s+đăng|Continue\s+posting/i.test(text)
                                && /Hủy|Huỷ|Cancel/i.test(text)) return true;
                        }
                        return false;
                    }"""):
                        continue
                if not ready_button(target) or target.evaluate(
                        """el => !!el.closest('[aria-disabled=true],[disabled],[contenteditable=true]')"""):
                    continue
                try:
                    target.click(trial=True, timeout=600)
                except BrowserError:
                    continue
                return target
    return None


ADD_SOUND = re.compile(r"^\s*\+?\s*(Thêm âm thanh|Add sounds?)\s*$", re.I)
SOUND_SEARCH = re.compile(r"Tìm kiếm âm thanh|Tìm âm thanh|Search (for )?sounds?", re.I)
USE_SOUND = re.compile(r"^\s*(Use|Sử dụng|Dùng)\s*$", re.I)


def add_sound_button(page):
    for frame in scopes(page):
        for candidates in (frame.get_by_role("button", name=ADD_SOUND), frame.get_by_text(ADD_SOUND)):
            for target in candidates.all():
                if target.is_visible():
                    return target
    return None


def sound_search(page):
    for frame in scopes(page):
        box = frame.get_by_placeholder(SOUND_SEARCH)
        if box.count() and box.first.is_visible():
            return frame, box.first
    return None


def sound_results(frame):
    """Visible "Use" buttons with the text of their row, in list order."""
    results = []
    for target in frame.get_by_role("button", name=USE_SOUND).all():
        if target.is_visible() and target.is_enabled():
            row = target.evaluate("""el => {
                const own = el.innerText.trim();
                let box = el.parentElement;
                while (box && box.innerText.trim() === own) box = box.parentElement;
                return box ? box.innerText.replace(own, '').trim() : '';
            }""")
            results.append((row, target))
    return results


def add_sound(page, term, control, report):
    """Pick a TikTok sound for a photo post. Empty term: a random suggested sound.

    Raises before anything is posted, so a photo is never published without its sound.
    """
    failed = "Chưa thêm được nhạc cho bài ảnh ({}). Chưa gửi bài."
    term = term.strip()
    report(f"[91%] Chọn nhạc: {term}" if term else "[91%] Chọn nhạc đề xuất")
    try:
        opener = web.wait_for(page, lambda: add_sound_button(page), control, 20)
        if not opener:
            raise NeedsManual(failed.format("không thấy nút Thêm âm thanh / Add sound"))
        opener.click(timeout=5000)
        found = web.wait_for(page, lambda: sound_search(page), control, 20)
        if not found:
            raise NeedsManual(failed.format("không mở được hộp Âm thanh"))
        frame, box = found
        if not web.wait_for(page, lambda: sound_results(frame), control, 20):
            raise NeedsManual(failed.format("danh sách âm thanh trống"))
        if term:
            suggested = [row for row, _ in sound_results(frame)]
            box.fill(term)
            box.press("Enter")

            def searched():
                results = sound_results(frame)
                return results if [row for row, _ in results] != suggested else None
            # An unchanged list may still be the suggestions: never pick from it.
            if not web.wait_for(page, searched, control, 20):
                raise NeedsManual(failed.format(f"không có kết quả cho “{term}”"))
            control.wait(2)  # Let a partially loaded result list settle.
        results = sound_results(frame)
        if not results:
            raise NeedsManual(failed.format(f"không có kết quả cho “{term}”"))
        row, target = results[0] if term else random.choice(results)
        control.check()
        target.click(timeout=5000)
        if not web.wait_for(page, lambda: sound_search(page) is None, control, 20):
            raise NeedsManual(failed.format("hộp Âm thanh không đóng sau khi chọn"))
    except BrowserError:
        raise NeedsManual(failed.format("lỗi thao tác trên Studio")) from None
    report("[91%] Đã chọn nhạc: " + " ".join(row.split())[:80])


def upload(page, files, caption, kind, control, report, on_submit, sound=None):
    try:
        return _upload(page, files, caption, kind, control, report, on_submit, sound)
    except Cancelled:
        # The active CDP connection is still available before the worker shuts down.
        close_upload_tab(page)
        raise


def _upload(page, files, caption, kind, control, report, on_submit, sound=None):
    report("[75%] Mở TikTok Studio để kiểm tra phiên đăng nhập")
    try:
        page.goto(STUDIO_PHOTO_UPLOAD_URL if kind == "photo" else STUDIO_UPLOAD_URL, wait_until="commit", timeout=60000)
    except BrowserTimeout:
        raise NeedsManual("TikTok Studio không phản hồi sau 60 giây. Kiểm tra kết nối hoặc proxy.") from None
    report("[78%] Chờ ô tải nội dung trên Studio (tối đa 60 giây)")
    login_since = None
    switched_photo = False
    photo_switch_selectors = [
        "button:has-text('Upload photos')", "button:has-text('Tải ảnh lên')",
        "[role='tab']:has-text('Photo')", "[role='tab']:has-text('Ảnh')",
        "[role='button']:has-text('Upload photos')", "[role='button']:has-text('Tải ảnh lên')",
        "button:has-text('Photos')", "button:has-text('Ảnh')",
    ]
    def find_input():
        nonlocal login_since, switched_photo
        if login_required(page):
            if login_since is None:
                login_since = time.monotonic()
            if time.monotonic() - login_since >= 15:
                check_login(page)
            return None
        login_since = None
        if not studio_page(page):
            return None
        dismiss_popups(page, control)
        found = file_target(page, kind)
        if found:
            return found
        if kind == "photo" and not switched_photo:
            for frame in scopes(page):
                photos = web.visible(frame, photo_switch_selectors)
                if photos and photos.is_enabled():
                    try:
                        photos.click(timeout=2000)
                        switched_photo = True
                        break
                    except BrowserError:
                        continue
            return file_target(page, kind)
        return None
    target = web.wait_for(page, find_input, control, 60)
    check_login(page)
    if not studio_page(page):
        raise NeedsManual("Không mở được trang tải lên của TikTok Studio. Chưa gửi file.")
    if not target:
        try:
            loaded = cdp_file(page, files, kind=kind)
        except BrowserError:
            loaded = False
        if not loaded:
            if kind == "photo":
                raise NeedsManual("Giao diện này chưa có ô tải ảnh; không chuyển ảnh thành video.")
            raise NeedsManual("Studio chưa hiện ô tải video sau 60 giây. Kiểm tra kết nối và giao diện Studio.")
    else:
        frame, element = target
        if len(files) > 1 and element.get_attribute("multiple") is None:
            raise NeedsManual("Ô tải ảnh hiện tại không nhận bộ ảnh.")
        control.check()
        report(f"[82%] Nạp {len(files)} ảnh trực tiếp từ ổ đĩa" if kind == "photo" else "[82%] Nạp file trực tiếp từ ổ đĩa")
        loaded = False
        if kind == "video" and frame == page.main_frame and any(p.stat().st_size > 50 * 1024 * 1024 for p in files):
            try:
                loaded = cdp_file(page, files, kind=kind)
            except BrowserError:
                pass
        if not loaded:
            try:
                element.set_input_files([str(p.resolve()) for p in files], timeout=90000)
            except BrowserError:
                if frame != page.main_frame or not cdp_file(page, files, kind=kind):
                    raise NeedsManual("Chưa nạp được file vào Studio; giữ profile để kiểm tra.") from None
    report("[85%] Chờ TikTok tải và mã hóa nội dung (12s)")
    control.wait(12)
    work_frame = target[0] if target else page.main_frame
    report("[88%] Kiểm tra popup nội dung, cookie và hướng dẫn")

    def fill_when_ready():
        check_login(page)
        dismiss_popups(page, control)
        editor = caption_editor(page, work_frame)
        if not editor:
            return False
        report("[90%] Điền nguyên caption và hashtag đã chọn")
        write_caption(editor, caption, control)
        return True

    if not web.wait_for(page, fill_when_ready, control, 30):
        raise NeedsManual("Không thể điền caption. Kiểm tra popup trên Studio. Chưa gửi lệnh đăng.")

    if kind == "photo" and sound is not None:
        add_sound(page, sound, control, report)

    def ready_post():
        check_login(page)
        dismiss_popups(page, control)
        button = post_button(page, work_frame)
        if button:
            # Test pointer access before committing the one-shot submission.
            button.click(trial=True, timeout=1000)
        return button
    report("[92%] Chờ nút Đăng chính sẵn sàng")
    button = web.wait_for(page, ready_post, control, 180)
    if not button:
        raise NeedsManual("Nút Đăng chưa sẵn sàng; kiểm tra tải file/bản quyền. Chưa gửi bài.")
    baseline = publication_evidence(page)
    control.check()
    on_submit()
    report("[93%] Bấm Đăng; chờ popup Đăng ngay hoặc xác nhận xuất bản")
    try:
        control.check()
        button.click(timeout=3000, no_wait_after=True)
    except BrowserError:
        raise NeedsManual("Đã bắt đầu gửi bài nhưng click chưa rõ kết quả. Giữ profile và không tự đăng lại.") from None
    confirmed_click = False
    def confirmation():
        nonlocal confirmed_click
        check_login(page)
        if success(page, baseline):
            return True
        if not confirmed_click:
            confirm = post_now_target(page, control)
            if confirm is not None:
                report("[94%] Đã thấy Đăng ngay, đang xác nhận")
                control.check()
                try:
                    confirm.click(timeout=1500, no_wait_after=True)
                except BrowserError:
                    # Navigation or a lost CDP response may follow a successful click.
                    confirmed_click = True
                    report("[94%] Chưa rõ kết quả bấm Đăng ngay, đang kiểm tra và không bấm lại")
                    return False
                confirmed_click = True
                report("[94%] Đã bấm Đăng ngay, đang chờ TikTok xác nhận")
                return success(page, baseline)
        dismiss_popups(page, control)
        return False
    if not web.wait_for(page, confirmation, control, 180):
        raise NeedsManual("Chưa có xác nhận xuất bản sau lệnh Đăng/Đăng ngay. Giữ file và profile; không tự gửi lại.")
    report("[95%] TikTok đã xác nhận xuất bản")


def finish_upload(page, control, report, progress, save_progress):
    def safe_goto_content():
        try:
            page.goto(CONTENT_URL, wait_until="domcontentloaded", timeout=45000)
        except BrowserError:
            pass

    def has_post_button():
        try:
            return any(web.visible(frame, ["button[data-e2e='post_video_button']"]) for frame in scopes(page))
        except BrowserError:
            return False

    if progress.get("content_checked") and not content_page(page) and not has_post_button():
        safe_goto_content()
    if not progress.get("content_checked"):
        for _ in range(15):
            control.check()
            if content_page(page):
                break
            dismiss_popups(page, control)
            try:
                manage = next((b for frame in scopes(page)
                               for b in frame.locator("button:text-is('Quản lý bài đăng'), button:text-is('Manage your posts')").all()
                               if b.is_visible() and b.is_enabled()), None)
                if manage:
                    manage.click(timeout=5000, no_wait_after=True)
            except BrowserError:
                pass
            if content_page(page):
                break
            control.wait(1)
        if not content_page(page) and not has_post_button():
            safe_goto_content()
        progress["content_checked"] = True
        save_progress()
    remaining = progress.setdefault("remaining", POST_SETTLE_SECONDS)
    while remaining > 0:
        if hasattr(control, "boundary"):
            control.boundary()
        report(f"[97%] Đã đăng; chờ xác nhận trên Studio ({remaining}s)")
        step = min(10, remaining)
        control.wait(step)
        remaining -= step
        progress["remaining"] = remaining
        save_progress()
    report("[100%] Hoàn tất thời gian xác nhận bài đăng")
