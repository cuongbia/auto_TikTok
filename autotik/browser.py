"""Attach to GPM's existing browser/context, following the reference CDP flow."""
import inspect
import time
from urllib.parse import urlsplit, urlunsplit, quote
import requests
from playwright.sync_api import Error as BrowserError
from .models import NeedsManual
from .window import Placement, window_bounds
from .processes import capture_process


def browser_process(browser, endpoint):
    if urlsplit(endpoint).hostname not in ("localhost", "127.0.0.1", "::1"):
        return None
    try:
        session = browser.new_browser_cdp_session()
        try:
            data = session.send("SystemInfo.getProcessInfo")
            for entry in data.get("processInfo", []):
                if entry.get("type") == "browser":
                    return capture_process(entry.get("id"))
        finally:
            try:
                session.detach()
            except BrowserError:
                pass
    except (BrowserError, ValueError, TypeError):
        return None


def is_upload_url(value):
    url = urlsplit(value)
    return (url.scheme == "https" and url.hostname in ("www.tiktok.com", "tiktok.com")
            and url.path.rstrip("/") == "/tiktokstudio/upload")


def close_upload_tab(page):
    """Discard only the Studio upload tab when stopping its profile."""
    try:
        if is_upload_url(page.url) and not page.is_closed():
            page.close(run_before_unload=False)
    except BrowserError:
        # GPM shutdown and process verification still run after disconnect.
        pass


def close_blocked_upload(endpoint):
    # A pending beforeunload dialog can block Playwright's CDP initialization.
    url = urlsplit(endpoint)
    if url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1", "::1"):
        return
    base = f"http://{url.netloc}/json/"
    with requests.Session() as http:
        http.trust_env = False
        targets = http.get(base + "list", timeout=(1, 2), allow_redirects=False).json()
        for target in targets:
            if target.get("type") == "page" and is_upload_url(target.get("url", "")):
                http.get(base + "close/" + quote(target["id"], safe=""), timeout=(1, 2), allow_redirects=False)


def close_cdp_browser(endpoint):
    """Close the actual browser process, not just its automation connection."""
    from playwright.sync_api import sync_playwright
    try:
        close_blocked_upload(endpoint)
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        pass
    with sync_playwright() as playwright:
        options = {"timeout": 5000}
        if "no_defaults" in inspect.signature(playwright.chromium.connect_over_cdp).parameters:
            options["no_defaults"] = True
        browser = playwright.chromium.connect_over_cdp(browser_socket(endpoint), **options)
        identity = browser_process(browser, endpoint)
        session = browser.new_browser_cdp_session()
        for context in browser.contexts:
            for page in context.pages:
                page.on("dialog", lambda dialog: dialog.accept() if dialog.type == "beforeunload" else dialog.dismiss())
                close_upload_tab(page)
        if not browser.is_connected():
            return identity
        try:
            session.send("Browser.close")
        except BrowserError:
            if browser.is_connected():
                raise
        return identity


def cdp_process(endpoint):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        options = {"timeout": 3000}
        if "no_defaults" in inspect.signature(playwright.chromium.connect_over_cdp).parameters:
            options["no_defaults"] = True
        browser = playwright.chromium.connect_over_cdp(browser_socket(endpoint), **options)
        return browser_process(browser, endpoint)


def restore_window(context, page, slot, report):
    """Correct Global cores that restore old/maximized bounds despite start params.

    Keep the native viewport and profile fingerprint; only resize the OS window.
    Scale itself is set on launch, not through page zoom/emulation.
    """
    session = None
    try:
        session = context.new_cdp_session(page)
        window = session.send("Browser.getWindowForTarget")
        window_id = window["windowId"]
        if window.get("bounds", {}).get("windowState") != "normal":
            session.send("Browser.setWindowBounds", {"windowId": window_id,
                         "bounds": {"windowState": "normal"}})
        desired = window_bounds(slot)
        session.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": desired})
        actual = session.send("Browser.getWindowBounds", {"windowId": window_id})["bounds"]
        # CDP reports DIP. At small launch scales a physical pixel spans several DIP.
        scale = slot.scale if isinstance(slot, Placement) else 1
        if any(abs(actual.get(key, -10000) - desired[key]) * scale > 2 for key in desired):
            report("GPM Global chưa áp dụng đúng kích thước cửa sổ Chrome; kiểm tra cửa sổ đang mở.")
    except (BrowserError, KeyError, TypeError):
        report("Không chỉnh được kích thước Chrome qua CDP; đang dùng cấu hình cửa sổ từ GPM.")
    finally:
        if session is not None:
            try:
                session.detach()
            except BrowserError:
                pass


def browser_socket(endpoint):
    parsed = urlsplit(endpoint)
    if parsed.scheme in ("ws", "wss"):
        return endpoint
    try:
        with requests.Session() as http:
            http.trust_env = False
            response = http.get(endpoint.rstrip("/") + "/json/version", timeout=(1, 2), allow_redirects=False)
            data = response.json() if response.status_code == 200 else {}
        socket = urlsplit(data.get("webSocketDebuggerUrl", ""))
        if (socket.scheme in ("ws", "wss") and not socket.username and not socket.password
                and socket.path.startswith("/devtools/browser/") and socket.port == parsed.port
                and socket.hostname in (parsed.hostname, "localhost", "127.0.0.1", "::1", "0.0.0.0")):
            return urlunsplit((socket.scheme, parsed.netloc, socket.path, socket.query, ""))
    except (requests.RequestException, ValueError, AttributeError):
        pass
    return endpoint


def connect_ready(chromium, endpoint, control, report, timeout=45):
    parsed = urlsplit(endpoint)
    try:
        valid = parsed.scheme in ("http", "https", "ws", "wss") and parsed.hostname and 0 < parsed.port < 65536 and not parsed.username and not parsed.password
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise NeedsManual("Địa chỉ CDP không hợp lệ; giữ profile để kiểm tra GPM.")
    deadline = time.monotonic() + timeout
    try:
        keep_defaults = "no_defaults" in inspect.signature(chromium.connect_over_cdp).parameters
    except (ValueError, TypeError):
        keep_defaults = False
    while time.monotonic() < deadline:
        control.check()
        try:
            options = {"timeout": max(1, int(min(5, deadline - time.monotonic()) * 1000))}
            if keep_defaults:
                options["no_defaults"] = True
            browser = chromium.connect_over_cdp(browser_socket(endpoint), **options)
            while time.monotonic() < deadline:
                control.check()
                if browser.contexts:
                    return browser
                if not browser.is_connected():
                    break
                control.wait(.2)
        except BrowserError:
            pass
        report("[20%] Đang chờ kết nối CDP và context GPM sẵn sàng")
        control.wait(.5)
    raise NeedsManual("Không kết nối được context CDP của GPM sau 45 giây. Giữ profile mở để kiểm tra.")


def existing_page(browser):
    if not browser.contexts:
        raise NeedsManual("GPM chưa có context trình duyệt; không tạo context mới làm mất cấu hình profile.")
    context = browser.contexts[0]
    pages = context.pages
    return context, pages[0] if pages else context.new_page()
