"""Open the packaged UI in a private scratch workspace; no live services."""
from pathlib import Path
import json
import os
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
executable = root / "dist" / "auto_TikTok" / "auto_TikTok.exe"
data = root / "scratch" / "exe_smoke"
data.mkdir(parents=True, exist_ok=True)
receipt = data / "smoke-result.json"
receipt.unlink(missing_ok=True)
environment = os.environ.copy()
environment["QT_QPA_PLATFORM"] = "offscreen"
process = subprocess.run([str(executable), "--smoke-test", "--data-dir", str(data)],
                         env=environment, timeout=30, capture_output=True,
                         creationflags=subprocess.CREATE_NO_WINDOW)
assert process.returncode == 0, f"EXE exited with code {process.returncode}"
result = json.loads(receipt.read_text(encoding="utf-8"))
assert result["pages"] == 6 and result["visible"] and result["live_actions"] == 0
print("EXE_SMOKE_OK " + json.dumps(result))
