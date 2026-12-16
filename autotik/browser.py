"""Attach to GPM's existing browser/context, following the reference CDP flow."""
import inspect
import time
from urllib.parse import urlsplit, urlunsplit
import requests
from playwright.sync_api import Error as BrowserError
from .models import NeedsManual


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
