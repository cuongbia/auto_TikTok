"""Semantic tokens shared by every Qt surface (UX/UI Agent Skills doctrine)."""
TOKENS = {
    "dark": {"background": "#0e1218", "surface": "#161c26", "raised": "#1f2733", "text": "#eef2f7",
             "muted": "#93a1b5", "border": "#2a3445", "primary": "#6ee7d2", "on_primary": "#0b2620",
             "danger": "#f87171", "on_danger": "#3b0d0d", "selected": "#1d3a44", "focus": "#92cffb",
             "ok": "#4ade80", "warn": "#fbbf24", "info": "#7cc4fb", "header": "#121821", "row_line": "#202a38"},
    "light": {"background": "#f3f5f8", "surface": "#ffffff", "raised": "#e8eef4", "text": "#162033",
              "muted": "#4e5d72", "border": "#c3ccd8", "primary": "#086b5c", "on_primary": "#ffffff",
              "danger": "#a82025", "on_danger": "#ffffff", "selected": "#d3e9ee", "focus": "#1751a4",
              "ok": "#0f7a3a", "warn": "#8a5a00", "info": "#1751a4", "header": "#eef2f6", "row_line": "#e2e8ef"},
}
SPACE = {"xs": 4, "sm": 8, "md": 12, "lg": 20, "xl": 28}


def load_fonts():
    # Offscreen/managed Windows can have an empty Qt font database even when fonts are installed.
    from pathlib import Path
    import os
    from PySide6.QtGui import QFontDatabase
    directory = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in ("segoeui.ttf", "segoeuib.ttf", "segoeuisl.ttf"):
        path = directory / name
        if path.is_file():
            QFontDatabase.addApplicationFont(str(path))


def stylesheet(mode):
    t = TOKENS[mode]
    return f"""
    QWidget {{ background: {t['background']}; color: {t['text']}; font-family: 'Segoe UI'; font-size: 13px; }}
    QMainWindow, QDialog {{ background: {t['background']}; }}
    QLabel[role='title'] {{ font-size: 26px; font-weight: 700; }}
    QLabel[role='subtitle'] {{ color: {t['muted']}; }}
    QLabel[role='brand'] {{ font-size: 16px; font-weight: 700; padding: 0; }}
    QLabel[role='logo'] {{ background: {t['primary']}; color: {t['on_primary']}; border-radius: 10px;
                           font-size: 16px; font-weight: 700; }}
    QLabel[role='stat-title'] {{ color: {t['muted']}; background: transparent; }}
    QLabel[role='stat-value'] {{ font-size: 28px; font-weight: 700; background: transparent; }}
    QLabel[role='stat-hint'] {{ color: {t['muted']}; font-size: 12px; background: transparent; }}
    QLabel[role='section'] {{ font-size: 14px; font-weight: 700; background: transparent; }}
    QLabel[tone='ok'] {{ color: {t['ok']}; }}
    QLabel[tone='info'] {{ color: {t['info']}; }}
    QLabel[tone='bad'] {{ color: {t['danger']}; }}
    QLabel[tone='warn'] {{ color: {t['warn']}; }}
    QLabel, QCheckBox {{ background: transparent; }}
    QFrame[role='sidebar'] {{ background: {t['surface']}; border-right: 1px solid {t['border']}; }}
    QFrame[role='side-status'] {{ background: {t['background']}; border: 1px solid {t['border']}; border-radius: 10px; }}
    QFrame[role='panel'], QGroupBox {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 12px; }}
    QFrame[role='card'] {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 12px; }}
    QFrame[role='actionbar'] {{ background: {t['raised']}; border: 1px solid {t['border']}; border-radius: 12px; }}
    QGroupBox {{ margin-top: 15px; padding: 20px 14px 14px; font-weight: 600; }}
    QGroupBox::title {{ subcontrol-origin: margin; left: 14px; padding: 0 6px; color: {t['primary']}; }}
    QPushButton {{ background: {t['raised']}; border: 1px solid {t['border']}; border-radius: 8px;
                   padding: 7px 14px; min-height: 22px; font-weight: 600; }}
    QPushButton:hover {{ border-color: {t['focus']}; }}
    QPushButton:focus, QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {{ border: 2px solid {t['focus']}; }}
    QPushButton:pressed {{ background: {t['selected']}; }}
    QPushButton:disabled {{ color: {t['muted']}; background: {t['surface']}; border-style: dashed; }}
    QPushButton[role='primary'] {{ background: {t['primary']}; color: {t['on_primary']}; border-color: {t['primary']}; }}
    QPushButton[role='danger'] {{ background: transparent; color: {t['danger']}; border-color: {t['danger']}; }}
    QPushButton[role='danger']:hover {{ background: {t['danger']}; color: {t['on_danger']}; }}
    QPushButton[role='danger']:disabled, QPushButton[role='primary']:disabled {{ background: {t['surface']}; color: {t['muted']}; border-color: {t['border']}; }}
    QPushButton[role='nav'] {{ text-align: left; padding: 10px 14px; border: 0; border-radius: 8px;
                               color: {t['muted']}; background: {t['surface']}; }}
    QPushButton[role='nav']:hover {{ color: {t['text']}; }}
    QPushButton[role='nav']:checked {{ background: {t['selected']}; color: {t['text']}; border-left: 3px solid {t['primary']}; }}
    QPushButton[role='chip'] {{ border-radius: 14px; padding: 4px 14px; min-height: 18px; color: {t['muted']};
                                background: {t['background']}; font-size: 12px; }}
    QPushButton[role='chip']:checked {{ background: {t['selected']}; color: {t['text']}; border-color: {t['primary']}; }}
    QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {{ background: {t['background']}; border: 1px solid {t['border']};
          border-radius: 8px; padding: 7px 10px; min-height: 20px; selection-background-color: {t['selected']}; }}
    QSpinBox {{ max-width: 100px; }}
    QSlider::groove:horizontal {{ height: 6px; background: {t['raised']}; border-radius: 3px; }}
    QSlider::sub-page:horizontal {{ background: {t['primary']}; border-radius: 3px; }}
    QSlider::handle:horizontal {{ width: 8px; height: 8px; margin: -6px 0; border-radius: 7px;
                                  background: {t['text']}; border: 3px solid {t['primary']}; }}
    QComboBox::drop-down {{ width: 26px; border: 0; }}
    QComboBox QAbstractItemView {{ background: {t['surface']}; selection-background-color: {t['selected']}; }}
    QCheckBox {{ spacing: 8px; padding: 4px; }}
    QCheckBox::indicator {{ width: 18px; height: 18px; }}
    QTableView {{ background: {t['surface']}; alternate-background-color: {t['surface']};
          gridline-color: {t['row_line']}; border: 1px solid {t['border']}; border-radius: 12px;
          selection-background-color: {t['selected']}; selection-color: {t['text']}; }}
    QTableView::item {{ padding: 0 6px; border: 0; }}
    QHeaderView::section {{ background: {t['header']}; color: {t['muted']}; padding: 10px 8px;
          border: 0; border-bottom: 1px solid {t['border']}; font-weight: 600; font-size: 11px; }}
    QTableCornerButton::section {{ background: {t['header']}; border: 0; }}
    QListWidget {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 10px; }}
    QToolTip {{ background: {t['raised']}; color: {t['text']}; border: 1px solid {t['border']}; padding: 6px; }}
    QScrollArea {{ border: 0; }}
    QStatusBar {{ background: {t['surface']}; color: {t['muted']}; border-top: 1px solid {t['border']}; }}
    """
