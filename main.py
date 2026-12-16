from pathlib import Path
import argparse
import os
import sys
import json

from PySide6.QtCore import QLockFile, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from autotik.store import Store
from autotik.ui import MainWindow
from autotik.theme import load_fonts
from autotik import __version__


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", help="Thư mục dữ liệu riêng (mặc định thư mục data cạnh app)")
    parser.add_argument("--smoke-test", action="store_true", help="Mở UI ngắn, không gọi GPM/TikTok")
    parser.add_argument("--resume-update")
    parser.add_argument("--update-nonce")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    load_fonts()
    app.setApplicationName("auto_TikTok")
    app.setStyle("Fusion")
    app_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
    root = Path(args.data_dir) if args.data_dir else app_dir / "data"
    root.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(root / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(None, "auto_TikTok", "App đang mở với thư mục dữ liệu này.")
        return 1
    store = Store(root / "auto_tiktok.db")
    window = MainWindow(store)
    window.show()
    if args.resume_update and args.update_nonce:
        import re
        if re.fullmatch(r"[a-f0-9]{32}", args.resume_update) and re.fullmatch(r"[a-f0-9]{32}", args.update_nonce):
            QTimer.singleShot(100, lambda: window.resume_after_update(args.resume_update, args.update_nonce))
    if args.smoke_test:
        def smoke():
            for i in range(window.stack.count()):
                window.navigate(i)
                app.processEvents()
            window.navigate(0)
            result = {"version": __version__, "pages": window.stack.count(),
                      "accounts": window.model.rowCount(), "visible": window.isVisible(), "live_actions": 0}
            (root / "smoke-result.json").write_text(json.dumps(result), encoding="utf-8")
            if sys.stdout:
                print("UI_SMOKE_OK " + json.dumps(result), flush=True)
            window.close()
        QTimer.singleShot(800, smoke)
    code = app.exec()
    store.close()
    lock.unlock()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
