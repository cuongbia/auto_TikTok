"""GitHub Releases discovery/download; no account data is put in release packages."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from urllib.parse import urlsplit

import requests

from . import __version__
from .models import AppError


def version_tuple(value):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(value))
    if not match:
        raise AppError("Phiên bản phát hành phải có dạng v1.2.3.")
    return tuple(map(int, match.groups()))


def repository(value):
    value = value.strip().removeprefix("https://github.com/").removesuffix(".git").rstrip("/")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", value):
        raise AppError("Nhập repository GitHub theo dạng ten-tai-khoan/auto_TikTok.")
    return value


@dataclass
class Release:
    version: str
    notes: str
    url: str
    asset: dict
    checksum: str


class GitHubUpdates:
    def __init__(self, repo, token="", session=None):
        self.repo, self.token = repository(repo), token
        self.http = session or requests.Session()

    def _api(self, url, binary=False):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname != "api.github.com" or not parsed.path.startswith("/repos/" + self.repo + "/"):
            raise AppError("Địa chỉ cập nhật không thuộc repository đã chọn.")
        headers = {"Accept": "application/octet-stream" if binary else "application/vnd.github+json",
                   "User-Agent": "auto_TikTok/" + __version__, "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        try:
            response = self.http.get(url, headers=headers, timeout=(10, 45), stream=binary)
            response.raise_for_status()
            return response
        except requests.RequestException:
            raise AppError("Không đọc được GitHub Releases. Kiểm tra mạng, repository hoặc quyền truy cập.") from None

    def latest(self, current=__version__):
        try:
            data = self._api(f"https://api.github.com/repos/{self.repo}/releases/latest").json()
        except ValueError:
            raise AppError("GitHub trả dữ liệu phiên bản không hợp lệ.") from None
        if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
            raise AppError("Chưa có bản phát hành ổn định.")
        tag = data.get("tag_name", "")
        version = tag.removeprefix("v")
        if version_tuple(version) <= version_tuple(current):
            return None
        name = f"auto_TikTok-{version}-windows.zip"
        asset = next((a for a in data.get("assets", []) if a.get("name") == name and a.get("state", "uploaded") == "uploaded"), None)
        if not asset:
            raise AppError("Bản mới chưa có gói cập nhật Windows đúng tên.")
        digest = asset.get("digest") or ""
        checksum = digest.removeprefix("sha256:") if digest.startswith("sha256:") else ""
        if not re.fullmatch(r"[0-9a-fA-F]{64}", checksum):
            sums = next((a for a in data.get("assets", []) if a.get("name") == "SHA256SUMS"), None)
            if not sums:
                raise AppError("Bản phát hành chưa có SHA-256 để xác minh gói tải.")
            text = self._asset_response(sums).text
            for line in text.splitlines():
                match = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?" + re.escape(name), line.strip())
                if match:
                    checksum = match.group(1)
                    break
        if not re.fullmatch(r"[0-9a-fA-F]{64}", checksum):
            raise AppError("Không tìm thấy mã SHA-256 cho gói Windows.")
        return Release(version, str(data.get("body") or ""), f"https://github.com/{self.repo}/releases/tag/{tag}", asset, checksum.lower())

    def _asset_response(self, asset):
        if self.token:
            return self._api(asset["url"], binary=True)
        url = asset.get("browser_download_url", "")
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname != "github.com" or not parsed.path.startswith("/" + self.repo + "/releases/download/"):
            raise AppError("Gói tải không thuộc GitHub Releases đã chọn.")
        try:
            response = self.http.get(url, stream=True, timeout=(10, 45))
            response.raise_for_status()
            return response
        except requests.RequestException:
            raise AppError("Không tải được gói cập nhật từ GitHub.") from None

    def download(self, release, destination, progress=lambda current, total: None):
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".part")
        digest = hashlib.sha256()
        received = 0
        limit = 600 * 1024 * 1024
        try:
            response = self._asset_response(release.asset)
            total = int(release.asset.get("size") or 0)
            with partial.open("wb"):
                pass
            with partial.open("ab") as handle:
                for chunk in response.iter_content(1024 * 1024):
                    if not chunk:
                        continue
                    received += len(chunk)
                    if received > limit:
                        raise AppError("Gói cập nhật vượt giới hạn dung lượng.")
                    digest.update(chunk)
                    handle.write(chunk)
                    progress(received, total)
            if (total and received != total) or digest.hexdigest() != release.checksum:
                raise AppError("Gói tải bị thiếu hoặc sai SHA-256. App hiện tại tiếp tục hoạt động.")
            partial.replace(target)
            return target
        except (requests.RequestException, OSError):
            raise AppError("Tải cập nhật bị gián đoạn. Chưa thay đổi chương trình.") from None
        finally:
            partial.unlink(missing_ok=True)


def prepare_installer(archive, checksum, version, data_dir, update_id):
    if not getattr(sys, "frozen", False):
        raise AppError("Cập nhật tự động dùng trong bản EXE. Bản mã nguồn cần cập nhật bằng Git.")
    app_dir = Path(sys.executable).resolve().parent
    helper = app_dir / "auto_TikTok_updater.exe"
    if not helper.is_file():
        raise AppError("Thiếu auto_TikTok_updater.exe. Giải nén đầy đủ bộ cài mới.")
    stage = Path(tempfile.mkdtemp(prefix="auto_TikTok_update_"))
    copied_helper = stage / helper.name
    shutil.copy2(helper, copied_helper)
    plan = {"app_dir": str(app_dir), "archive": str(Path(archive).resolve()), "sha256": checksum,
            "version": version, "old_version": __version__, "data_dir": str(Path(data_dir).resolve()),
            "update_id": update_id, "nonce": uuid.uuid4().hex, "pid": __import__("os").getpid()}
    plan_file = stage / "plan.json"
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    return copied_helper, plan_file, plan


def launch_installer(helper, plan_file):
    import os
    environment = os.environ.copy()
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return subprocess.Popen([str(helper), "--plan", str(plan_file)], cwd=str(helper.parent), env=environment,
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
