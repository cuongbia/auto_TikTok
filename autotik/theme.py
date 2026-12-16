"""Semantic tokens shared by every Qt surface (UX/UI Agent Skills doctrine)."""
TOKENS = {
    "dark": {"background": "#11151c", "surface": "#1a202b", "raised": "#252e3b", "text": "#f1f5f9",
             "muted": "#b7c3d4", "border": "#435168", "primary": "#6ee7d2", "on_primary": "#102923",
             "danger": "#fca5a5", "on_danger": "#451516", "selected": "#274655", "focus": "#92cffb"},
    "light": {"background": "#f3f5f8", "surface": "#ffffff", "raised": "#e8eef4", "text": "#162033",
              "muted": "#4e5d72", "border": "#8a98aa", "primary": "#086b5c", "on_primary": "#ffffff",
              "danger": "#a82025", "on_danger": "#ffffff", "selected": "#d3e9ee", "focus": "#1751a4"},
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
    QLabel[role='title'] {{ font-size: 30px; font-weight: 700; }}
    QLabel[role='subtitle'] {{ color: {t['muted']}; }}
    QLabel[role='brand'] {{ font-size: 23px; font-weight: 700; padding: 12px 8px; }}
    QLabel, QCheckBox {{ background: transparent; }}
    QFrame[role='sidebar'] {{ background: {t['surface']}; border-right: 1px solid {t['border']}; }}
    QFrame[role='panel'], QGroupBox {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 8px; }}
    QGroupBox {{ margin-top: 15px; padding: 18px 12px 12px; font-weight: 600; }}
    QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 5px; }}
    QPushButton {{ background: {t['raised']}; border: 1px solid {t['border']}; border-radius: 6px;
                   padding: 7px 12px; min-height: 22px; font-weight: 600; }}
    QPushButton:hover {{ border-color: {t['focus']}; }}
    QPushButton:focus, QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {{ border: 2px solid {t['focus']}; }}
    QPushButton:pressed {{ background: {t['selected']}; }}
    QPushButton:disabled {{ color: {t['muted']}; background: {t['surface']}; border-style: dashed; }}
    QPushButton[role='primary'] {{ background: {t['primary']}; color: {t['on_primary']}; border-color: {t['primary']}; }}
    QPushButton[role='danger'] {{ background: {t['danger']}; color: {t['on_danger']}; border-color: {t['danger']}; }}
    QPushButton[role='danger']:disabled, QPushButton[role='primary']:disabled {{ background: {t['surface']}; color: {t['muted']}; border-color: {t['border']}; }}
    QPushButton[role='nav'] {{ text-align: left; padding: 11px 14px; border: 0; background: {t['surface']}; }}
    QPushButton[role='nav']:checked {{ background: {t['selected']}; }}
    QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {{ background: {t['surface']}; border: 1px solid {t['border']};
          border-radius: 5px; padding: 7px; min-height: 20px; selection-background-color: {t['selected']}; }}
    QComboBox::drop-down {{ width: 26px; border: 0; }}
    QComboBox QAbstractItemView {{ background: {t['surface']}; selection-background-color: {t['selected']}; }}
    QCheckBox {{ spacing: 8px; padding: 4px; }}
    QCheckBox::indicator {{ width: 18px; height: 18px; }}
    QTableView {{ background: {t['surface']}; alternate-background-color: {t['background']};
          gridline-color: {t['border']}; border: 1px solid {t['border']}; border-radius: 6px;
          selection-background-color: {t['selected']}; selection-color: {t['text']}; }}
    QHeaderView::section {{ background: {t['raised']}; color: {t['muted']}; padding: 9px 8px;
          border: 0; border-bottom: 1px solid {t['border']}; font-weight: 600; }}
    QTableCornerButton::section {{ background: {t['raised']}; }}
    QToolTip {{ background: {t['raised']}; color: {t['text']}; border: 1px solid {t['border']}; padding: 6px; }}
    QScrollArea {{ border: 0; }}
    QStatusBar {{ background: {t['surface']}; color: {t['muted']}; }}
    """
