"""Close a private headless Chrome through its real CDP endpoint; no live accounts."""
from pathlib import Path
import socket
import sys
import threading
import time
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, Error as BrowserError
from autotik.browser import close_cdp_browser, browser_process
from autotik.gpm import GPM
from autotik.models import DEFAULT_SETTINGS

with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
endpoint = f"http://127.0.0.1:{port}"
errors = []
def close():
    try:
        close_cdp_browser(endpoint)
    except Exception as exc:
        errors.append(type(exc).__name__)
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(
        executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe", headless=True,
        proxy={"server": "http://127.0.0.1:9"},
        args=[f"--remote-debugging-port={port}", "--disable-background-networking", "--disable-sync"])
    try:
        assert GPM(DEFAULT_SETTINGS).cdp_state(endpoint) == "open"
        identity = browser_process(browser, endpoint)
        assert identity, "Missing local Chrome process identity"
        worker = threading.Thread(target=close, daemon=True)
        page = browser.new_context().new_page()
        if "--pending" in sys.argv:
            page.route("**/*", lambda route: route.fulfill(content_type="text/html",
                body="""<button>Post</button><script>
                window.onbeforeunload=e=>{e.preventDefault();e.returnValue='';}
                </script>"""))
            page.goto("https://www.tiktok.com/tiktokstudio/upload")
            page.locator("button").click()
            with page.expect_event("dialog", timeout=3000) as prompt:
                page.context.new_cdp_session(page).send("Page.close")
            assert prompt.value.type == "beforeunload"
            print("BEFOREUNLOAD_PENDING", flush=True)
        worker.start()
        try:
            page.wait_for_timeout(10000)
        except BrowserError:
            pass
        worker.join(10)
        assert not worker.is_alive() and not errors, errors
        state = "unknown"
        for _ in range(30):
            state = GPM(DEFAULT_SETTINGS).cdp_state(endpoint, identity)
            if state == "closed":
                break
            time.sleep(.1)
        assert state == "closed", state
        print("CDP_CLOSE_OK original_process=closed real_accounts=0")
    finally:
        browser.close()
