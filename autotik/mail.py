import re
import time
import hashlib
import html
import json
import threading
from urllib.parse import quote

import requests

from .models import AppError, NeedsManual, OTPTimeout, provider_for_email

_rate_lock = threading.Lock()
_next_request = 0.0
_mailtm_rate_lock = threading.Lock()
_mailtm_next_request = 0.0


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


def mailtm_rate_limit(control=None):
    global _mailtm_next_request
    with _mailtm_rate_lock:
        now = time.monotonic()
        delay = max(0, _mailtm_next_request - now)
        _mailtm_next_request = max(now, _mailtm_next_request) + 0.25
    if control:
        control.wait(delay)
    else:
        time.sleep(delay)


def _strip_html(value):
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", value)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return html.unescape(text)


def _mailtm_sender(message):
    sender = message.get("from")
    if isinstance(sender, dict):
        return f"{sender.get('name') or ''} {sender.get('address') or ''}"
    return str(sender or "")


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
        raise OTPTimeout("Hết thời gian chờ OTP mới. Kiểm tra email rồi chạy lại đăng nhập.")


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
        raise OTPTimeout("Hết thời gian chờ thư TikTok mới trong Hotmail.")


class MailTM:
    def __init__(self, email, password, http=None):
        if not str(email or "").strip() or not str(password or "").strip():
            raise NeedsManual("Mail.tm cần mật khẩu mail. Nhập id|mail|mkmail|mk.")
        self.email = str(email).strip()
        self.password = str(password)
        self.http = http or requests.Session()
        self.token = ""

    def _authenticate(self, control=None):
        mailtm_rate_limit(control)
        try:
            response = self.http.post(
                "https://api.mail.tm/token",
                json={"address": self.email, "password": self.password},
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                timeout=(5, 15),
                allow_redirects=False,
            )
            if response.status_code in (401, 403, 422):
                raise NeedsManual("Mail.tm từ chối đăng nhập hộp thư (sai email hoặc mật khẩu mail).")
            if response.status_code == 429:
                raise AppError("Mail.tm đang giới hạn tần suất (429). Đợi một lát rồi thử lại.")
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError):
            raise AppError("Không kết nối được Mail.tm API. Kiểm tra mạng và thử lại.") from None
        token = data.get("token") if isinstance(data, dict) else ""
        if not token:
            raise AppError("Mail.tm không trả token xác thực hợp lệ.")
        self.token = str(token)
        return self.token

    def _get(self, path, control=None, retry_auth=True):
        if not self.token:
            self._authenticate(control)
        mailtm_rate_limit(control)
        try:
            response = self.http.get(
                "https://api.mail.tm/" + path.lstrip("/"),
                headers={"Authorization": "Bearer " + self.token, "Accept": "application/json"},
                timeout=(5, 15),
                allow_redirects=False,
            )
            if response.status_code == 401 and retry_auth:
                self.token = ""
                self._authenticate(control)
                return self._get(path, control, retry_auth=False)
            if response.status_code in (401, 403):
                raise NeedsManual("Mail.tm từ chối phiên đăng nhập hộp thư (401/403). Kiểm tra mật khẩu mail.")
            if response.status_code == 429:
                raise AppError("Mail.tm đang giới hạn tần suất (429). Đợi một lát rồi thử lại.")
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError):
            raise AppError("Không đọc được hộp thư Mail.tm. Kiểm tra mạng và thử lại.") from None

    def messages(self, control=None):
        data = self._get("messages?page=1", control)
        if isinstance(data, dict) and isinstance(data.get("hydra:member"), list):
            return data["hydra:member"]
        if isinstance(data, list):
            return data
        raise AppError("Mail.tm trả danh sách thư không hợp lệ.")

    def baseline(self, control=None):
        return {str(m["id"]) for m in self.messages(control) if m.get("id") is not None}

    def wait_code(self, baseline, control, seconds=120):
        deadline = time.monotonic() + seconds
        seen = set(baseline)
        while time.monotonic() < deadline:
            control.check()
            for message in self.messages(control):
                mid = str(message.get("id") or "")
                if not mid or mid in seen:
                    continue
                sender = _mailtm_sender(message)
                subject = str(message.get("subject") or "")
                intro = str(message.get("intro") or "")
                if "tiktok" in f"{sender} {subject} {intro}".lower():
                    match = re.search(r"(?<!\d)(\d{6})(?!\d)", subject)
                    if match:
                        return match.group(1)
                detail = self._get(f"messages/{quote(mid, safe='')}", control)
                if not isinstance(detail, dict):
                    continue
                merged = dict(message, **detail)
                sender = _mailtm_sender(merged)
                subject = str(merged.get("subject") or "")
                plain = str(merged.get("text") or "")
                raw_html = merged.get("html") or ""
                if isinstance(raw_html, list):
                    raw_html = " ".join(str(part or "") for part in raw_html)
                clean_html = _strip_html(str(raw_html))
                combined = f"{sender} {subject} {intro} {plain} {clean_html}"
                if "tiktok" not in combined.lower():
                    seen.add(mid)
                    continue
                for part in (subject, plain, clean_html, intro):
                    match = re.search(r"(?<!\d)(\d{6})(?!\d)", part)
                    if match:
                        return match.group(1)
                seen.add(mid)
            control.wait(3)
        raise OTPTimeout("Hết thời gian chờ OTP mới trong Mail.tm. Kiểm tra hộp thư rồi chạy lại đăng nhập.")


def account_provider(account):
    email = str(account.get("email") or "").strip()
    if "@" in email:
        return provider_for_email(email)
    return str(account.get("provider") or "webmail").lower()


def mail_configured(account, settings):
    provider = account_provider(account)
    if provider == "mailtm":
        return bool(str(account.get("mail_password") or "").strip())
    key = str(settings.get("mail_api_key") or "").strip()
    if provider == "hotmail":
        return bool(key and str(account.get("mail_password") or "").strip())
    return bool(key)


def mail_provider(account, settings):
    provider = account_provider(account)
    if provider == "mailtm":
        return MailTM(account.get("email", ""), account.get("mail_password", ""))
    key = str(settings.get("mail_api_key") or "").strip()
    if not key:
        raise NeedsManual("Chưa có API key mail trên máy này. Vào Cài đặt > API key 1Mail, lưu key rồi Kiểm tra mail.")
    if provider == "hotmail":
        return Hotmail(account.get("email", ""), account.get("mail_password", ""), key)
    return WebMail(account.get("email", ""), key)
