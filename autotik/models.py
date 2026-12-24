from dataclasses import dataclass
import hashlib
import re
from urllib.parse import urlsplit


class AppError(Exception):
    """An error whose message is safe to show in the UI."""


class NeedsManual(AppError):
    pass


class OTPTimeout(NeedsManual):
    pass


class Cancelled(AppError):
    pass


class UpdateCheckpoint(AppError):
    pass


@dataclass(frozen=True)
class Credentials:
    account_id: str
    email: str
    password: str
    mail_password: str = ""
    provider: str = "webmail"


WEBMAIL_1MAIL_DOMAINS = {"1mailapi.com", "hncmail.com", "hncmail.shop"}
HOTMAIL_DOMAINS = {"hotmail.com", "outlook.com", "live.com", "hotmail.com.vn", "outlook.com.vn"}


def provider_for_email(email: str) -> str:
    domain = str(email).strip().rsplit("@", 1)[-1].lower()
    if domain in HOTMAIL_DOMAINS:
        return "hotmail"
    if domain in WEBMAIL_1MAIL_DOMAINS:
        return "webmail"
    return "mailtm"


def parse_account(line: str) -> Credentials:
    fields = [part.strip() for part in line.strip().split("|")]
    if len(fields) not in (3, 4) or not all(fields):
        raise AppError("Dùng id|mail|mk hoặc id|mail|mkmail|mk, không để trống trường.")
    identity, email = fields[:2]
    if not re.fullmatch(r"[^\s@|]+@[^\s@|]+\.[^\s@|]+", email):
        raise AppError("Trường thứ hai phải là địa chỉ email, không phải ID.")
    provider = provider_for_email(email)
    if len(fields) == 4:
        return Credentials(identity, email, fields[3], fields[2], provider)
    return Credentials(identity, email, fields[2], "", provider)


@dataclass(frozen=True)
class ProxySpec:
    raw: str
    rotate_url: str = ""

    @property
    def endpoint(self):
        return ":".join(self.raw.split(":")[:2]).lower()

    @property
    def identity(self):
        return hashlib.sha256(self.raw.encode("utf-8")).hexdigest()

    @property
    def storage_key(self):
        return hashlib.sha256((self.raw + "\0" + self.rotate_url).encode("utf-8")).hexdigest()

    @property
    def display_name(self):
        parts = self.raw.split(":", 3)
        user = parts[2] if len(parts) == 4 else "Không xác thực"
        return f"{self.endpoint} | {user} | #{self.storage_key[:8]}"

    @property
    def locks(self):
        keys = ["proxy:" + self.identity]
        if self.rotate_url:
            keys.append("rotate:" + hashlib.sha256(self.rotate_url.encode()).hexdigest())
        return keys


def parse_proxy(line: str, allow_empty=False) -> ProxySpec:
    if not line.strip() and allow_empty:
        return ProxySpec("")
    bits = line.strip().split("|", 1)
    raw = bits[0].strip()
    parts = raw.split(":", 3)
    if len(parts) not in (2, 4) or not all(parts):
        raise AppError("Proxy phải có dạng IP:Port:tk:mk|link xoay hoặc IP:Port|link xoay.")
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", parts[0]):
        raise AppError("Host proxy không hợp lệ.")
    try:
        port = int(parts[1])
        if not 1 <= port <= 65535:
            raise ValueError()
    except ValueError:
        raise AppError("Port proxy phải từ 1 đến 65535.") from None
    parts[0] = parts[0].lower()
    parts[1] = str(port)
    rotate = bits[1].strip() if len(bits) == 2 else ""
    if rotate:
        url = urlsplit(rotate)
        if url.scheme not in ("http", "https") or not url.hostname or url.fragment:
            raise AppError("Link xoay phải là URL HTTP/HTTPS hợp lệ, không có fragment.")
    return ProxySpec(":".join(parts), rotate)


DEFAULT_SETTINGS = {
    "hidden_columns": [], "page_size": 0,
    "hidden_groups": [], "sort_accounts": "", "groups_panel": True,
    "threads": 3, "gpm_url": "http://127.0.0.1:19995", "gpm_mode": "auto",
    "gpm_path": "", "browser_version": "", "mail_api_key": "",
    "watch_min": 5, "watch_max": 10, "watch_seconds_min": 8, "watch_seconds_max": 20,
    "deep_nurture_default": True, "deep_nurture_posts": 2,
    "deep_nurture_watch_min": 3, "deep_nurture_watch_max": 5,
    "like_enabled": True, "like_percent": 30, "comment_enabled": True,
    "comment_percent": 10, "comment_max": 2, "comments": "",
    "media_dir": "", "photo_dir": "", "media_kind": "video", "caption_mode": "manual",
    "caption_enabled": True, "hashtags_enabled": True,
    "caption": "", "captions": "", "hashtags": "", "photo_count": 1, "photo_min": 1, "photo_max": 1,
    "photo_sound_enabled": False, "photo_sounds": "",
    "allow_shared_media": True, "otp_timeout": 120, "theme": "dark",
    "delete_video_after_post": True, "delete_photo_after_post": False,
    "github_repo": "", "github_token": "", "auto_check_updates": True,
}
