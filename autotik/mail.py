import re
import time
import hashlib
import json
import threading
from urllib.parse import quote

import requests

from .models import AppError, NeedsManual

_rate_lock = threading.Lock()
_next_request = 0.0


def rate_limit(control=None):
    global _next_request
    with _rate_lock:
        now = time.monotonic()
        delay = max(0, _next_request - now)
        _next_request = max(now, _next_request) + 1.25
    if control:
        control.wait(delay)
    else:
        time.sleep(delay)


class WebMail:
    def __init__(self, email, api_key, http=None):
        if not api_key.strip():
            raise NeedsManual("Chưa có API key mail riêng được cấu hình cho máy này.")
        self.email, self.key = email, api_key
        self.http = http or requests.Session()

    def _get(self, path, control=None):
        rate_limit(control)
        try:
            response = self.http.get("https://1mailapi.com/api/" + path, timeout=(5, 15), allow_redirects=False)
            if response.status_code in (401, 403):
                raise NeedsManual("1MailAPI từ chối API key. Kiểm tra API key 1Mail trong Cài đặt.")
            if response.status_code == 429:
                raise AppError("1MailAPI đang giới hạn tần suất (429). Đợi một phút rồi thử lại.")
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError):
            raise AppError("Không đọc được 1MailAPI. Kiểm tra API key và mạng.") from None

    def messages(self, control=None):
        data = self._get(f"messages/{quote(self.email, safe='')}/{quote(self.key, safe='')}", control)
        if not isinstance(data, list):
            raise AppError("1MailAPI trả danh sách thư không hợp lệ.")
        return data

    def baseline(self, control=None):
        # A failed baseline aborts the request instead of accepting an old OTP.
        return {str(m["id"]) for m in self.messages(control) if m.get("id") is not None}

    def wait_code(self, baseline, control, seconds=120):
        deadline = time.monotonic() + seconds
        seen = set(baseline)
        while time.monotonic() < deadline:
            control.check()
            for message in self.messages(control):
                mid = str(message.get("id", ""))
                if not mid or mid in seen:
                    continue
                full = message
                if not (message.get("content") or message.get("body")):
                    full = self._get(f"message/{quote(mid, safe='')}/{quote(self.key, safe='')}", control)
                    if isinstance(full, dict) and isinstance(full.get("data"), dict):
                        full = full["data"]
                if not isinstance(full, dict):
                    continue
                merged = dict(message, **full)
                text = " ".join(str(merged.get(k) or "") for k in ("subject", "body", "content", "from", "sender"))
                if "tiktok" not in text.lower():
                    continue
                match = re.search(r"(?<!\d)(\d{6})(?!\d)", text)
                if match:
                    return match.group(1)
                seen.add(mid)
            control.wait(3)
        raise NeedsManual("Hết thời gian chờ OTP mới. Kiểm tra email rồi chạy lại đăng nhập.")


class Hotmail:
    def __init__(self, email, password, api_key, http=None):
        if not api_key or not password:
            raise NeedsManual("Hotmail cần API key và mật khẩu mail. Nhập id|hotmail|mkhotmail|mk.")
        self.email, self.password, self.key = email, password, api_key
        self.http = http or requests.Session()

    @staticmethod
    def fingerprint(message):
        fields = {k: message.get(k) for k in ("time", "from_name", "from_addr", "subject", "preview", "codes")}
        return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def messages(self, control=None):
        rate_limit(control)
        try:
            response = self.http.post("https://1mailapi.com/api/hotmail/" + quote(self.key, safe=""),
                                      data={"email": self.email, "password": self.password},
                                      timeout=(5, 20), allow_redirects=False)
            if response.status_code == 401:
                raise NeedsManual("API Hotmail: sai API key (401).")
            if response.status_code == 404:
                raise NeedsManual("API Hotmail: mail chưa được admin nạp hoặc sai mật khẩu mail (404).")
            if response.status_code == 429:
                raise AppError("API Hotmail đang giới hạn tần suất (429). Đợi một phút rồi chạy lại đăng nhập.")
            response.raise_for_status()
            result = response.json()
        except (requests.RequestException, ValueError):
            raise AppError("Không đọc được API Hotmail. Kiểm tra mạng và cấu hình.") from None
        if (not isinstance(result, dict) or str(result.get("email", "")).lower() != self.email.lower()
                or not isinstance(result.get("messages"), list)):
            raise AppError("API Hotmail trả sai hộp thư hoặc dữ liệu thư không hợp lệ.")
        return result["messages"]

    def baseline(self, control=None):
        return {self.fingerprint(m) for m in self.messages(control)}

    def wait_code(self, baseline, control, seconds=120):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            control.check()
            for message in self.messages(control):
                if self.fingerprint(message) in baseline:
                    continue
                sender = str(message.get("from_name", "")) + " " + str(message.get("from_addr", ""))
                if "tiktok" not in sender.lower():
                    continue
                codes = message.get("codes") or []
                if isinstance(codes, str):
                    codes = [codes]
                for code in codes:
                    if re.fullmatch(r"\d{4,8}", str(code)):
                        return str(code)
                text = str(message.get("subject", "")) + " " + str(message.get("preview", ""))
                match = re.search(r"(?<!\d)(\d{4,8})(?!\d)", text)
                if match:
                    return match.group(1)
            control.wait(5)
        raise NeedsManual("Hết thời gian chờ thư TikTok mới trong Hotmail.")


def mail_provider(account, settings):
    key = str(settings.get("mail_api_key") or "").strip()
    if not key:
        raise NeedsManual("Chưa có API key mail trên máy này. Vào Cài đặt > API key 1Mail, lưu key rồi Kiểm tra mail.")
    if account["provider"] == "hotmail":
        return Hotmail(account["email"], account.get("mail_password", ""), key)
    return WebMail(account["email"], key)
