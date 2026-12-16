"""Render all native Qt screens and exercise navigation/settings without live services."""
from pathlib import Path
import json
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from autotik.store import Store
from autotik.models import parse_account
from autotik.ui import MainWindow
from autotik.theme import load_fonts


def main():
    app = QApplication([])
    load_fonts()
    app.setStyle("Fusion")
    output = Path(__file__).resolve().parents[1] / "scratch" / "ui_review"
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as root:
        store = Store(Path(root) / "ui.db")
        store.import_accounts([parse_account(f"demo_{i:02}|demo{i}@example.com|example_password") for i in range(1, 6)])
        for i, account in enumerate(store.accounts(), 1):
            store.update(account["key"], profile_id=f"fixture-{i}", profile_name=f"Profile {i:02}",
                         proxy=f"proxy{i}.example:8080:user:pass|https://rotate.example/{i}",
                         info={"username": f"demo_{i}", "followers": i * 152, "following": 85 + i, "likes": i * 1228},
                         status="Sẵn sàng" if i != 3 else "Chờ profile không trùng proxy")
        window = MainWindow(store)
        window.show()
        app.processEvents()
        captures = []
        for theme in ("dark", "light"):
            window.inputs["theme"][1].setCurrentIndex(window.inputs["theme"][1].findData(theme))
            assert window.save_settings(quiet=True)
            for index in range(window.stack.count()):
                QTest.mouseClick(window.nav[index], Qt.LeftButton)
                app.processEvents()
                assert window.stack.currentIndex() == index
                path = output / f"{theme}_{index}.png"
                assert window.grab().save(str(path))
                captures.append(path.name)
        window.navigate(0)
        window.select_all(True)
        assert len(window.selected()) == 5
        window.select_all(False)
        window.search.setText("demo_03")
        assert window.model.rowCount() == 1
        window.search.clear()
        assert window.model.rowCount() == 5
        window.inputs["threads"][1].setValue(7)
        window.save_settings(quiet=True)
        assert store.settings()["threads"] == 7
        window.resize(1000, 680)
        app.processEvents()
        window.grab().save(str(output / "compact.png"))
        assert window.size().width() <= 1050, f"Window forced too wide: {window.size().width()}"
        window.close()
        store.close()
        report = {"native_qt": True, "themes": 2, "pages": window.stack.count(), "screenshots": captures,
                  "selection": "passed", "search": "passed", "settings_persist": "passed",
                  "web_kit_gates": "not run: native Qt; kit download unavailable"}
        (output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report))


if __name__ == "__main__":
    main()
