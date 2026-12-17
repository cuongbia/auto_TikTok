"""Local GPM v3 and Global v1 adapters, based on the existing app's contracts."""
from pathlib import Path
import os
import subprocess
import time
import random
import socket
from urllib.parse import quote, urlsplit

import requests

from .models import AppError, parse_proxy
from .cores import running_roots
from .window import Placement, placement
from .processes import capture_process, process_state


class GPMError(AppError):
    """A rejected/uncertain API operation; never exposes request credentials."""
    def __init__(self, message, kind="uncertain", core_version=""):
        super().__init__(message)
        self.kind, self.core_version = kind, core_version


class GPM:
    def __init__(self, settings, session=None):
        self.settings = settings
        self.url = settings["gpm_url"].rstrip("/")
        parsed = urlsplit(self.url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username:
            raise AppError("Địa chỉ Local API GPM không hợp lệ.")
        self.mode = settings.get("gpm_mode", "auto")
        self.processes = {}
        self.http = session or requests.Session()
        self.http.trust_env = False

    def _call(self, method, path, params=None, payload=None, timeout=25, mode=None):
        mode = mode or self.detect()
        version = "v1" if mode == "global" else "v3"
        try:
            response = self.http.request(method, self.url + "/api/" + version + "/" + path,
                                         params=params, json=payload, timeout=(5, timeout), allow_redirects=False)
            data = response.json()
        except (requests.RequestException, ValueError):
            raise GPMError("GPM mất kết nối hoặc trả dữ liệu không hợp lệ. Kiểm tra GPM trước khi thử lại.") from None
        if response.status_code != 200 or not isinstance(data, dict) or data.get("success") is not True:
            detail = ""
            if isinstance(data, dict) and "object reference not set" in str(data.get("message", "")).lower():
                detail = " GPM báo lỗi nội bộ: Object reference not set to an instance of an object."
            raise GPMError(f"GPM từ chối {path.split('/')[0]}/{path.split('/')[1] if '/' in path else ''} (HTTP {response.status_code}, success=false)." + detail + " Kiểm tra đúng phiên GPM/Local API; không tự gửi lại thao tác tạo.", kind="rejected" if isinstance(data, dict) and data.get("success") is False else "uncertain")
        return data

    def check_target(self):
        """Do not mutate an ambiguous local server from a different installation."""
        if urlsplit(self.url).hostname not in ("127.0.0.1", "localhost", "::1") or not self.settings.get("gpm_path"):
            return
        mode = self.detect()
        configured = Path(self.settings["gpm_path"])
        if configured.is_file():
            configured = configured.parent
        port = urlsplit(self.url).port or (443 if self.url.startswith("https:") else 80)
        candidates = []
        for root in running_roots(mode == "global"):
            port_file = root / "api_port.dat"
            try:
                active_port = int(port_file.read_text().strip()) if port_file.is_file() else None
            except (OSError, ValueError):
                active_port = None
            if active_port is None or active_port == port:
                candidates.append(root)
        if len(candidates) > 1 or (len(candidates) == 1 and candidates[0].resolve() != configured.resolve()):
            raise AppError("Có nhiều phiên GPM hoặc phiên đang chạy khác đường dẫn đã chọn. Đóng phiên GPM không sử dụng và kiểm tra lại Local API trước khi tạo/mở/xóa profile.")

    def detect(self):
        if self.mode in ("legacy", "global"):
            return self.mode
        for mode in ("legacy", "global"):
            try:
                response = self._call("GET", "groups", mode=mode, timeout=3)
                data = response.get("data")
                if ((mode == "legacy" and isinstance(data, list)) or
                    (mode == "global" and isinstance(data, dict) and isinstance(data.get("data"), list))):
                    self.mode = mode
                    return mode
            except AppError:
                pass
        raise AppError("Không nhận diện được GPM. Kiểm tra Local API, đường dẫn và cổng (19995 hoặc 9495).")

    def ready(self):
        try:
            mode = self.detect()
            self._call("GET", "groups", mode=mode, timeout=3)
        except AppError:
            location = self.settings.get("gpm_path", "")
            if location:
                configured = Path(location)
                if configured.suffix.lower() == ".exe":
                    configured = configured.parent
                global_mode = self.mode == "global" or "global" in Path(location).name.lower()
                if any(root.resolve() == configured.resolve() for root in running_roots(global_mode)):
                    raise AppError("GPM đang chạy nhưng Local API chưa trả lời. Kiểm tra cổng API hoặc khởi động lại GPM; app không mở thêm phiên GPM thứ hai.") from None
            self.launch()
        else:
            self.check_target()
            return mode
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            try:
                mode = self.detect()
                self._call("GET", "groups", mode=mode, timeout=3)
            except AppError:
                time.sleep(1)
            else:
                self.check_target()
                return mode
        raise AppError("Đã mở GPM nhưng Local API chưa sẵn sàng. Kiểm tra đăng nhập GPM và cổng API.")

    def launch(self):
        path = Path(self.settings.get("gpm_path", ""))
        names = {"gpmlogin.exe", "gpmloginglobal.exe", "gpm-login.exe", "gpm login.exe"}
        if path.is_dir():
            candidates = [f for f in path.glob("*.exe") if f.name.lower() in names]
            path = candidates[0] if candidates else path
        if not path.is_file() or path.name.lower() not in names:
            raise AppError("Chọn file GPMLogin.exe/GPMLoginGlobal.exe trong Cài đặt.")
        # A PyInstaller process must not lend its Qt/Python DLL search directory to GPM.
        env = os.environ.copy()
        for key in list(env):
            if key.startswith(("_PYI_", "PYINSTALLER_")) or key in {
                "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "PYTHONHOME", "PYTHONPATH"}:
                env.pop(key, None)
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
        if kernel:
            import ctypes.wintypes as wt
            kernel.GetDllDirectoryW.argtypes = [wt.DWORD, wt.LPWSTR]
            kernel.GetDllDirectoryW.restype = wt.DWORD
            kernel.SetDllDirectoryW.argtypes = [wt.LPCWSTR]
            kernel.SetDllDirectoryW.restype = wt.BOOL
            buffer = ctypes.create_unicode_buffer(32768)
            kernel.GetDllDirectoryW(len(buffer), buffer)
            original = buffer.value
            kernel.SetDllDirectoryW(None)
        try:
            subprocess.Popen([str(path.resolve())], cwd=str(path.parent.resolve()), env=env,
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        finally:
            if kernel:
                kernel.SetDllDirectoryW(original or None)

    def profiles(self):
        mode = self.detect()
        results, seen = [], set()
        for page in range(1, 10001):
            result = self._call("GET", "profiles", params={"page": page, "per_page": 100, "sort": 0})
            data = result.get("data")
            if mode == "global":
                if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                    raise AppError("GPM Global trả danh sách profile không hợp lệ.")
                items, last = data["data"], int(data.get("last_page", 1))
            else:
                if not isinstance(data, list):
                    raise AppError("GPM trả danh sách profile không hợp lệ.")
                items = data
                pagination = result.get("pagination") or {}
                last = pagination.get("total_page") or pagination.get("last_page")
            for item in items:
                if not item.get("id") or str(item["id"]) in seen:
                    raise AppError("GPM trả profile trùng trang hoặc thiếu ID.")
                seen.add(str(item["id"]))
                results.append(dict(item, id=str(item["id"])))
            if not items or (last and page >= int(last)) or (not last and len(items) < 100):
                return results
        raise AppError("Danh sách GPM vượt giới hạn phân trang.")

    @staticmethod
    def _id(profile):
        return quote(str(profile), safe="")

    def start(self, profile, slot=0):
        self.check_target()
        mode = self.detect()
        tile = slot if isinstance(slot, Placement) else placement(slot, slot + 1)
        bounds = tile.bounds
        position = f"{bounds['left']},{bounds['top']}"
        size = f"{bounds['width']},{bounds['height']}"
        if mode == "global":
            params = {"window_pos": position, "window_size": size,
                      "window_scale": tile.scale, "remote_debugging_port": 0,
                      "addition_args": f"--force-device-scale-factor={tile.scale}"}
        else:
            params = {"win_pos": position, "win_size": size, "win_scale": tile.scale}
        data = self._call("GET", "profiles/start/" + self._id(profile), params=params, timeout=90).get("data") or {}
        if urlsplit(self.url).hostname in ("localhost", "127.0.0.1", "::1"):
            pid = data.get("process_id") or (data.get("addition_info") or {}).get("process_id")
            self.processes[str(profile)] = capture_process(pid)
        address = data.get("remote_debugging_address")
        if not address and mode == "global":
            try:
                port = int(data["remote_debugging_port"])
                if not 0 < port < 65536:
                    raise ValueError()
            except (KeyError, ValueError, TypeError):
                raise AppError("GPM không trả cổng CDP hợp lệ; profile có thể đã mở, cần kiểm tra.") from None
            host = urlsplit(self.url).hostname
            address = f"{'[' + host + ']' if ':' in host else host}:{port}"
        if not address:
            raise AppError("GPM chưa trả địa chỉ CDP; profile có thể đã mở, cần kiểm tra.")
        return address if address.startswith(("http://", "https://")) else "http://" + address

    def close(self, profile, cdp=None, process=None):
        process = process or self.processes.get(str(profile))
        if (cdp or process) and self.cdp_state(cdp, process) == "closed":
            return
        self.check_target()
        action = "stop" if self.detect() == "global" else "close"
        try:
            self._call("GET", f"profiles/{action}/" + self._id(profile))
        except GPMError:
            if (cdp or process) and self.cdp_state(cdp, process) == "closed":
                return
            raise
        if cdp or process:
            # GPM can acknowledge a stop before Chrome has actually exited.
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                state = self.cdp_state(cdp, process)
                if state == "closed":
                    return
                if state == "unknown":
                    raise AppError("Không xác nhận được trình duyệt đã đóng. Khóa proxy tiếp tục được giữ.") from None
                time.sleep(0.3)
            raise AppError("Trình duyệt chưa đóng sau lệnh GPM. Khóa proxy tiếp tục được giữ.")

    def update(self, profile, name=None, proxy=None):
        self.check_target()
        payload = {}
        if name is not None:
            if not name.strip():
                raise AppError("Tên profile không được trống.")
            payload["name"] = name.strip()
            if self.detect() == "legacy":
                payload["profile_name"] = name.strip()
        if proxy is not None:
            payload["raw_proxy"] = parse_proxy(proxy, allow_empty=True).raw
        self._call("POST", "profiles/update/" + self._id(profile), payload=payload)

    def verify_proxy(self, profile, proxy):
        desired = parse_proxy(proxy, allow_empty=True).raw
        item = self._call("GET", "profiles/" + self._id(profile)).get("data")
        if not isinstance(item, dict) or "raw_proxy" not in item:
            # Older installations may not implement the detail endpoint: never pretend verified.
            raise AppError("GPM chưa cung cấp raw_proxy để xác nhận. Kiểm tra API của phiên bản GPM này.")
        actual = str(item["raw_proxy"] or "")
        for scheme in ("http://", "https://"):
            if actual.lower().startswith(scheme):
                actual = actual[len(scheme):]
        if parse_proxy(actual, allow_empty=True).raw != desired:
            raise AppError("Proxy GPM không khớp app. Gán lại proxy trước khi chạy.")

    def profile(self, profile_id):
        data = self._call("GET", "profiles/" + self._id(profile_id)).get("data")
        return data if isinstance(data, dict) else {}

    def available_cores(self):
        from .cores import api_versions
        return api_versions(self.settings, self.detect())

    def select_core(self):
        versions = self.available_cores()
        if not versions:
            raise AppError("Chưa có Chrome core đã cài tương thích Local API GPM đang chạy.")
        return random.choice(versions)

    def create(self, name, proxy="", note="", core_version=None):
        self.check_target()
        if not name.strip():
            raise AppError("Tên profile không được trống.")
        versions = self.available_cores()
        if not versions:
            raise AppError("Chưa đọc được Chrome core đã cài. Chọn đúng đường dẫn GPM và tải ít nhất một Chrome core trong GPM.")
        if core_version is not None and core_version not in versions:
            raise AppError("Chrome core đã chọn không còn tương thích Local API. Kiểm tra GPM trước khi tạo.")
        version = core_version if core_version is not None else random.choice(versions)
        raw = parse_proxy(proxy, allow_empty=True).raw
        if self.detect() == "global":
            payload = dict(name=name, raw_proxy=raw, browser_type=1, browser_version=version,
                           os_type=1, webrtc_mode=1 if raw else 4, canvas_mode=1,
                           client_rect_mode=1, webgl_image_mode=1, webgl_metadata_mode=1,
                           audio_mode=1, font_mode=1, timezone_base_on_ip=True, is_language_base_on_ip=True)
        else:
            payload = dict(profile_name=name, group_name="All", raw_proxy=raw,
                           browser_core="chromium", browser_name="Chrome", browser_version=version,
                           is_random_browser_version=False, os="Windows 11", webrtc_mode=2 if raw else 1,
                           is_masked_font=True, is_noise_canvas=True, is_noise_webgl=True,
                           is_noise_client_rect=True, is_noise_audio_context=True,
                           is_random_screen=True, is_masked_webgl_data=True, is_masked_media_device=True)
        if note:
            payload["note"] = note
        try:
            data = self._call("POST", "profiles/create", payload=payload).get("data")
        except GPMError as exc:
            raise GPMError(str(exc) + " Chrome core: " + version + ".", exc.kind, version) from None
        if isinstance(data, str) and data:
            data = {"id": data, "name": name}
        if isinstance(data, dict) and not data.get("id") and data.get("created_id"):
            data = dict(data, id=data["created_id"])
        if not isinstance(data, dict) or not data.get("id"):
            raise AppError("GPM chưa xác nhận ID mới. Kiểm tra danh sách trước khi tạo lại.")
        return dict(data, id=str(data["id"]))

    def delete(self, profile):
        self.check_target()
        try:
            self._call("GET", "profiles/delete/" + self._id(profile),
                       params={"mode": "hard" if self.detect() == "global" else 2})
        except GPMError:
            # Read back instead of replaying an ambiguous destructive request.
            if any(str(p["id"]) == str(profile) for p in self.profiles()):
                raise

    def cdp_state(self, cdp, process=None):
        state = process_state(process)
        if state in ("open", "closed"):
            return state
        if not cdp:
            return "unknown"
        try:
            response = self.http.get(cdp.rstrip("/") + "/json/version", timeout=(0.8, 1.2), allow_redirects=False)
            data = response.json()
            return "open" if response.status_code == 200 and isinstance(data, dict) and data.get("webSocketDebuggerUrl") else "unknown"
        except requests.ConnectionError as exc:
            # Refused TCP connections prove closure; DNS errors/timeouts do not.
            chain, seen = [exc], set()
            while chain:
                item = chain.pop()
                if id(item) in seen:
                    continue
                seen.add(id(item))
                if isinstance(item, ConnectionRefusedError) or getattr(item, "winerror", None) == 10061 or getattr(item, "errno", None) in (61, 111, 10061):
                    return "closed"
                if isinstance(item, BaseException):
                    chain.extend(v for v in (item.__cause__, item.__context__, *item.args) if isinstance(v, BaseException))
                    reason = getattr(item, "reason", None)
                    if isinstance(reason, BaseException):
                        chain.append(reason)
            # urllib3 can keep WinError 10061 only in the rendered message.
            # Confirm refusal with TCP rather than parsing localized error text.
            try:
                parsed = urlsplit(cdp)
                if parsed.scheme not in ("http", "https") or not parsed.hostname or not parsed.port:
                    return "unknown"
                with socket.create_connection((parsed.hostname, parsed.port), timeout=1):
                    return "unknown"
            except ConnectionRefusedError:
                return "closed"
            except (OSError, ValueError):
                return "unknown"
        except (requests.RequestException, ValueError):
            return "unknown"
