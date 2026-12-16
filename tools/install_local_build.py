"""Install a development build while retaining portable user data and unknown files."""
from pathlib import Path
import shutil
import sys
import uuid

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from update_helper import MANAGED, under, remove_owned

source = root / "build/release-stage/auto_TikTok"
destination = root / "dist/auto_TikTok"
destination.mkdir(parents=True, exist_ok=True)
shutil.copy2(root / "dist/auto_TikTok_updater.exe", source / "auto_TikTok_updater.exe")
backup = root / "build" / ("previous-build-" + uuid.uuid4().hex)
backup.mkdir()
moved, installed = [], []
try:
    for name in sorted(MANAGED):
        fresh = source / name
        if not fresh.exists():
            continue
        old = under(destination / name, destination)
        if old.exists():
            old.replace(backup / name)
            moved.append(name)
        fresh.replace(old)
        installed.append(name)
except Exception:
    for name in reversed(installed):
        remove_owned(destination / name, destination)
    for name in reversed(moved):
        (backup / name).replace(destination / name)
    raise
print("LOCAL_BUILD_INSTALLED user_data_preserved=True")
