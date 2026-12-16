"""Independent updater executable. Uses only the standard library for rollback."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import time
import uuid
import zipfile

MANAGED = {"auto_TikTok.exe", "auto_TikTok_updater.exe", "_internal", "README.md", "VERIFICATION.md", "release.json"}


def long_path(path):
    value = str(Path(path).absolute())
    if os.name != "nt" or value.startswith("\\\\?\\"):
        return Path(value)
    return Path("\\\\?\\UNC\\" + value[2:] if value.startswith("\\\\") else "\\\\?\\" + value)


def under(path, root):
    path, root = Path(path).resolve(), Path(root).resolve()
    if path == root or root not in path.parents:
        raise ValueError("Path escapes its intended directory")
    return path


def remove_owned(path, root):
    path = long_path(under(path, root))
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value), encoding="utf-8")
    temporary.replace(path)


def wait_parent(pid, seconds=600):
    if not pid:
        return
    if os.name != "nt":
        raise RuntimeError("Windows updater required")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, int(pid))
    if not handle:
        if ctypes.get_last_error() == 87:  # process already exited
            return
        raise RuntimeError("Cannot verify old process termination")
    try:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if kernel.WaitForSingleObject(handle, 500) == 0:
                return
        raise RuntimeError("Old application did not exit")
    finally:
        kernel.CloseHandle(handle)


def extract_package(archive, staging):
    staging = Path(staging)
    names, total, seen = set(), 0, set()
    with zipfile.ZipFile(archive) as package:
        if len(package.infolist()) > 25000:
            raise ValueError("Too many package entries")
        for info in package.infolist():
            raw = info.filename
            parts = PurePosixPath(raw).parts
            if (not parts or parts[0] != "auto_TikTok" or "\\" in raw or ":" in raw
                    or any(p in ("..", ".") or p.endswith((".", " ")) for p in parts)
                    or any(re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", p) for p in parts)
                    or stat.S_ISLNK(info.external_attr >> 16)):
                raise ValueError("Unsafe package path")
            if len(parts) == 1:
                continue
            if parts[1] not in MANAGED:
                raise ValueError("Package contains unmanaged files (data is protected)")
            relative = Path(*parts[1:])
            identity = str(relative).casefold()
            if identity in seen:
                raise ValueError("Duplicate package path")
            seen.add(identity)
            names.add(parts[1])
            total += info.file_size
            if total > 1600 * 1024 * 1024:
                raise ValueError("Package is too large")
            target = long_path(under(staging / relative, staging))
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with package.open(info) as source, target.open("wb") as destination:
                    shutil.copyfileobj(source, destination)
    if not {"auto_TikTok.exe", "auto_TikTok_updater.exe", "_internal"}.issubset(names):
        raise ValueError("Package lacks required executables/runtime")
    return names


def start_app(plan):
    executable = Path(plan["app_dir"]) / "auto_TikTok.exe"
    # Reject obvious non-executables before Windows can open an error dialog.
    with executable.open("rb") as handle:
        if handle.read(2) != b"MZ":
            raise ValueError("Release executable is not a Windows PE file")
    args = [str(executable), "--data-dir", plan["data_dir"],
            "--resume-update", plan["update_id"], "--update-nonce", plan["nonce"]]
    environment = os.environ.copy()
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    for key in list(environment):
        if key.startswith("_PYI_") or key in ("PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
            environment.pop(key, None)
    if os.name == "nt":
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    return subprocess.Popen(args, cwd=plan["app_dir"], env=environment)


def await_health(plan, version, process, seconds=40):
    receipt = Path(plan["data_dir"]) / "updates" / plan["update_id"] / "ready.json"
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            result = json.loads(receipt.read_text(encoding="utf-8"))
            if result.get("nonce") == plan["nonce"] and result.get("version") == version:
                return True
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    return False


def install(plan, launch=start_app, health=await_health, wait=wait_parent):
    app_dir, data_dir, archive = Path(plan["app_dir"]).resolve(), Path(plan["data_dir"]).resolve(), Path(plan["archive"]).resolve()
    if not (app_dir / "auto_TikTok.exe").is_file() or not re.fullmatch(r"[a-f0-9]{32}", plan["update_id"]):
        raise ValueError("Invalid update destination or identifier")
    if any(data_dir == app_dir / name or app_dir / name in data_dir.parents for name in MANAGED):
        raise ValueError("Data directory overlaps application binaries")
    if hashlib.sha256(archive.read_bytes()).hexdigest() != plan["sha256"]:
        raise ValueError("Package SHA-256 mismatch")
    suffix = uuid.uuid4().hex
    staging, backup = app_dir / (".update-stage-" + suffix), app_dir / (".update-backup-" + suffix)
    staging.mkdir()
    try:
        names = extract_package(archive, staging)
    except Exception:
        remove_owned(staging, app_dir)
        raise
    wait(plan["pid"])
    backup.mkdir()
    state_dir = data_dir / "updates" / plan["update_id"]
    state_dir.mkdir(parents=True, exist_ok=True)
    moved, installed, process = [], [], None
    try:
        for name in sorted(names):
            old = under(app_dir / name, app_dir)
            if old.exists():
                old.replace(backup / name)
                moved.append(name)
            (staging / name).replace(old)
            installed.append(name)
        (state_dir / "ready.json").unlink(missing_ok=True)
        process = launch(plan)
        if not health(plan, plan["version"], process):
            raise RuntimeError("New application failed startup health check")
        write_json(state_dir / "status.json", {"state": "installed", "version": plan["version"]})
        remove_owned(staging, app_dir)
        # Never roll back after allowing the application to resume side effects.
        for previous in app_dir.glob(".update-backup-*"):
            if previous != backup and re.fullmatch(r"\.update-backup-[a-f0-9]{32}", previous.name):
                try:
                    remove_owned(previous, app_dir)
                except OSError:
                    pass
        write_json(state_dir / "committed.json", {"nonce": plan["nonce"], "version": plan["version"], "rollback": False})
        return "installed"
    except Exception:
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait(timeout=15)
        for name in reversed(installed):
            remove_owned(app_dir / name, app_dir)
        for name in reversed(moved):
            (backup / name).replace(app_dir / name)
        (state_dir / "ready.json").unlink(missing_ok=True)
        old = launch(plan)
        if health(plan, plan["old_version"], old):
            write_json(state_dir / "committed.json", {"nonce": plan["nonce"], "version": plan["old_version"], "rollback": True})
        write_json(state_dir / "status.json", {"state": "rolled_back", "version": plan["old_version"]})
        remove_owned(staging, app_dir)
        return "rolled_back"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", required=True)
    args = parser.parse_args()
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    try:
        install(plan)
    except Exception as exc:
        # No credentials or response bodies in updater status.
        write_json(Path(plan["data_dir"]) / "updates" / plan["update_id"] / "status.json",
                   {"state": "failed", "error": type(exc).__name__})
        try:
            wait_parent(plan["pid"], seconds=30)
            previous = start_app(plan)
            if await_health(plan, plan["old_version"], previous):
                write_json(Path(plan["data_dir"]) / "updates" / plan["update_id"] / "committed.json",
                           {"nonce": plan["nonce"], "version": plan["old_version"], "rollback": True})
        except Exception:
            pass
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
