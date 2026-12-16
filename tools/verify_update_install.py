"""Offline EXE installer integration: real replacement, restart, resume and rollback.

Uses a disposable copy of the EXE distribution and a run with zero jobs.
Never opens GPM, reads a real account, or calls a proxy/OTP API.
"""
from pathlib import Path
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
import zipfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from autotik.store import Store
from autotik.models import DEFAULT_SETTINGS
from autotik import __version__


def stop_fixture(app, data):
    lock = data / "app.lock"
    if not lock.exists():
        return
    pid = int(lock.read_text(encoding="utf-8").splitlines()[0])
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000 | 0x1000 | 0x0001, False, pid)
    if not handle:
        return
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = ctypes.c_ulong(len(buffer))
        assert kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        assert Path(buffer.value).resolve() == (app / "auto_TikTok.exe").resolve(), "Refusing to stop a non-fixture process"
        kernel.TerminateProcess(handle, 0)
        assert kernel.WaitForSingleObject(handle, 10000) == 0
    finally:
        kernel.CloseHandle(handle)


def scenario(fail_start=False):
    workspace = root / "scratch" / ("update_integration_" + uuid.uuid4().hex)
    app = workspace / "application"
    shutil.copytree(root / "dist" / "auto_TikTok", app, ignore=shutil.ignore_patterns("data", ".update-*"))
    data = app / "data"
    store = Store(data / "auto_tiktok.db")
    settings = dict(DEFAULT_SETTINGS, auto_check_updates=False, threads=7)
    store.save_settings(settings)
    run_id = store.create_run(settings, "full")
    store.run_state(run_id, "update_ready")
    update_id = store.create_update(__version__, run_id)
    store.close()
    marker = data / "preserve.txt"
    marker.write_text("preserve account data", encoding="utf-8")
    archive = root / f"auto_TikTok-{__version__}-windows.zip"
    if fail_start:
        bad = workspace / "bad-start.zip"
        with zipfile.ZipFile(archive) as source, zipfile.ZipFile(bad, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as target:
            for info in source.infolist():
                target.writestr(info.filename, b"invalid PE executable" if info.filename == "auto_TikTok/auto_TikTok.exe" else source.read(info))
        archive = bad
    plan = dict(app_dir=str(app), data_dir=str(data), archive=str(archive),
                sha256=hashlib.sha256(archive.read_bytes()).hexdigest(), version=__version__, old_version=__version__,
                update_id=update_id, nonce=uuid.uuid4().hex, pid=0)
    plan_path = workspace / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYINSTALLER_RESET_ENVIRONMENT="1")
    try:
        result = subprocess.run([str(root / "dist" / "auto_TikTok_updater.exe"), "--plan", str(plan_path)],
                                env=env, timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
        assert result.returncode == 0, "Updater failed"
        status = json.loads((data / "updates" / update_id / "status.json").read_text())
        assert status["state"] == ("rolled_back" if fail_start else "installed"), status
        assert marker.read_text(encoding="utf-8") == "preserve account data"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            store = Store(data / "auto_tiktok.db")
            resumed = store.update_request(update_id)["state"] == "resumed"
            saved_threads = store.settings()["threads"]
            store.close()
            if resumed:
                break
            time.sleep(0.2)
        assert resumed, "App did not consume resume request after installer commit"
        assert saved_threads == 7
        return {"scenario": "rollback" if fail_start else "install", "state": status["state"], "resume": resumed,
                "preserved_data": True, "live_actions": 0}
    finally:
        stop_fixture(app, data)


results = [scenario(), scenario(True)]
(root / "scratch" / "update-integration-result.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
print(json.dumps(results))
