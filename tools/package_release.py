"""Build a data-free release ZIP and GitHub-compatible SHA256SUMS."""
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from autotik import __version__

tag = os.environ.get("GITHUB_REF_NAME", "v" + __version__)
if os.environ.get("GITHUB_REF_TYPE") == "tag" and tag != "v" + __version__:
    raise SystemExit("Release tag must match autotik.__version__")
directory = root / "dist" / "auto_TikTok"
for filename in ("auto_TikTok.exe", "auto_TikTok_updater.exe"):
    if not (directory / filename).is_file():
        raise SystemExit("Missing release executable: " + filename)
for name in ("README.md", "VERIFICATION.md"):
    source = root / name if name == "README.md" else root / "docs" / name
    if source.is_file():
        shutil.copy2(source, directory / name)
(directory / "release.json").write_text(json.dumps({"version": __version__, "repository": os.environ.get("GITHUB_REPOSITORY", "")}), encoding="utf-8")
archive = root / f"auto_TikTok-{__version__}-windows.zip"
allowed = {"auto_TikTok.exe", "auto_TikTok_updater.exe", "_internal", "README.md", "VERIFICATION.md", "release.json"}
with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as package:
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if path.is_file() and relative.parts[0] in allowed:
            package.write(path, Path("auto_TikTok") / relative)
checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
(root / "SHA256SUMS").write_text(checksum + "  " + archive.name + "\n", encoding="ascii")
print(json.dumps({"archive": archive.name, "sha256": checksum, "bytes": archive.stat().st_size}))
