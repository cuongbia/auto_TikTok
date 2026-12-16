"""Windows DPAPI: encryption is tied to this Windows account and computer."""
import base64
import ctypes
from ctypes import wintypes
import os
import json
from pathlib import Path
import subprocess

from cryptography.fernet import Fernet, InvalidToken

from .models import AppError


class Blob(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_byte))]


def _transform(value: bytes, decrypt=False, machine=False) -> bytes:
    if os.name != "nt":
        raise AppError("Kho bí mật hiện hỗ trợ Windows DPAPI.")
    buffer = ctypes.create_string_buffer(value)
    source = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    target = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    method = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    method.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    method.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not method(ctypes.byref(source), None, None, None, None, 5 if machine and not decrypt else 1, ctypes.byref(target)):
        raise AppError("Không đọc/ghi được kho bí mật Windows. Dùng đúng tài khoản Windows đã lưu.")
    try:
        return ctypes.string_at(target.data, target.length)
    finally:
        kernel.LocalFree(target.data)


def seal(value: str) -> str:
    return base64.b64encode(_transform(value.encode("utf-8"))).decode("ascii") if value else ""


def unseal(value: str) -> str:
    return _transform(base64.b64decode(value), True).decode("utf-8") if value else ""


def seal_machine(value: str) -> str:
    return base64.b64encode(_transform(value.encode("utf-8"), machine=True)).decode("ascii")


def protect_file(path, extra_user=None):
    """Remove inherited access and grant only the current Windows principal and SYSTEM."""
    if os.name != "nt":
        os.chmod(path, 0o600)
        return
    import csv
    result = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise AppError("Không xác định được người dùng để bảo vệ khóa mã hóa.")
    rows = list(csv.reader(result.stdout.splitlines()))
    sid = next((row[1] for row in rows if len(row) > 1 and row[1].startswith("S-1-")), None)
    if not sid:
        raise AppError("Không xác định được SID Windows để bảo vệ khóa mã hóa.")
    grants = [f"*{sid}:(F)", "*S-1-5-18:(F)"]
    if extra_user:
        grants.append(extra_user + ":(F)")
    result = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", *grants],
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise AppError("Không thiết lập được quyền riêng tư cho khóa mã hóa. Chưa lưu bí mật.")


class SecretBox:
    def __init__(self, directory):
        self.path = Path(directory) / "vault.key"
        if self.path.exists():
            try:
                document = json.loads(self.path.read_text(encoding="ascii"))
                self.mode = document["mode"]
                if self.mode not in ("dpapi", "windows-acl"):
                    raise ValueError("Unknown vault mode")
                key = unseal(document["key"]) if self.mode == "dpapi" else document["key"]
                self.fernet = Fernet(key.encode("ascii"))
            except (ValueError, KeyError, InvalidToken):
                raise AppError("Khóa mã hóa bị hỏng. Khôi phục vault.key từ bản sao lưu cùng dữ liệu.") from None
            return
        key = Fernet.generate_key().decode("ascii")
        try:
            wrapped = seal(key)
            self.mode = "dpapi"
        except AppError:
            # Some managed Windows accounts have no DPAPI profile. Still encrypt the database;
            # protect the separate master key with a restrictive OS ACL, never plaintext secrets.
            wrapped, self.mode = key, "windows-acl"
        self.path.write_text(json.dumps({"mode": self.mode, "key": wrapped}), encoding="ascii")
        try:
            protect_file(self.path)
        except Exception:
            self.path.unlink(missing_ok=True)
            raise
        self.fernet = Fernet(key.encode("ascii"))

    def seal(self, value):
        return self.fernet.encrypt(value.encode("utf-8")).decode("ascii") if value else ""

    def unseal(self, value):
        try:
            return self.fernet.decrypt(value.encode("ascii")).decode("utf-8") if value else ""
        except InvalidToken:
            raise AppError("Không giải mã được dữ liệu. Khôi phục đúng vault.key đi kèm cơ sở dữ liệu.") from None
