from pathlib import Path
from collections import Counter
import csv
import json
import re
import threading
import sys
import tempfile
import uuid
import time

from PySide6.QtCore import (Qt, Signal, QObject, QRunnable, QThreadPool, QAbstractTableModel,
                            QModelIndex, QSize, QTimer, QUrl, QEvent, QItemSelectionModel)
from PySide6.QtGui import QPixmap, QIcon, QPalette, QColor
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QFrame, QHBoxLayout, QVBoxLayout,
    QFormLayout, QLabel, QPushButton, QStackedWidget, QTableView, QAbstractItemView, QHeaderView,
    QLineEdit, QPlainTextEdit, QSpinBox, QComboBox, QCheckBox, QFileDialog, QMessageBox, QDialog,
    QDialogButtonBox, QGroupBox, QScrollArea, QInputDialog, QSplitter, QMenu, QStyledItemDelegate,
    QStyleOptionButton, QStyle, QSlider, QTableWidget, QTableWidgetItem, QListWidget, QListWidgetItem)
from concurrent.futures import ThreadPoolExecutor

from .engine import Engine, resources_for
from .gpm import GPM
from .models import AppError, parse_account, parse_proxy
from .theme import stylesheet, SPACE, TOKENS
from . import __version__
from .updater import GitHubUpdates, repository, prepare_installer, launch_installer
from .profiles import Profiles
from .window import WindowLayout, placement
from PySide6.QtGui import QPainter, QPen, QBrush, QFont
from PySide6.QtCore import QRectF


class LoadingSpinner(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(22, 22)
        self.angle = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.advance)

    def advance(self):
        self.angle = (self.angle + 30) % 360
        self.update()

    def showEvent(self, event):
        self.timer.start(80)
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(self.palette().color(QPalette.Highlight), 3))
        painter.drawArc(self.rect().adjusted(3, 3, -3, -3), -self.angle * 16, 260 * 16)

WORKFLOWS = {"full": "Toàn bộ quy trình", "interact": "Xem và tương tác", "upload": "Đăng bài",
             "upload_photo": "Đăng ảnh", "deep_nurture": "Nuôi nick chuyên sâu"}


class ProfileButtonDelegate(QStyledItemDelegate):
    def __init__(self, window):
        super().__init__(window.table)
        self.window = window

    def paint(self, painter, option, index):
        button_option = QStyleOptionButton()
        button_option.rect = option.rect.adjusted(5, 5, -5, -5)
        button_option.text = str(index.data() or "Mở")
        button_option.state = QStyle.State_Enabled if button_option.text in ("Mở", "Đóng") else QStyle.State_None
        QApplication.style().drawControl(QStyle.CE_PushButton, button_option, painter)

    def editorEvent(self, event, model, option, index):
        activated = (event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton
                     and option.rect.contains(event.position().toPoint())) or (
                     event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Space, Qt.Key_Return))
        if activated and index.data() in ("Mở", "Đóng"):
            self.window.toggle_profile(model.rows[index.row()]["key"])
            return True
        return False


class ToggleSwitch(QCheckBox):
    """Checkbox drawn as a switch; keeps the QCheckBox API (isChecked/setChecked/toggled)."""
    def __init__(self, text=""):
        super().__init__(text)
        self.setCursor(Qt.PointingHandCursor)

    def sizeHint(self):
        base = super().sizeHint()
        return QSize(46 + (base.width() if self.text() else 0), max(26, base.height()))

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        tokens = TOKENS[self.property("theme") or "dark"]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        track = QRectF(2, (self.height() - 20) / 2, 36, 20)
        on = self.isChecked()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(tokens["primary"] if on else tokens["border"]))
        painter.drawRoundedRect(track, 10, 10)
        painter.setBrush(QColor(tokens["on_primary"] if on else tokens["muted"]))
        knob = 14
        x = track.right() - knob - 3 if on else track.left() + 3
        painter.drawEllipse(QRectF(x, track.top() + 3, knob, knob))
        if self.hasFocus():
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(tokens["focus"]), 2))
            painter.drawRoundedRect(track.adjusted(-1, -1, 1, 1), 11, 11)
        if self.text():
            painter.setPen(QColor(tokens["text"]))
            painter.drawText(self.rect().adjusted(46, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, self.text())


class StatusDelegate(QStyledItemDelegate):
    """Draws the status column as a coloured pill."""
    def __init__(self, window):
        super().__init__(window.table)
        self.window = window

    def paint(self, painter, option, index):
        model = self.window.model
        row = model.rows[index.row()]
        tokens = TOKENS[self.window.settings["theme"]]
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, QColor(tokens["selected"]))
        color = QColor(tokens[{"ok": "ok", "info": "info", "warn": "warn", "bad": "danger"}[status_kind(row, model.busy_profiles)]])
        text = str(index.data() or "")
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        metrics = painter.fontMetrics()
        elided = metrics.elidedText(text, Qt.ElideRight, option.rect.width() - 40)
        width = metrics.horizontalAdvance(elided) + 30
        pill = QRectF(option.rect.left() + 6, option.rect.center().y() - 11, width, 22)
        fill = QColor(color)
        fill.setAlpha(38)
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(pill, 11, 11)
        painter.setBrush(color)
        painter.drawEllipse(QRectF(pill.left() + 9, pill.center().y() - 3, 6, 6))
        painter.setPen(color)
        painter.drawText(pill.adjusted(21, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.restore()


AVATAR_COLORS = ("#e0527d", "#7c6ff0", "#f09a3e", "#2fb8a6", "#3b9fd8", "#b569d9", "#4ead5b")


class AvatarDelegate(QStyledItemDelegate):
    """Shows the downloaded avatar, or a coloured circle with initials when there is none."""
    def __init__(self, window):
        super().__init__(window.table)
        self.window = window

    def paint(self, painter, option, index):
        model = self.window.model
        row = model.rows[index.row()]
        tokens = TOKENS[self.window.settings["theme"]]
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, QColor(tokens["selected"]))
        icon = index.data(Qt.DecorationRole)
        box = QRectF(option.rect.center().x() - 15, option.rect.center().y() - 15, 30, 30)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if icon:
            painter.drawPixmap(box.toRect(), icon.pixmap(30, 30))
        else:
            name = str(row.get("account_id") or "?")
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(AVATAR_COLORS[sum(map(ord, name)) % len(AVATAR_COLORS)]))
            painter.drawEllipse(box)
            initials = "".join(c for c in name if c.isalnum())[:2].upper() or "?"
            font = QFont(painter.font())
            font.setBold(True)
            font.setPointSize(8)
            painter.setFont(font)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(box, Qt.AlignCenter, initials)
        painter.restore()


def label(text, role=None):
    widget = QLabel(text)
    widget.setWordWrap(True)
    if role:
        widget.setProperty("role", role)
    return widget


def button(text, callback, role=None, tooltip=None):
    widget = QPushButton(text)
    if role:
        widget.setProperty("role", role)
    widget.setCursor(Qt.PointingHandCursor)
    widget.setToolTip(tooltip or text)
    widget.clicked.connect(callback)
    return widget


class TaskSignals(QObject):
    result = Signal(object)
    progress = Signal(object)
    error = Signal(str)
    finished = Signal()


class Task(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.signals = TaskSignals()

    def run(self):
        try:
            self.signals.result.emit(self.fn())
        except Exception as exc:
            message = str(exc) if isinstance(exc, AppError) else "Thao tác chưa hoàn tất. Kiểm tra cấu hình và trạng thái GPM trước khi thử lại."
            self.signals.error.emit(message)
        finally:
            self.signals.finished.emit()


class Bridge(QObject):
    update = Signal(str, str)
    finished = Signal()


def counter_value(raw):
    text = str(raw).strip().replace(" ", "").upper()
    match = re.fullmatch(r"(\d+(?:[.,]\d+)?)([KMB])", text)
    if len(text) > 24:
        return None
    if match:
        return round(float(match[1].replace(",", ".")) * {"K": 1000, "M": 10**6, "B": 10**9}[match[2]])
    digits = text.replace(",", "").replace(".", "")
    return int(digits) if digits.isdecimal() else None


def status_kind(row, busy=()):
    text = str(row.get("status") or "").lower()
    if "lỗi" in text or "thất bại" in text or "không thể" in text:
        return "bad"
    if row.get("profile_id") in busy or text.startswith("đang"):
        return "info"
    if "chờ" in text:
        return "warn"
    return "ok"


def has_tiktok_id(row):
    return str(row["info"].get("username") or "").strip().lstrip("@") not in ("", "--")


def privacy_label(info):
    value = info.get("is_private") if isinstance(info, dict) else None
    if value is True:
        return "Riêng tư"
    if value is False:
        return "Công khai"
    return "—"


class AccountModel(QAbstractTableModel):
    HEADERS = ["Chọn", "Avatar", "Profile", "ID nhập", "Email đăng nhập", "TikTok ID", "ID số",
               "Follower", "Following", "Tổng tim", "Proxy", "Trạng thái", "Cập nhật", "Quy trình", "Mở/Đóng",
               "Video hôm nay", "Ngày tạo TK", "Nhóm", "Chế độ TK"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows, self.checked, self.avatars = [], set(), {}
        self.network = QNetworkAccessManager(self)
        self.requested = set()
        self.query = ""
        self.all_rows = []
        self.filtered = []
        self.page = self.page_size = 0
        self.pages = 1
        self.filters = {}
        self.sort_mode = ""
        self.status_filter = ""
        self.groups = {}
        self.hidden_groups = set()
        self.open_profiles = set()
        self.busy_profiles = set()

    def refresh(self, rows):
        self.all_rows = rows
        existing = {r["key"] for r in rows}
        self.checked.intersection_update(existing)
        self.checked.difference_update(r["key"] for r in rows if (r.get("group_id") or 0) in self.hidden_groups)
        self.apply_filter()
        for row in rows:
            url = row["info"].get("avatar")
            if url and url not in self.requested and url.startswith("https://"):
                self.requested.add(url)
                request = QNetworkRequest(QUrl(url))
                request.setTransferTimeout(12000)
                reply = self.network.get(request)
                reply.finished.connect(lambda r=reply, u=url: self.avatar_ready(r, u))

    def avatar_ready(self, reply, url):
        if reply.error() == reply.NetworkError.NoError:
            pixmap = QPixmap()
            if pixmap.loadFromData(reply.readAll()):
                self.avatars[url] = QIcon(pixmap.scaled(32, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                if self.rows:
                    self.dataChanged.emit(self.index(0, 1), self.index(len(self.rows) - 1, 1), [Qt.DecorationRole])
        reply.deleteLater()

    def matches(self, row):
        f = self.filters
        if (row.get("group_id") or 0) in self.hidden_groups:
            return False
        if self.status_filter and status_kind(row, self.busy_profiles) != self.status_filter:
            return False
        if f.get("no_proxy") and row["proxy"]:
            return False
        if f.get("no_login") and has_tiktok_id(row):
            return False
        if f.get("no_video") and row.get("videos", 0):
            return False
        if f.get("no_today") and row.get("videos_today", 0):
            return False
        low, high = f.get("likes_min"), f.get("likes_max")
        if low is not None or high is not None:
            value = counter_value(row["info"].get("likes"))
            if value is None or (low is not None and value < low) or (high is not None and value > high):
                return False
        return not self.query or self.query in " ".join(str(row.get(k, "")) for k in
            ("account_id", "email", "profile_name", "status")).lower() or self.query in str(row["info"].get("username", "")).lower() or self.query in privacy_label(row["info"]).lower()

    def apply_filter(self, query=None):
        if query is not None:
            self.query = query.strip().lower()
            self.page = 0
        self.beginResetModel()
        self.filtered = [r for r in self.all_rows if self.matches(r)]
        if self.sort_mode:
            field, direction = self.sort_mode.split(":")
            def order(row):
                value = counter_value(row["info"].get(field))
                return value is None, (value or 0) * (-1 if direction == "desc" else 1)
            self.filtered.sort(key=order)
        size = self.page_size or max(1, len(self.filtered))
        self.pages = max(1, (len(self.filtered) + size - 1) // size)
        self.page = max(0, min(self.page, self.pages - 1))
        self.rows = self.filtered[self.page * size:(self.page + 1) * size]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole:
            return self.HEADERS[section] if orientation == Qt.Horizontal else self.page * self.page_size + section + 1

    def flags(self, index):
        flags = super().flags(index)
        return flags | Qt.ItemIsUserCheckable if index.column() == 0 else flags

    def setData(self, index, value, role=Qt.EditRole):
        if index.column() == 0 and role == Qt.CheckStateRole:
            key = self.rows[index.row()]["key"]
            self.checked.discard(key) if key in self.checked else self.checked.add(key)
            self.dataChanged.emit(index, index, [Qt.CheckStateRole])
            return True
        return False

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row, col = self.rows[index.row()], index.column()
        info = row["info"]
        if role == Qt.CheckStateRole and col == 0:
            return Qt.Checked if row["key"] in self.checked else Qt.Unchecked
        if role == Qt.DecorationRole and col == 1:
            return self.avatars.get(info.get("avatar", ""))
        if role == Qt.TextAlignmentRole and col in (7, 8, 9, 15):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ToolTipRole and col == 15:
            return f"Hôm nay có {row.get('posts_today', 0)} bài đã xác nhận, gồm {row.get('videos_today', 0)} video."
        if role == Qt.ToolTipRole and col == 5:
            return "Đã đăng nhập" if has_tiktok_id(row) else "Chưa lấy được TikTok ID"
        if role == Qt.ForegroundRole and col == 5 and has_tiktok_id(row):
            return QColor("#00856b" if self.parent().settings["theme"] == "light" else "#63dfcd")
        if role == Qt.ToolTipRole and col == 11:
            return row["status"]
        if role == Qt.ForegroundRole and col == 11:
            token = {"ok": "ok", "info": "info", "warn": "warn", "bad": "danger"}[status_kind(row, self.busy_profiles)]
            return QColor(TOKENS[self.parent().settings["theme"]][token])
        if role == Qt.ToolTipRole and col == 10:
            proxy = parse_proxy(row["proxy"], allow_empty=True)
            return proxy.display_name if proxy.raw else "Chưa gán"
        if role == Qt.ToolTipRole and col == 18:
            state = info.get("is_private")
            return "Tài khoản đang để chế độ riêng tư" if state is True else "Tài khoản đang để công khai" if state is False else "Chưa kiểm tra chế độ riêng tư"
        if role == Qt.ForegroundRole and col == 18:
            state = info.get("is_private")
            if state is True:
                return QColor(TOKENS[self.parent().settings["theme"]]["warn"])
            if state is False:
                return QColor(TOKENS[self.parent().settings["theme"]]["ok"])
            return None
        if role != Qt.DisplayRole:
            return None
        proxy = parse_proxy(row["proxy"], allow_empty=True)
        values = ["", "" if info.get("avatar") else "--", row["profile_name"] or "Chưa gắn",
                  row["account_id"], row["email"], info.get("username", "--"), info.get("user_id", "--"),
                  info.get("followers", "--"), info.get("following", "--"), info.get("likes", "--"),
                  proxy.display_name if proxy.raw else "Chưa gán",
                  "Đã đăng nhập" if has_tiktok_id(row) and row["status"] in ("Sẵn sàng", "Hoàn tất", "Profile đã đóng") else row["status"],
                  info.get("updated", "--"),
                  WORKFLOWS.get(row.get("workflow"), WORKFLOWS["full"]),
                  ("Cần khôi phục" if row.get("creation_pending") or "chưa được xác nhận" in row["status"] else "Chưa tạo") if not row["profile_id"] else "Đang chạy" if row["profile_id"] in self.busy_profiles
                  else "Đóng" if row["profile_id"] in self.open_profiles else "Mở", row.get("videos_today", 0),
                  info.get("created_date") or "—", self.groups.get(row.get("group_id"), "Chưa phân nhóm"),
                  privacy_label(info)]
        return str(values[col])


class MainWindow(QMainWindow):
    def __init__(self, store):
        super().__init__()
        self.store, self.settings = store, store.settings()
        self.engine = None
        self.busy = False
        self.tasks = set()
        self.gpm_profiles = []
        self.inputs = {}
        self.dirty_labels = []
        self.available_release = None
        self.update_pending = False
        self.installing_update = False
        self.downloaded_update = None
        self.monitor_busy = False
        self.deletion_busy = False
        self.deletion_progress = None
        self.deletion_has_profiles = False
        self.closing = False
        self.closed_observations = {}
        self.setWindowTitle("auto_TikTok")
        self.resize(1450, 900)
        self.setMinimumSize(1000, 680)
        self.bridge = Bridge(self)
        self.bridge.update.connect(self.task_update)
        self.bridge.finished.connect(self.run_finished)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(self.refresh)
        root = QWidget()
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        sidebar = QFrame()
        sidebar.setProperty("role", "sidebar")
        sidebar.setFixedWidth(224)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(12, 16, 12, 16)
        brand = QHBoxLayout()
        logo = QLabel("T")
        logo.setProperty("role", "logo")
        logo.setAlignment(Qt.AlignCenter)
        logo.setFixedSize(34, 34)
        brand.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(label("auto_TikTok", "brand"))
        names.addWidget(label("Quản lý & tự động hóa", "subtitle"))
        brand.addLayout(names, 1)
        side.addLayout(brand)
        side.addSpacing(20)
        self.stack = QStackedWidget()
        self.nav = []
        pages = [("Tài khoản", self.accounts_page), ("Quy trình", self.workflow_page),
                 ("Nội dung đăng", self.content_page),
                 ("Lịch sử", self.history_page), ("Cài đặt", self.settings_page),
                 ("Thùng rác", self.trash_page)]
        for index, (title, factory) in enumerate(pages):
            nav = button(title, lambda checked=False, i=index: self.navigate(i), "nav")
            nav.setCheckable(True)
            self.nav.append(nav)
            side.addWidget(nav)
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(24, 20, 24, 20)
            layout.setSpacing(12)
            layout.addWidget(label(title, "title"))
            factory(layout)
            if title in ("Quy trình", "Nội dung đăng", "Cài đặt"):
                scroll = QScrollArea()
                scroll.setWidgetResizable(True)
                scroll.setWidget(page)
                self.stack.addWidget(scroll)
            else:
                self.stack.addWidget(page)
        side.addStretch()
        status_box = QFrame()
        status_box.setProperty("role", "side-status")
        status_layout = QVBoxLayout(status_box)
        status_layout.setContentsMargins(12, 10, 12, 10)
        status_layout.setSpacing(2)
        status_layout.addWidget(label("● GPM v3 / Global v1", "section"))
        status_layout.addWidget(label(f"Dữ liệu lưu trên máy · v{__version__}", "subtitle"))
        side.addWidget(status_box)
        root_layout.addWidget(sidebar)
        root_layout.addWidget(self.stack, 1)
        self.setCentralWidget(root)
        self.loading_indicator = QWidget()
        indicator_layout = QHBoxLayout(self.loading_indicator)
        indicator_layout.setContentsMargins(4, 0, 4, 0)
        self.loading_spinner = LoadingSpinner()
        self.loading_label = QLabel("Đang xử lý…")
        self.loading_label.setTextFormat(Qt.PlainText)
        self.loading_label.setMaximumWidth(800)
        indicator_layout.addWidget(self.loading_spinner)
        indicator_layout.addWidget(self.loading_label)
        self.loading_stop = button("Dừng lượt chạy", self.stop, "danger")
        indicator_layout.addWidget(self.loading_stop)
        self.statusBar().addPermanentWidget(self.loading_indicator)
        self.loading_indicator.hide()
        self.loading_stop.hide()
        self.statusBar().showMessage("Sẵn sàng. Nhập tài khoản để tạo profile GPM tự động.")
        self.navigate(0)
        self.refresh()
        self.apply_theme()
        self.update_timer = QTimer(self)
        self.update_timer.timeout.connect(lambda: self.check_updates(silent=True))
        self.update_timer.start(6 * 60 * 60 * 1000)
        QTimer.singleShot(3000, lambda: self.check_updates(silent=True))
        self.profile_timer = QTimer(self)
        self.profile_timer.timeout.connect(self.monitor_profiles)
        self.profile_timer.start(3000)
        self.window_layout = WindowLayout()
        self.layout_timer = QTimer(self)
        self.layout_timer.timeout.connect(self.arrange_profiles)
        self.layout_timer.start(1500)
        self.deletion_timer = QTimer(self)
        self.deletion_timer.timeout.connect(self.flush_profile_deletions)
        self.deletion_timer.start(5000)

    def navigate(self, index):
        self.stack.setCurrentIndex(index)
        for i, nav in enumerate(self.nav):
            nav.setChecked(i == index)
        if index == 3:
            self.refresh_history()
        elif index == 5:
            self.refresh_trash()

    def row(self, *widgets):
        layout = QHBoxLayout()
        for widget in widgets:
            layout.addWidget(widget)
        layout.addStretch()
        return layout

    def accounts_page(self, layout):
        self.summary = label("", "subtitle")
        layout.addWidget(self.summary)
        self.stat_values = {}
        cards = QHBoxLayout()
        cards.setSpacing(12)
        for key, title, tone in (("total", "Tổng tài khoản", ""), ("ok", "Sẵn sàng", "ok"),
                                 ("info", "Đang chạy", "info"), ("bad", "Cần xử lý", "bad")):
            card = QFrame()
            card.setProperty("role", "card")
            inner = QVBoxLayout(card)
            inner.setContentsMargins(16, 12, 16, 12)
            inner.setSpacing(2)
            inner.addWidget(label(title, "stat-title"))
            value = label("0", "stat-value")
            if tone:
                value.setProperty("tone", tone)
            inner.addWidget(value)
            self.stat_values[key] = value
            cards.addWidget(card, 1)
        layout.addLayout(cards)
        layout.addLayout(self.row(button("Nhập tài khoản", self.import_accounts, "primary"),
            button("Chọn tất cả", lambda: self.select_all(True)), button("Bỏ chọn", lambda: self.select_all(False)),
            button("Xuất dữ liệu", self.export_accounts), button("Gỡ khóa cũ", self.unlock_old_leases),
            button("Đồng bộ GPM", self.sync_gpm, tooltip="Gắn lại tài khoản với profile đang có trong GPM trên máy này")))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Tìm ID, email, profile hoặc trạng thái...")
        self.filter_button = button("Bộ lọc", self.edit_filters)
        columns = QPushButton("Cột hiển thị")
        self.columns_menu = QMenu(columns)
        columns.setMenu(self.columns_menu)
        self.model = AccountModel(self)
        self.model.hidden_groups = set(self.settings["hidden_groups"])
        self.sort_box = QComboBox()
        self.sort_box.addItem("Sắp xếp mặc định", "")
        for field, title in (("followers", "Follower"), ("likes", "Tim")):
            self.sort_box.addItem(title + " cao → thấp", field + ":desc")
            self.sort_box.addItem(title + " thấp → cao", field + ":asc")
        self.sort_box.setCurrentIndex(max(0, self.sort_box.findData(self.settings["sort_accounts"])))
        self.model.sort_mode = self.sort_box.currentData()
        self.sort_box.currentIndexChanged.connect(self.sort_accounts)
        self.group_toggle = button("Danh mục", self.toggle_groups)
        self.group_toggle.setCheckable(True)
        self.group_toggle.setChecked(self.settings["groups_panel"])
        self.chips = {}
        chip_row = QHBoxLayout()
        for key, title in (("", "Tất cả"), ("ok", "Sẵn sàng"), ("info", "Đang chạy"), ("warn", "Chờ"), ("bad", "Lỗi")):
            chip = button(title, lambda checked=False, k=key: self.set_status_filter(k), "chip", "Lọc theo trạng thái: " + title)
            chip.setCheckable(True)
            chip.setChecked(not key)
            self.chips[key] = chip
            chip_row.addWidget(chip)
        chip_row.addStretch()
        layout.addLayout(self.row(self.search, self.filter_button, button("Bỏ lọc", self.clear_filters),
                                  self.sort_box, columns, self.group_toggle))
        layout.addLayout(chip_row)
        self.search.textChanged.connect(self.model.apply_filter)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setWordWrap(False)
        self.table.setIconSize(QSize(32, 32))
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for i, width in enumerate([50, 65, 150, 120, 210, 130, 150, 90, 90, 95, 145, 320, 190, 165, 105, 140]):
            self.table.setColumnWidth(i, width)
        self.table.doubleClicked.connect(lambda _: self.account_details())
        self.table.setItemDelegateForColumn(14, ProfileButtonDelegate(self))
        self.table.setItemDelegateForColumn(11, StatusDelegate(self))
        self.table.setItemDelegateForColumn(1, AvatarDelegate(self))
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.account_menu)
        # The per-row open/close action stays visible even when wide data columns scroll.
        self.table.horizontalHeader().moveSection(14, 2)
        self.table.horizontalHeader().moveSection(15, 4)
        self.table.setColumnWidth(16, 125)
        self.table.setColumnWidth(17, 150)
        self.table.setColumnWidth(18, 105)
        self.table.horizontalHeader().moveSection(16, 7)
        self.table.horizontalHeader().moveSection(18, 8)
        for col in [*range(1, 14), 15, 16, 17, 18]:
            action = self.columns_menu.addAction(self.model.HEADERS[col])
            action.setCheckable(True)
            action.setChecked(col not in self.settings["hidden_columns"])
            self.table.setColumnHidden(col, not action.isChecked())
            action.toggled.connect(lambda visible, c=col: self.toggle_column(c, visible))
        splitter = QSplitter(Qt.Horizontal)
        self.group_panel = self.build_groups()
        splitter.addWidget(self.group_panel)
        splitter.addWidget(self.table)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([225, 1000])
        self.group_panel.setVisible(self.group_toggle.isChecked())
        layout.addWidget(splitter, 1)
        self.page_size = QComboBox()
        for size in (10, 20, 30, 50, 100, 200, 500, 0):
            self.page_size.addItem(str(size) if size else "Tất cả", size)
        self.page_size.setCurrentIndex(self.page_size.findData(self.settings["page_size"]))
        self.model.page_size = self.page_size.currentData() or 0
        self.page_size.currentIndexChanged.connect(self.change_page_size)
        self.prev_page = button("Trước", lambda: self.change_page(-1))
        self.next_page = button("Sau", lambda: self.change_page(1))
        self.page_label = QLabel()
        self.model.modelReset.connect(self.update_page)
        layout.addLayout(self.row(QLabel("Số dòng/trang"), self.page_size, self.prev_page,
                                  self.page_label, self.next_page, button("Chọn trang này", self.select_page)))
        self.count_day = time.strftime("%Y-%m-%d")
        self.day_timer = QTimer(self)
        self.day_timer.timeout.connect(self.check_day)
        self.day_timer.start(30000)
        self.run_mode = QComboBox()
        self.run_mode.setAccessibleName("Quy trình chạy")
        self.run_mode.addItem("Chọn quy trình chạy", None)
        self.run_mode.addItem("Đăng Video", "upload")
        self.run_mode.addItem("Đăng Ảnh", "upload_photo")
        self.run_mode.addItem("Xem Và Tương Tác", "interact")
        self.run_mode.addItem("Đăng Nhập Tự Động", "login")
        self.run_mode.addItem("Nuôi Nick Chuyên Sâu", "deep_nurture")
        self.run_button = button("Chạy đã chọn", self.start_selected, "primary")
        self.pause_button = button("Tạm dừng", self.pause)
        self.stop_button = button("Dừng", self.stop, "danger")
        self.pause_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self.model.dataChanged.connect(self.update_selection_count)
        self.model.layoutChanged.connect(self.update_selection_count)
        self.model.modelReset.connect(self.update_selection_count)
        self.table.selectionModel().selectionChanged.connect(self.update_selection_count)
        self.update_selection_count()
        bar = QFrame()
        bar.setProperty("role", "actionbar")
        bar_layout = self.row(self.run_mode, self.run_button, self.pause_button, self.stop_button,
            button("Xếp lại cửa sổ", lambda: self.arrange_profiles(True)))
        bar_layout.setContentsMargins(12, 8, 12, 8)
        bar.setLayout(bar_layout)
        layout.addWidget(bar)
        layout.addWidget(label("Chọn tất cả áp dụng cho mọi trang đã lọc. Chuột phải → Chạy ngay để chạy cùng một tác vụ cho nhóm đã chọn.", "subtitle"))

    def set_status_filter(self, kind):
        self.model.status_filter = kind
        for key, chip in self.chips.items():
            chip.setChecked(key == kind)
        self.model.apply_filter()

    def sort_accounts(self):
        self.model.sort_mode = self.settings["sort_accounts"] = self.sort_box.currentData()
        self.store.save_settings({"sort_accounts": self.model.sort_mode})
        self.change_page(-self.model.page)

    def build_groups(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 6, 0)
        title = QLabel("Quản lý danh mục")
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        self.group_search = QLineEdit()
        self.group_search.setPlaceholderText("Tìm nhóm…")
        self.group_search.textChanged.connect(self.search_groups)
        layout.addWidget(self.group_search)
        self.group_list = QListWidget()
        self.group_list.setSpacing(2)
        self.group_list.setAlternatingRowColors(True)
        self.group_list.itemChanged.connect(self.change_visibility)
        layout.addWidget(self.group_list, 1)
        layout.addLayout(self.row(button("Thêm", lambda: self.edit_group()),
                                  button("Đổi tên", lambda: self.edit_group(self.current_group())),
                                  button("Xóa", self.remove_group)))
        layout.addLayout(self.row(button("Hiện hết", lambda: self.show_groups(True)),
                                  button("Ẩn hết", lambda: self.show_groups(False))))
        self.group_signature = None
        return panel

    def toggle_groups(self, visible):
        self.group_panel.setVisible(visible)
        self.settings["groups_panel"] = visible
        self.store.save_settings({"groups_panel": visible})

    def current_group(self):
        item = self.group_list.currentItem()
        return item.data(Qt.UserRole) if item else 0

    def search_groups(self):
        query = self.group_search.text().strip().casefold()
        for i in range(self.group_list.count()):
            item = self.group_list.item(i)
            item.setHidden(query not in item.toolTip().casefold())

    def refresh_groups(self, rows):
        self.model.groups = self.store.groups()
        counts = Counter(a["group_id"] or 0 for a in rows)
        hidden = self.model.hidden_groups
        signature = (self.model.groups, counts, frozenset(hidden))
        if signature == self.group_signature:
            return
        self.group_signature = signature
        current = self.current_group()
        self.group_list.blockSignals(True)
        self.group_list.clear()
        for gid, name in [(0, "Chưa phân nhóm"), *self.model.groups.items()]:
            item = QListWidgetItem(f"{name}  ({counts[gid]})")
            item.setSizeHint(QSize(0, 30))
            item.setToolTip(name)
            item.setData(Qt.UserRole, gid)
            item.setCheckState(Qt.Unchecked if gid in hidden else Qt.Checked)
            self.group_list.addItem(item)
            if gid == current:
                self.group_list.setCurrentItem(item)
        self.group_list.blockSignals(False)
        self.group_toggle.setText(f"Danh mục ({len(hidden)} ẩn)" if hidden else "Danh mục")
        self.search_groups()

    def save_visibility(self, rebuild=True):
        self.settings["hidden_groups"] = sorted(self.model.hidden_groups)
        self.store.save_settings({"hidden_groups": self.settings["hidden_groups"]})
        self.model.page = 0
        if rebuild:
            self.refresh_groups(self.model.all_rows)
        else:
            hidden = len(self.model.hidden_groups)
            self.group_toggle.setText(f"Danh mục ({hidden} ẩn)" if hidden else "Danh mục")
            self.group_signature = None
        self.model.refresh(self.model.all_rows)

    def change_visibility(self, item):
        gid = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked:
            self.model.hidden_groups.discard(gid)
        else:
            self.model.hidden_groups.add(gid)
        self.save_visibility(rebuild=False)

    def show_groups(self, visible):
        self.model.hidden_groups = set() if visible else {0, *self.model.groups}
        self.save_visibility()

    def edit_group(self, group_id=None, keys=None):
        if group_id == 0:
            self.statusBar().showMessage("Chọn một nhóm đã tạo để đổi tên.", 4000)
            return
        name, ok = QInputDialog.getText(self, "Đổi tên nhóm" if group_id else "Tạo nhóm mới",
                                       "Tên nhóm", text=self.model.groups.get(group_id, ""))
        if ok:
            try:
                gid = self.store.save_group(name, group_id)
                self.group_search.clear()
                if keys:
                    self.assign_group(keys, gid)
                else:
                    self.refresh()
            except AppError as exc:
                self.error(str(exc))

    def assign_group(self, keys, group_id):
        try:
            self.store.assign_group(keys, group_id)
            self.refresh()
            self.statusBar().showMessage(f"Đã cập nhật nhóm cho {len(keys)} tài khoản.", 4000)
        except AppError as exc:
            self.error(str(exc))

    def remove_group(self):
        gid = self.current_group()
        if not gid:
            self.statusBar().showMessage("Chọn một nhóm đã tạo để xóa.", 4000)
            return
        if QMessageBox.question(self, "Xóa nhóm", f"Xóa nhóm {self.model.groups[gid]}? "
                "Tài khoản được giữ lại trong Chưa phân nhóm.", QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) == QMessageBox.Yes:
            self.store.delete_group(gid)
            self.model.hidden_groups.discard(gid)
            self.model.hidden_groups.discard(0)
            self.settings["hidden_groups"] = sorted(self.model.hidden_groups)
            self.store.save_settings({"hidden_groups": self.settings["hidden_groups"]})
            self.refresh()

    def check_day(self):
        if not self.closing and self.count_day != time.strftime("%Y-%m-%d"):
            self.refresh()

    def toggle_column(self, col, visible):
        self.table.setColumnHidden(col, not visible)
        hidden = [c for c in range(self.model.columnCount()) if self.table.isColumnHidden(c)]
        self.settings["hidden_columns"] = hidden
        self.store.save_settings({"hidden_columns": hidden})

    def change_page_size(self):
        size = self.page_size.currentData()
        self.model.page_size = self.settings["page_size"] = size
        self.store.save_settings({"page_size": size})
        self.model.page = 0
        self.change_page(0)

    def change_page(self, step):
        self.model.page += step
        self.model.apply_filter()
        self.table.scrollToTop()

    def update_page(self):
        m = self.model
        self.page_label.setText(f"Trang {m.page + 1}/{m.pages} · {len(m.filtered)} tài khoản")
        self.prev_page.setEnabled(m.page > 0)
        self.next_page.setEnabled(m.page + 1 < m.pages)
        self.filter_button.setText(f"Bộ lọc ({len(m.filters)})" if m.filters else "Bộ lọc")

    def clear_filters(self):
        self.model.filters = {}
        self.search.clear()
        self.model.status_filter = ""
        for key, chip in self.chips.items():
            chip.setChecked(not key)
        self.model.apply_filter("")

    def edit_filters(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Lọc tài khoản")
        form = QFormLayout(dialog)
        ranges, checks = {}, {}
        for key, hint in (("likes_min", "Từ"), ("likes_max", "Đến")):
            box = QLineEdit(str(self.model.filters.get(key, "")))
            box.setPlaceholderText(hint)
            ranges[key] = box
        form.addRow("Tim", self.row(*ranges.values()))
        for key, title in (("no_proxy", "Chưa có proxy"), ("no_login", "Chưa đăng nhập (chưa có TikTok ID)"),
                           ("no_video", "Chưa từng đăng video qua app"), ("no_today", "Chưa đăng video hôm nay")):
            checks[key] = QCheckBox(title)
            checks[key].setChecked(self.model.filters.get(key, False))
            form.addRow(checks[key])
        actions = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        actions.button(QDialogButtonBox.Ok).setText("Áp dụng")
        actions.button(QDialogButtonBox.Cancel).setText("Hủy")
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        form.addRow(actions)
        while dialog.exec() == QDialog.Accepted:
            values = {k: counter_value(b.text()) for k, b in ranges.items() if b.text().strip()}
            if None in values.values() or values.get("likes_min", 0) > values.get("likes_max", float("inf")):
                QMessageBox.warning(dialog, "Bộ lọc", "Nhập khoảng số hợp lệ, ví dụ 1000 đến 5K.")
                continue
            self.model.filters = dict(values, **{k: True for k, b in checks.items() if b.isChecked()})
            self.model.apply_filter(self.search.text())
            break

    def form_group(self, title):
        group = QGroupBox(title)
        form = QFormLayout(group)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setVerticalSpacing(12)
        return group, form

    def update_selection_count(self, *args):
        if hasattr(self, "run_button"):
            count = len(self.model.checked) or len(self.table.selectionModel().selectedRows())
            self.run_button.setText(f"Chạy {count} tài khoản đã chọn")

    def input(self, key, kind="line", options=None, minimum=0, maximum=100):
        value = self.settings[key]
        if kind == "spin":
            widget = QSpinBox()
            widget.setRange(minimum, maximum)
            widget.setValue(value)
        elif kind == "check":
            widget = ToggleSwitch("Bật")
            widget.setProperty("theme", self.settings["theme"])
            widget.setChecked(value)
        elif kind == "text":
            widget = QPlainTextEdit(value)
            widget.setMinimumHeight(100)
        elif kind == "combo":
            widget = QComboBox()
            for title, data in options:
                widget.addItem(title, data)
            widget.setCurrentIndex(max(0, widget.findData(value)))
        else:
            widget = QLineEdit(str(value))
            if kind == "password":
                widget.setEchoMode(QLineEdit.Password)
        self.inputs[key] = (kind, widget)
        for signal in ("valueChanged", "toggled", "textChanged", "currentIndexChanged"):
            if hasattr(widget, signal):
                getattr(widget, signal).connect(self.mark_dirty)
        return widget

    def mark_dirty(self, *args):
        if getattr(self, "loading_settings", False):
            return
        for dirty in self.dirty_labels:
            dirty.setText("⚠ Có thay đổi chưa lưu")

    def slider_input(self, key, minimum, maximum):
        """Spin box plus slider kept in sync; the spin box stays the stored input."""
        spin = self.input(key, "spin", minimum=minimum, maximum=maximum)
        slider = QSlider(Qt.Horizontal)
        slider.setRange(minimum, maximum)
        slider.setValue(spin.value())
        slider.valueChanged.connect(spin.setValue)
        spin.valueChanged.connect(slider.setValue)
        holder = QWidget()
        holder.setStyleSheet("background: transparent;")
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(slider, 1)
        row.addWidget(spin)
        return holder

    def save_bar(self, *extra):
        bar = QFrame()
        bar.setProperty("role", "actionbar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(14, 8, 14, 8)
        dirty = label("", "subtitle")
        dirty.setProperty("tone", "warn")
        self.dirty_labels.append(dirty)
        row.addWidget(dirty, 1)
        for widget in extra:
            row.addWidget(widget)
        row.addWidget(button("Lưu cấu hình", self.save_settings, "primary"))
        return bar

    def workflow_page(self, layout):
        layout.addWidget(label("Toàn bộ quy trình chạy lần lượt: kiểm tra phiên đăng nhập, xem và tương tác, đăng bài, cập nhật thông tin (không chạy đăng nhập tự động).", "subtitle"))
        body = QHBoxLayout()
        body.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)
        group, form = self.form_group("Xem video")
        for title, key, low, high in [("Số video tối thiểu", "watch_min", 1, 100), ("Số video tối đa", "watch_max", 1, 100),
                                      ("Thời gian xem tối thiểu (giây)", "watch_seconds_min", 1, 600),
                                      ("Thời gian xem tối đa (giây)", "watch_seconds_max", 1, 600)]:
            form.addRow(title, self.slider_input(key, low, high))
        left.addWidget(group)
        group, form = self.form_group("Thả tim")
        form.addRow("Thả tim", self.input("like_enabled", "check"))
        form.addRow("Tỷ lệ tim (%)", self.slider_input("like_percent", 0, 100))
        left.addWidget(group)
        group, form = self.form_group("Bình luận")
        form.addRow("Bình luận", self.input("comment_enabled", "check"))
        form.addRow("Tỷ lệ bình luận (%)", self.slider_input("comment_percent", 0, 100))
        form.addRow("Bình luận tối đa mỗi lượt", self.input("comment_max", "spin", minimum=0, maximum=100))
        form.addRow("Mẫu bình luận (mỗi dòng một câu)", self.input("comments", "text"))
        left.addWidget(group)
        group, form = self.form_group("Nuôi nick chuyên sâu")
        dn_default = self.input("deep_nurture_default", "check")
        dn_default.setText("Mặc định (lướt → đăng 1 bài → lướt tiếp 3–5 video → đăng 1 bài)")
        dn_posts = self.input("deep_nurture_posts", "spin", minimum=1, maximum=20)
        dn_watch_min = self.input("deep_nurture_watch_min", "spin", minimum=1, maximum=100)
        dn_watch_max = self.input("deep_nurture_watch_max", "spin", minimum=1, maximum=100)
        form.addRow("Kịch bản mặc định", dn_default)
        form.addRow("Số video đăng mỗi lượt", dn_posts)
        form.addRow("Số video xem tối thiểu mỗi lần", dn_watch_min)
        form.addRow("Số video xem tối đa mỗi lần", dn_watch_max)
        self.deep_nurture_summary = label("", "subtitle")
        form.addRow(self.deep_nurture_summary)
        left.addWidget(group)
        body.addLayout(left, 1)
        side = QFrame()
        side.setProperty("role", "card")
        side.setFixedWidth(300)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(16, 14, 16, 14)
        side_layout.setSpacing(10)
        side_layout.addWidget(label("Thứ tự chạy mỗi profile", "section"))
        self.step_labels = []
        for number, (title, hint) in enumerate([("Mở profile & proxy", "Gọi link xoay, chờ 5–10 giây"),
                ("Kiểm tra phiên đăng nhập", "Dùng phiên sẵn có; không chạy đăng nhập tự động"), ("Xem & tương tác", ""),
                ("Đăng bài", "Lấy nội dung từ thư mục đăng"), ("Cập nhật thông tin", "Follower, following, tim")], 1):
            side_layout.addWidget(label(f"{number}. {title}", "section"))
            hint_label = label(hint, "subtitle")
            side_layout.addWidget(hint_label)
            self.step_labels.append(hint_label)
        side_layout.addStretch()
        body.addWidget(side)
        layout.addLayout(body)
        for key in ("watch_min", "watch_max", "like_percent", "comment_percent", "like_enabled", "comment_enabled",
                    "deep_nurture_default", "deep_nurture_posts", "deep_nurture_watch_min", "deep_nurture_watch_max"):
            widget = self.inputs[key][1]
            getattr(widget, "valueChanged", getattr(widget, "toggled", None)).connect(self.update_steps)
        self.update_steps()
        layout.addWidget(label("Proxy cùng IP:Port chạy lần lượt. Trước mỗi lượt đăng/tương tác: gọi link xoay, chờ ngẫu nhiên 5–10 giây rồi mở profile.", "subtitle"))
        layout.addWidget(self.save_bar())
        layout.addStretch()

    def update_steps(self, *args):
        value = lambda key: self.inputs[key][1]
        like = f"tim {value('like_percent').value()}%" if value("like_enabled").isChecked() else "tắt tim"
        comment = f"bình luận {value('comment_percent').value()}%" if value("comment_enabled").isChecked() else "tắt bình luận"
        self.step_labels[2].setText(f"{value('watch_min').value()}–{value('watch_max').value()} video · {like} · {comment}")
        use_default = value("deep_nurture_default").isChecked()
        for key in ("deep_nurture_posts", "deep_nurture_watch_min", "deep_nurture_watch_max"):
            value(key).setEnabled(not use_default)
        if use_default:
            self.deep_nurture_summary.setText(
                f"Đang dùng mặc định: lướt {value('watch_min').value()}–{value('watch_max').value()} video → đăng 1 bài → lướt 3–5 video → đăng 1 bài.")
        else:
            self.deep_nurture_summary.setText(
                f"Tùy chỉnh: đăng {value('deep_nurture_posts').value()} bài, trước mỗi bài lướt ngẫu nhiên "
                f"{value('deep_nurture_watch_min').value()}–{value('deep_nurture_watch_max').value()} video.")

    def browse_field(self, key, file=False):
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        field = self.input(key)
        row.addWidget(field, 1)
        def choose():
            path = QFileDialog.getOpenFileName(self, "Chọn GPM", "", "GPM (*.exe)")[0] if file else QFileDialog.getExistingDirectory(self, "Chọn thư mục")
            if path:
                field.setText(path)
        row.addWidget(button("Chọn...", choose))
        return holder

    def content_page(self, layout):
        layout.addWidget(label("Mỗi tài khoản chọn ngẫu nhiên một video hoặc một bộ ảnh trong thư mục. Lịch sử theo nội dung file giúp tránh đăng lại.", "subtitle"))
        group, form = self.form_group("Nội dung và caption")
        form.addRow("Thư mục video / nội dung chung", self.browse_field("media_dir"))
        form.addRow("Thư mục ảnh riêng (để trống dùng thư mục chung)", self.browse_field("photo_dir"))
        form.addRow("Loại bài mặc định (khi chạy Toàn bộ)", self.input("media_kind", "combo", [("Video", "video"), ("Ảnh / bộ ảnh", "photo")]))
        form.addRow("Số ảnh tối thiểu mỗi bài", self.input("photo_min", "spin", minimum=1, maximum=35))
        form.addRow("Số ảnh tối đa mỗi bài", self.input("photo_max", "spin", minimum=1, maximum=35))
        form.addRow("Dùng cùng file giữa các tài khoản", self.input("allow_shared_media", "check"))
        form.addRow("Xóa video gốc sau khi xác nhận đăng và chờ 60s", self.input("delete_video_after_post", "check"))
        form.addRow("Xóa ảnh gốc sau khi xác nhận đăng và chờ 60s", self.input("delete_photo_after_post", "check"))
        sound_toggle = self.input("photo_sound_enabled", "check")
        sound_names = self.input("photo_sounds", "text")
        sound_names.setPlaceholderText("Mỗi dòng một tên bài/âm thanh, app chọn ngẫu nhiên. Để trống: lấy ngẫu nhiên từ mục Đề xuất.")
        form.addRow("Thêm nhạc cho bài ảnh", sound_toggle)
        form.addRow("Tên nhạc cần tìm", sound_names)
        sound_toggle.toggled.connect(sound_names.setEnabled)
        sound_names.setEnabled(sound_toggle.isChecked())
        caption_toggle = self.input("caption_enabled", "check")
        caption_mode = self.input("caption_mode", "combo", [("Nhập thủ công", "manual"), ("Ngẫu nhiên từ mẫu", "templates")])
        caption_manual = self.input("caption", "text")
        caption_templates = self.input("captions", "text")
        hashtag_toggle = self.input("hashtags_enabled", "check")
        hashtag_input = self.input("hashtags")
        form.addRow("Bật caption", caption_toggle)
        form.addRow("Nguồn caption", caption_mode)
        form.addRow("Caption thủ công", caption_manual)
        form.addRow("Caption mẫu (mỗi dòng một mẫu)", caption_templates)
        form.addRow("Bật hashtag", hashtag_toggle)
        form.addRow("Hashtag", hashtag_input)
        def sync_caption_fields():
            on = caption_toggle.isChecked()
            for widget in (caption_mode, caption_manual, caption_templates):
                widget.setEnabled(on)
            hashtag_input.setEnabled(hashtag_toggle.isChecked())
        caption_toggle.toggled.connect(sync_caption_fields)
        hashtag_toggle.toggled.connect(sync_caption_fields)
        sync_caption_fields()
        layout.addWidget(group)
        layout.addWidget(label("Biến trong mẫu: {id}, {username}, {filename}. Caption thủ công được giữ nguyên, chỉ nối thêm hashtag anh nhập.", "subtitle"))
        layout.addWidget(self.save_bar(button("Xem trước caption", self.preview_caption)))
        layout.addStretch()

    def profiles_page(self, layout):
        layout.addWidget(label("Thao tác qua Local API. GPM chạy nền; link xoay chỉ nằm trong dữ liệu auto_TikTok.", "subtitle"))
        layout.addLayout(self.row(button("Kiểm tra / mở GPM", self.check_gpm, "primary"),
            button("Đồng bộ profile", self.sync_profiles), button("Đổi tên profile", self.rename_profile),
            button("Xóa profile trên GPM", self.delete_profile, "danger")))
        self.profile_list = QPlainTextEdit()
        self.profile_list.setReadOnly(True)
        self.profile_list.setPlaceholderText("Bấm Đồng bộ profile để xem danh sách từ GPM.")
        layout.addWidget(self.profile_list, 1)
        group, form = self.form_group("Kho proxy")
        self.proxy_list = QPlainTextEdit()
        self.proxy_list.setReadOnly(True)
        self.proxy_list.setMaximumHeight(160)
        form.addRow(self.proxy_list)
        actions = QWidget()
        actions.setLayout(self.row(button("Nhập proxy", self.import_proxies),
                                   button("Gán cho tài khoản đã chọn", self.assign_proxies)))
        form.addRow(actions)
        layout.addWidget(group)
        layout.addWidget(label("Định dạng: IP:Port:tk:mk|link xoay. GPM chỉ nhận phần trước dấu |. Chọn tài khoản ở trang Tài khoản trước khi gán.", "subtitle"))

    def history_page(self, layout):
        self.history_label = label("Lịch sử lỗi", "subtitle")
        layout.addWidget(self.history_label)
        layout.addLayout(self.row(button("Làm mới", self.refresh_history),
                                  button("Xóa lỗi đã chọn", lambda: self.delete_history(False)),
                                  button("Xóa tất cả lỗi", lambda: self.delete_history(True)),
                                  button("Xử lý bài chưa rõ kết quả", self.resolve_media)))
        self.history = QTableWidget(0, 4)
        self.history.setHorizontalHeaderLabels(["Thời gian", "Tài khoản", "Tác vụ", "Nội dung lỗi"])
        self.history.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.history.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.history.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.history.horizontalHeader().setStretchLastSection(True)
        for column, width in enumerate((165, 135, 130)):
            self.history.setColumnWidth(column, width)
        self.history_ids = None
        self.history_timer = QTimer(self)
        self.history_timer.timeout.connect(lambda: self.refresh_history() if self.history.isVisible() else None)
        self.history_timer.start(1000)
        layout.addWidget(self.history, 1)

    def trash_page(self, layout):
        layout.addWidget(label("Tài khoản đã xóa vẫn giữ dữ liệu và profile GPM. Khôi phục để dùng lại, hoặc xóa vĩnh viễn để xóa cả profile trên GPM.", "subtitle"))
        layout.addLayout(self.row(button("Khôi phục", self.restore_trash, "primary"),
                                  button("Xóa vĩnh viễn", lambda: self.purge_trash(False), "danger"),
                                  button("Dọn sạch thùng rác", lambda: self.purge_trash(True), "danger")))
        self.trash_table = QTableWidget(0, 4)
        self.trash_table.setHorizontalHeaderLabels(["Tài khoản", "Email", "Profile", "Xóa lúc"])
        self.trash_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.trash_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.trash_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.trash_table.horizontalHeader().setStretchLastSection(True)
        for column, width in enumerate((180, 280, 200)):
            self.trash_table.setColumnWidth(column, width)
        layout.addWidget(self.trash_table, 1)

    def refresh_trash(self):
        entries = self.store.trash()
        self.trash_table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            for column, field in enumerate(("account_id", "email", "profile_name", "deleted_at")):
                item = QTableWidgetItem(str(entry[field] or "—"))
                item.setData(Qt.UserRole, entry["key"])
                self.trash_table.setItem(row, column, item)

    def selected_trash(self):
        return [self.trash_table.item(i.row(), 0).data(Qt.UserRole) for i in self.trash_table.selectionModel().selectedRows()]

    def restore_trash(self):
        keys = self.selected_trash()
        if not keys:
            return self.error("Chọn ít nhất một tài khoản trong thùng rác.")
        try:
            count = self.store.restore_from_trash(keys)
        except AppError as exc:
            return self.error(str(exc))
        self.refresh()
        self.refresh_trash()
        self.statusBar().showMessage(f"Đã khôi phục {count} tài khoản.")

    def purge_trash(self, everything):
        keys = [e["key"] for e in self.store.trash()] if everything else self.selected_trash()
        if not keys:
            return self.error("Thùng rác đang trống." if everything else "Chọn ít nhất một tài khoản trong thùng rác.")
        if QMessageBox.question(self, "Xóa vĩnh viễn",
                f"Xóa vĩnh viễn {len(keys)} tài khoản và profile tương ứng trên GPM? Không thể khôi phục.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        count = self.store.purge_from_trash(keys, self.settings)
        self.refresh()
        self.refresh_trash()
        self.statusBar().showMessage(f"Đã xóa vĩnh viễn {count} tài khoản. App tự hoàn tất xóa profile GPM.")
        QTimer.singleShot(0, self.flush_profile_deletions)

    def settings_page(self, layout):
        group, form = self.form_group("Cập nhật online")
        self.version_label = label("Phiên bản hiện tại: " + __version__)
        self.update_status = label("Chưa kiểm tra phiên bản mới", "subtitle")
        form.addRow(self.version_label)
        form.addRow("Repository GitHub", self.input("github_repo"))
        form.addRow("GitHub token (chỉ dùng cho repo riêng tư)", self.input("github_token", "password"))
        form.addRow("Tự kiểm tra khi mở app và mỗi 6 giờ", self.input("auto_check_updates", "check"))
        form.addRow(self.update_status)
        controls = QWidget()
        self.update_button = button("Cập nhật và tiếp tục", self.install_update, "primary")
        self.update_button.setEnabled(False)
        controls.setLayout(self.row(button("Kiểm tra phiên bản", self.check_updates), self.update_button))
        form.addRow(controls)
        layout.addWidget(group)
        group, form = self.form_group("GPM và chạy đồng thời")
        form.addRow("Số luồng", self.input("threads", "spin", minimum=1, maximum=50))
        form.addRow("Đường dẫn GPM", self.browse_field("gpm_path", True))
        form.addRow("Local API", self.input("gpm_url"))
        form.addRow("Loại GPM", self.input("gpm_mode", "combo", [("Tự nhận diện", "auto"), ("GPM cũ (v3)", "legacy"), ("GPM Global (v1)", "global")]))
        form.addRow("Chrome core khi tạo profile", label("Ngẫu nhiên core đã cài và tương thích Local API GPM"))
        layout.addWidget(group)
        group, form = self.form_group("Email và giao diện")
        mail_key = self.input("mail_api_key", "password")
        mail_key.setPlaceholderText("Nhập API key 1Mail cho máy này")
        form.addRow("API key 1Mail", mail_key)
        form.addRow(button("Kiểm tra mail", self.check_mail))
        form.addRow(label("Nhập key rồi bấm Lưu cài đặt. Bản GitHub không kèm key riêng; mỗi máy cần cấu hình một lần.", "subtitle"))
        form.addRow("Thời gian chờ OTP (giây)", self.input("otp_timeout", "spin", minimum=30, maximum=600))
        form.addRow("Giao diện", self.input("theme", "combo", [("Tối", "dark"), ("Sáng", "light")]))
        layout.addWidget(group)
        layout.addWidget(label("1MailAPI áp dụng cho @1mailapi.com, @hncmail.com, @hncmail.shop và Hotmail (POST /api/hotmail/[apikey], nhập id|hotmail|mkhotmail|mk). Các domain còn lại tự dùng Mail.tm (nhập id|mail|mkmail|mk, không cần API key).", "subtitle"))
        layout.addWidget(label("Mật khẩu, API key và proxy được mã hóa. Khóa dùng Windows DPAPI khi khả dụng; nếu hệ thống không hỗ trợ thì bảo vệ bằng quyền truy cập Windows riêng.", "subtitle"))
        layout.addWidget(self.save_bar(button("Kiểm tra kết nối GPM", self.check_gpm)))
        layout.addStretch()

    def check_mail(self):
        try:
            from .mail import account_provider, mail_provider
            settings = self.collect_settings()
            accounts = self.selected(required=False)
            if len(accounts) != 1:
                raise AppError("Chọn một tài khoản ở trang Tài khoản rồi bấm Kiểm tra mail.")
            provider_name = account_provider(accounts[0])
            if provider_name in ("webmail", "hotmail") and not settings.get("mail_api_key", "").strip():
                raise AppError("Chưa có API key trên máy này. Nhập API key 1Mail rồi bấm Lưu cài đặt.")
            labels = {"mailtm": "Mail.tm", "hotmail": "Hotmail (1MailAPI)", "webmail": "Webmail (1MailAPI)"}
            def check():
                mail_provider(accounts[0], settings).baseline()
                return labels.get(provider_name, provider_name)
            self.async_task(check, lambda name: QMessageBox.information(self, "Kiểm tra mail",
                f"Đã đọc được hộp thư qua {name}. Có thể đăng nhập để lấy OTP mới."))
        except AppError as exc:
            self.error(str(exc))

    def collect_settings(self):
        result = dict(self.settings)
        for key, (kind, widget) in self.inputs.items():
            if kind == "spin":
                value = widget.value()
            elif kind == "check":
                value = widget.isChecked()
            elif kind == "combo":
                value = widget.currentData()
            elif kind == "text":
                value = widget.toPlainText()
            else:
                value = widget.text().strip() if key != "caption" else widget.text()
            result[key] = value
        if (result["watch_min"] > result["watch_max"] or result["watch_seconds_min"] > result["watch_seconds_max"]
                or result["photo_min"] > result["photo_max"]
                or result["deep_nurture_watch_min"] > result["deep_nurture_watch_max"]):
            raise AppError("Giá trị tối thiểu không được lớn hơn tối đa.")
        result["photo_count"] = result["photo_min"]
        GPM(result)  # Validate URL before saving.
        if result["github_repo"]:
            result["github_repo"] = repository(result["github_repo"])
        return result

    def save_settings(self, checked=False, quiet=False):
        try:
            self.settings = self.collect_settings()
            self.store.save_settings(self.settings)
            for dirty in self.dirty_labels:
                dirty.setText("")
            for kind, widget in self.inputs.values():
                if kind == "check":
                    widget.setProperty("theme", self.settings["theme"])
                    widget.update()
            self.apply_theme()
            if not quiet:
                self.statusBar().showMessage("Đã lưu cài đặt. Mở lại app vẫn giữ cấu hình.")
            return True
        except AppError as exc:
            self.error(str(exc))
            return False

    def apply_theme(self):
        app = QApplication.instance()
        tokens = TOKENS[self.settings["theme"]]
        palette = app.palette()
        for role, token in [(QPalette.Window, "background"), (QPalette.WindowText, "text"), (QPalette.Base, "surface"),
                            (QPalette.AlternateBase, "background"), (QPalette.Text, "text"), (QPalette.Button, "raised"),
                            (QPalette.ButtonText, "text"), (QPalette.Highlight, "selected"), (QPalette.HighlightedText, "text")]:
            palette.setColor(role, QColor(tokens[token]))
        palette.setColor(QPalette.Disabled, QPalette.Text, QColor(tokens["muted"]))
        palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(tokens["muted"]))
        app.setPalette(palette)
        app.setStyleSheet(stylesheet(self.settings["theme"]))

    def refresh(self):
        rows = self.store.accounts()
        self.count_day = time.strftime("%Y-%m-%d")
        counts = self.store.publication_counts()
        self.refresh_groups(rows)
        for row in rows:
            row.update(counts.get(row["key"], {}))
        leases = self.store.leases()
        self.model.open_profiles = {s["profile_id"] for s in self.store.sessions()}
        with self.store.guard:
            running = {r[0] for r in self.store.db.execute("SELECT id FROM jobs WHERE state IN ('running','queued','update_wait')")}
        self.model.busy_profiles = {r["resource"][8:] for r in leases if r["resource"].startswith("profile:") and r["owner"] in running}
        self.model.refresh(rows)
        self.summary.setText(f"{len(rows)} tài khoản  |  {self.settings['threads']} luồng tối đa  |  {len({r['owner'] for r in leases})} phiên đang giữ profile/proxy")
        kinds = Counter(status_kind(r, self.model.busy_profiles) for r in rows)
        for key, value in (("total", len(rows)), ("ok", kinds["ok"]), ("info", kinds["info"]), ("bad", kinds["bad"])):
            self.stat_values[key].setText(str(value))
        self.update_loading_ui()
        if hasattr(self, "proxy_list"):
            self.proxy_list.setPlainText("\n".join(f"{p.display_name}  |  {'Có link xoay' if p.rotate_url else 'Chưa có link xoay'}" for p in self.store.proxies()))
        if self.engine and self.engine.progress:
            progress = self.engine.progress
            self.summary.setText(self.summary.text() + f"\nLượt chạy: {progress['processed']}/{progress['total']} | Đang chạy {progress['running']}/{progress['threads']} | Chờ proxy {progress['waiting']} | Đang thu hồi {progress['closing']}")

    def selected(self, required=True):
        keys = self.model.checked.copy()
        if not keys:
            keys = {self.model.rows[i.row()]["key"] for i in self.table.selectionModel().selectedRows()}
        rows = [r for r in self.store.accounts() if r["key"] in keys]
        if required and not rows:
            raise AppError("Chọn tài khoản bằng ô chọn hoặc chọn dòng trong bảng.")
        return rows

    def select_all(self, enabled):
        self.table.clearSelection()
        self.model.checked = {r["key"] for r in self.model.filtered} if enabled else set()
        self.model.layoutChanged.emit()

    def select_page(self):
        self.model.checked.update(r["key"] for r in self.model.rows)
        self.model.layoutChanged.emit()

    def error(self, message):
        self.store.record_error(None, "app", message)
        QMessageBox.warning(self, "auto_TikTok", message)

    def async_task(self, fn, result=None, mutate=False, error_handler=None):
        if self.busy or self.deletion_busy or (mutate and self.engine and self.engine.running):
            self.error("Đang có thao tác. Đợi hoàn tất hoặc dừng lượt chạy trước.")
            return
        task = Task(fn)
        self.tasks.add(task)
        self.busy = True
        self.update_loading_ui()
        self.statusBar().showMessage("Đang xử lý...")
        task.signals.error.connect(error_handler or self.error)
        if result:
            task.signals.result.connect(result)
        def done():
            self.tasks.discard(task)
            self.busy = False
            self.update_loading_ui()
            self.refresh()
            self.statusBar().showMessage("Thao tác đã kết thúc. Xem kết quả trên bảng.")
        task.signals.finished.connect(done)
        QThreadPool.globalInstance().start(task)

    def update_loading_ui(self):
        running = bool(self.engine and self.engine.running)
        blocking = self.busy or self.deletion_busy or self.update_pending or self.installing_update
        active = blocking or running
        self.loading_label.setText("Đang xóa profile…" if self.deletion_busy else
            "Đang cập nhật…" if self.update_pending or self.installing_update else
            "Đang xử lý…" if self.busy else "Đang chạy…")
        self.loading_indicator.setVisible(active)
        self.centralWidget().setEnabled(not blocking)
        self.centralWidget().setCursor(Qt.WaitCursor if blocking else Qt.ArrowCursor)
        self.loading_stop.setVisible(blocking and running and not self.installing_update)
        if self.deletion_busy:
            self.render_deletion_progress()

    def render_deletion_progress(self):
        if not self.deletion_has_profiles:
            text = "Đang dọn video đã đăng…"
        elif self.deletion_progress:
            value = self.deletion_progress
            if value["phase"] == "cleanup":
                text = f"Đã xử lý {value['current']}/{value['total']} profile; đang dọn video đã đăng…"
                self.loading_label.setText(text)
                self.loading_label.setToolTip(text)
                return
            phases = {"checking": "Đang đối chiếu profile", "deleting": "Đang xóa profile",
                      "deleted": "Đã xóa profile", "absent": "Profile không còn trên GPM",
                      "waiting": "Chưa hoàn tất, chờ thử lại"}
            text = f"{phases.get(value['phase'], 'Đang xử lý')} {value['current']}/{value['total']} — {value['name']}"
        else:
            text = "Đang đối chiếu danh sách profile…"
        self.loading_label.setText(text)
        self.loading_label.setToolTip(text)

    def deletion_update(self, value):
        self.deletion_progress = value
        if self.deletion_busy:
            self.render_deletion_progress()

    def import_accounts(self):
        if self.busy or self.update_pending or (self.engine and self.engine.running):
            return self.error("Dừng lượt chạy trước khi nhập tài khoản.")
        dialog = QDialog(self)
        dialog.setWindowTitle("Nhập tài khoản")
        dialog.resize(730, 430)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("Mỗi dòng: id|mail|mk (1MailAPI) hoặc id|mail|mkmail|mk (Hotmail / Mail.tm)\n1MailAPI dùng cho @1mailapi.com, @hncmail.com, @hncmail.shop và Hotmail; các domain còn lại tự dùng Mail.tm.", "subtitle"))
        text = QPlainTextEdit()
        layout.addWidget(text)
        actions = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        if dialog.exec() == QDialog.Accepted:
            try:
                parsed = []
                for number, line in enumerate(text.toPlainText().splitlines(), 1):
                    if line.strip():
                        try:
                            parsed.append(parse_account(line))
                        except AppError as exc:
                            raise AppError(f"Dòng {number}: {exc}") from None
                if not parsed:
                    raise AppError("Chưa có tài khoản để nhập.")
                settings = self.collect_settings()
                self.async_task(lambda: Profiles(self.store, settings).import_and_create(parsed), mutate=True)
            except AppError as exc:
                self.error(str(exc))
        text.clear()

    def check_gpm(self):
        if not self.save_settings(quiet=True):
            return
        settings = dict(self.settings)
        def check():
            gpm = GPM(settings)
            gpm.ready()
            return gpm.detect()
        self.async_task(check, lambda mode: QMessageBox.information(self, "Kết nối GPM", "Đã kết nối " + ("GPM Global v1" if mode == "global" else "GPM v3")))

    def sync_profiles(self):
        if not self.save_settings(quiet=True):
            return
        settings = dict(self.settings)
        def sync():
            gpm = GPM(settings)
            gpm.ready()
            return gpm.profiles()
        def done(profiles):
            self.gpm_profiles = profiles
            self.profile_list.setPlainText("\n".join(f"{p.get('name') or p.get('profile_name') or p['id']}  |  {p['id']}" for p in profiles) or "GPM chưa có profile.")
            by_id = {p["id"]: p for p in profiles}
            for account in self.store.accounts():
                if account["profile_id"] in by_id:
                    p = by_id[account["profile_id"]]
                    self.store.update(account["key"], profile_name=p.get("name") or p.get("profile_name") or p["id"])
        self.async_task(sync, done)

    def sync_gpm(self):
        if self.busy or self.deletion_busy or self.update_pending or (self.engine and self.engine.running):
            return self.error("Đợi thao tác hoàn tất và dừng lượt chạy trước khi đồng bộ GPM.")
        if not self.save_settings(quiet=True):
            return
        settings = dict(self.settings)
        def done(result):
            added = 0
            new = result["new"]
            if new and QMessageBox.question(self, "Đồng bộ GPM",
                    f"GPM có {len(new)} profile chưa có tài khoản trong app. Thêm vào danh sách?\n"
                    "Các dòng này chưa có email/mật khẩu; nhập lại tài khoản cùng ID để bổ sung.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                added = self.store.add_gpm_accounts(new)
            self.refresh()
            text = f"Gắn lại {result['linked']}, cập nhật tên {result['updated']}, thêm mới {added} profile."
            if result["unmatched"]:
                text += (f"\n{len(result['unmatched'])} tài khoản không tìm thấy profile trùng tên trong GPM máy này: "
                         + ", ".join(result["unmatched"][:10]) + ("…" if len(result["unmatched"]) > 10 else ""))
            QMessageBox.information(self, "Kết quả đồng bộ GPM", text)
        self.async_task(lambda: Profiles(self.store, settings).sync_from_gpm(), done)

    def ensure_idle(self, accounts):
        if self.busy or self.update_pending or (self.engine and self.engine.running):
            raise AppError("Dừng lượt chạy/đợi thao tác trước khi thay đổi profile.")
        locked = {r["resource"] for r in self.store.leases()}
        if any(self.store.conflict_resources(resources_for(a)) & locked for a in accounts if a["profile_id"]):
            raise AppError("Profile/proxy đang được giữ. Nếu đã đóng hết Chrome, bấm Gỡ khóa cũ ở trang Tài khoản rồi thử lại.")

    def unlock_old_leases(self):
        if self.busy or self.deletion_busy or self.update_pending or (self.engine and self.engine.running):
            return self.error("Đợi thao tác hoàn tất và dừng lượt chạy trước khi gỡ khóa cũ.")
        if not self.store.leases():
            self.refresh()
            self.statusBar().showMessage("Không còn khóa profile/proxy nào.")
            return
        if QMessageBox.question(self, "Gỡ khóa profile/proxy cũ",
                "Anh đã đóng các profile và muốn gỡ khóa cũ để thao tác lại?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        if self.busy or self.deletion_busy or self.update_pending or (self.engine and self.engine.running):
            return self.error("Lượt chạy hoặc thao tác mới đã bắt đầu; chưa gỡ khóa.")
        settings = self.collect_settings()
        def done(value):
            QMessageBox.information(self, "Kết quả gỡ khóa cũ",
                f"Đã gỡ {value['released']} phiên khóa cũ; còn {value['kept']} phiên đang mở hoặc vừa thay đổi.")
        self.async_task(lambda: Profiles(self.store, settings).reconcile_leases(
            confirmed_closed=True, engine_idle=True), done)

    def bind_profile(self):
        try:
            accounts = self.selected()
            self.ensure_idle(accounts)
            if len(accounts) != 1:
                raise AppError("Chọn một tài khoản để gắn profile có sẵn.")
            if not self.gpm_profiles:
                self.sync_profiles()
                raise AppError("Đang đọc danh sách GPM. Sau khi đồng bộ xong, bấm Gắn profile lại.")
            names = [f"{p.get('name') or p.get('profile_name') or p['id']} | {p['id']}" for p in self.gpm_profiles]
            item, ok = QInputDialog.getItem(self, "Gắn profile", "Profile GPM", names, 0, False)
            if ok:
                p = self.gpm_profiles[names.index(item)]
                self.store.update(accounts[0]["key"], profile_id=p["id"], profile_name=p.get("name") or p.get("profile_name") or p["id"])
                self.refresh()
        except AppError as exc:
            self.error(str(exc))

    def create_profiles(self):
        try:
            accounts = self.selected()
            self.ensure_idle(accounts)
            if any(a["profile_id"] for a in accounts):
                raise AppError("Chỉ chọn tài khoản chưa có profile để tạo mới.")
            if not self.save_settings(quiet=True):
                return
            settings = dict(self.settings)
            def create():
                gpm = GPM(settings)
                gpm.ready()
                for a in accounts:
                    p = gpm.create(a["account_id"], a["proxy"])
                    self.store.update(a["key"], profile_id=p["id"], profile_name=a["account_id"], status="Đã tạo profile")
            self.async_task(create, mutate=True)
        except AppError as exc:
            self.error(str(exc))

    def rename_profile(self):
        try:
            accounts = self.selected()
            self.ensure_idle(accounts)
            if len(accounts) != 1 or not accounts[0]["profile_id"]:
                raise AppError("Chọn một tài khoản đã gắn profile.")
            name, ok = QInputDialog.getText(self, "Đổi tên profile", "Tên mới", text=accounts[0]["profile_name"])
            if ok and name.strip():
                account = accounts[0]
                settings = self.collect_settings()
                def rename():
                    GPM(settings).update(account["profile_id"], name=name.strip())
                    self.store.update(account["key"], profile_name=name.strip())
                self.async_task(rename, mutate=True)
        except AppError as exc:
            self.error(str(exc))

    def delete_profile(self, accounts=None):
        try:
            accounts = accounts if accounts is not None else self.selected()
            if not accounts:
                return
            if QMessageBox.question(self, "Chuyển vào thùng rác", f"Chuyển {len(accounts)} tài khoản đã chọn vào thùng rác? Profile GPM được giữ để khôi phục.",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            if self.engine:
                self.engine.cancel_accounts({a["key"] for a in accounts})
            count = self.store.move_to_trash([a["key"] for a in accounts])
            self.refresh()
            self.refresh_trash()
            self.statusBar().showMessage(f"Đã chuyển {count} tài khoản vào thùng rác.")
            self.close_trashed(accounts)
        except AppError as exc:
            self.error(str(exc))

    def close_trashed(self, accounts):
        if not any(a["profile_id"] and self.store.session(a["profile_id"]) for a in accounts):
            return
        settings = dict(self.settings)
        task = Task(lambda: Profiles(self.store, settings).close_trashed(accounts))
        self.tasks.add(task)
        task.signals.finished.connect(lambda: (self.tasks.discard(task), self.refresh()))
        QThreadPool.globalInstance().start(task)

    def flush_profile_deletions(self):
        if self.closing or self.deletion_busy or self.busy or self.update_pending or self.installing_update:
            return
        requests = self.store.profile_deletion_requests()
        if not requests and not self.store.pending_cleanup():
            return
        self.deletion_has_profiles = bool(requests)
        self.deletion_progress = {"current": 0, "total": len(requests), "completed": 0,
                                  "phase": "checking", "name": "Đọc danh sách GPM"} if requests else None
        self.deletion_busy = True
        self.update_loading_ui()
        settings = dict(self.settings)
        busy_accounts = self.engine.active_accounts() if self.engine else set()
        request_ids = [r["id"] for r in requests]
        task = Task(lambda: Profiles(self.store, settings).process_deletions(
            request_ids=request_ids, busy_accounts=busy_accounts, progress=task.signals.progress.emit))
        self.tasks.add(task)
        def result(value):
            progress = self.deletion_progress
            counts = f"{progress['current']}/{progress['total']}" if progress else "0/0"
            if self.deletion_has_profiles:
                self.statusBar().showMessage(f"Đã xử lý {counts}; hoàn tất {value['done']} yêu cầu, còn {value['pending']} chờ thử lại.")
                return
            if value["pending"]:
                self.statusBar().showMessage("Tài khoản đã xóa. Còn profile GPM đang dọn nền; app sẽ tự tiếp tục khi kết nối sẵn sàng.")
            elif value["done"]:
                self.statusBar().showMessage("Đã xóa xong tài khoản và profile tương ứng trên GPM.")
        def finished():
            self.deletion_busy = False
            self.deletion_progress = None
            self.deletion_has_profiles = False
            self.update_loading_ui()
            self.tasks.discard(task)
        task.signals.result.connect(result)
        task.signals.progress.connect(self.deletion_update)
        task.signals.error.connect(self.error)
        task.signals.finished.connect(finished)
        QThreadPool.globalInstance().start(task)

    def import_proxies(self):
        text, ok = QInputDialog.getMultiLineText(self, "Nhập proxy", "Mỗi dòng: IP:Port:tk:mk|link xoay")
        if ok:
            try:
                specs = [parse_proxy(line) for line in text.splitlines() if line.strip()]
                if not specs:
                    raise AppError("Danh sách proxy trống.")
                self.store.add_proxies(specs)
                self.refresh()
            except AppError as exc:
                self.error(str(exc))

    def assign_proxies(self):
        try:
            accounts = self.selected()
            self.ensure_idle(accounts)
            specs = self.store.proxies()
            if not specs:
                raise AppError("Nhập proxy vào kho trước.")
            choices = ["Gán lần lượt toàn bộ kho"] + [p.display_name for p in specs]
            choice, ok = QInputDialog.getItem(self, "Chọn proxy", "Áp dụng cho các tài khoản đã chọn", choices, 0, False)
            if not ok:
                return
            if choices.index(choice) > 0:
                specs = [specs[choices.index(choice) - 1]]
            settings = self.collect_settings()
            def assign():
                gpm = GPM(settings)
                for index, a in enumerate(accounts):
                    spec = specs[index % len(specs)]
                    value = spec.raw + ("|" + spec.rotate_url if spec.rotate_url else "")
                    if a["profile_id"]:
                        gpm.update(a["profile_id"], proxy=spec.raw)
                        gpm.verify_proxy(a["profile_id"], spec.raw)
                    self.store.update(a["key"], proxy=value, status="Đã gán proxy")
            self.async_task(assign, mutate=True)
        except AppError as exc:
            self.error(str(exc))

    def close_profiles(self):
        try:
            accounts = [a for a in self.selected() if a["profile_id"]]
            if self.engine and self.engine.running:
                raise AppError("Dừng lượt chạy trước khi đóng profile.")
            settings = self.collect_settings()
            def close():
                service = Profiles(self.store, settings)
                for account in accounts:
                    service.close(account)
            self.async_task(close, mutate=True)
        except AppError as exc:
            self.error(str(exc))

    def start_selected(self):
        mode = self.run_mode.currentData()
        if not mode:
            QMessageBox.warning(self, "Chọn quy trình", "Vui lòng chọn quy trình chạy trước.")
            self.run_mode.setFocus()
            return
        self.start(mode, video_only=mode == "upload", photo_only=mode == "upload_photo")

    def start(self, mode, accounts=None, *, video_only=False, photo_only=False):
        try:
            if self.busy or self.update_pending or (self.engine and self.engine.running):
                raise AppError("Đang có tác vụ, đợi hoàn tất trước khi chạy lượt mới.")
            accounts = accounts if accounts is not None else self.selected()
            if not self.save_settings(quiet=True):
                return
            if mode in ("full", "interact", "upload", "upload_photo", "deep_nurture", "assigned"):
                for a in accounts:
                    spec = parse_proxy(a["proxy"], allow_empty=True)
                    if not spec.raw or not spec.rotate_url:
                        raise AppError("Tài khoản được chọn còn thiếu proxy/link xoay. Gán proxy đầy đủ trước khi chạy.")
            settings = dict(self.settings)
            if video_only:
                settings["media_kind"] = "video"
            elif photo_only:
                settings["media_kind"] = "photo"
            def ready():
                return GPM(settings).ready()
            def launch(_):
                self.engine = Engine(self.store, settings, self.bridge.update.emit, self.bridge.finished.emit)
                self.engine.start(accounts, mode)
                self.run_mode.setEnabled(False)
                self.pause_button.setEnabled(True)
                self.stop_button.setEnabled(True)
                self.run_button.setEnabled(False)
                self.statusBar().showMessage("Đang chạy. Profile trùng proxy được xếp lần lượt.")
            self.async_task(ready, launch)
        except AppError as exc:
            self.error(str(exc))

    def task_update(self, key, text):
        self.statusBar().showMessage(text)
        if not self.refresh_timer.isActive():
            self.refresh_timer.start(250)

    def run_finished(self):
        self.run_mode.setCurrentIndex(0)
        self.run_mode.setEnabled(True)
        self.pause_button.setEnabled(False)
        self.pause_button.setText("Tạm dừng")
        self.stop_button.setEnabled(False)
        self.run_button.setEnabled(True)
        self.refresh()
        self.statusBar().showMessage("Lượt chạy kết thúc. Xem kết quả trên bảng tài khoản và lỗi trong Lịch sử.")
        if self.update_pending and self.downloaded_update:
            QTimer.singleShot(100, self.finish_update)

    def pause(self):
        if self.engine:
            if self.engine.control.paused.is_set():
                self.engine.control.paused.clear()
                self.pause_button.setText("Tạm dừng")
            else:
                self.engine.control.paused.set()
                self.pause_button.setText("Tiếp tục")
                self.statusBar().showMessage("Đang tạm dừng tại điểm an toàn; yêu cầu mạng đang gửi sẽ hoàn tất trước.")

    def stop(self):
        if self.engine:
            self.engine.control.stopped.set()
            self.statusBar().showMessage("Đang dừng tại điểm an toàn...")

    def preview_caption(self):
        try:
            from .media import build_caption
            accounts = self.selected(False)
            account = accounts[0] if accounts else {"account_id": "id_mau", "info": {"username": "username_mau"}}
            caption = build_caption(account, [Path("video_mau.mp4")], self.collect_settings())
            QMessageBox.information(self, "Caption xem trước", caption or "(Caption trống)")
        except AppError as exc:
            self.error(str(exc))

    def account_details(self):
        try:
            accounts = self.selected()
            if len(accounts) != 1:
                raise AppError("Chọn một tài khoản để xem chi tiết.")
            from .mail import account_provider
            a = accounts[0]
            spec = parse_proxy(a["proxy"], allow_empty=True)
            provider_labels = {"mailtm": "Mail.tm", "hotmail": "Hotmail (1MailAPI)", "webmail": "Webmail (1MailAPI)"}
            QMessageBox.information(self, "Thông tin tài khoản", "\n".join([
                "ID nhập: " + a["account_id"], "Email đăng nhập: " + a["email"],
                "Nguồn mail: " + provider_labels.get(account_provider(a), a.get("provider", "")),
                "Profile: " + (a["profile_name"] or "Chưa gắn"), "Proxy: " + (spec.display_name if spec.raw else "Chưa gán"),
                "Link xoay: " + ("Đã lưu riêng trong app" if spec.rotate_url else "Chưa có"),
                "Đăng nhập: " + ("Đã đăng nhập" if has_tiktok_id(a) else "Chưa có TikTok ID"),
                "Chế độ TK: " + ("Chưa rõ" if privacy_label(a["info"]) == "—" else privacy_label(a["info"])),
                "Trạng thái: " + a["status"]]))
        except AppError as exc:
            self.error(str(exc))

    def export_accounts(self):
        try:
            accounts = self.selected()
            pattern, ok = QInputDialog.getText(self, "Định dạng xuất", "Trường: tk, mk, mail, mkmail, id, uid, follower, following, tim, profile\nDùng | hoặc ký tự phân cách tùy chọn.", text="tk|mk")
            if not ok:
                return
            fields = re.findall(r"[a-z]+", pattern)
            allowed = {"tk", "mk", "mail", "mkmail", "id", "uid", "follower", "following", "tim", "profile"}
            if not fields or set(fields) - allowed:
                raise AppError("Định dạng có tên trường không hợp lệ.")
            lines = []
            for a in accounts:
                info = a["info"]
                data = dict(tk=a["account_id"], mk=a["password"], mail=a["email"], mkmail=a["mail_password"],
                            id=info.get("username", ""), uid=info.get("user_id", ""), follower=info.get("followers", ""),
                            following=info.get("following", ""), tim=info.get("likes", ""), profile=a["profile_name"])
                lines.append(re.sub(r"[a-z]+", lambda m: str(data[m.group()]), pattern))
            preview = QDialog(self)
            preview.setWindowTitle("Xem trước dữ liệu xuất")
            preview.resize(700, 400)
            layout = QVBoxLayout(preview)
            text = QPlainTextEdit("\n".join(lines[:10]))
            text.setReadOnly(True)
            layout.addWidget(label(f"{len(accounts)} tài khoản. Xem trước tối đa 10 dòng; file chứa các trường anh đã chọn.", "subtitle"))
            layout.addWidget(text)
            controls = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
            controls.accepted.connect(preview.accept)
            controls.rejected.connect(preview.reject)
            layout.addWidget(controls)
            if preview.exec() == QDialog.Accepted:
                path, _ = QFileDialog.getSaveFileName(self, "Lưu dữ liệu", "accounts.txt", "Text (*.txt);;CSV (*.csv)")
                if path:
                    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
                    self.statusBar().showMessage("Đã xuất dữ liệu.")
            text.clear()
        except (AppError, OSError) as exc:
            self.error(str(exc) if isinstance(exc, AppError) else "Không ghi được file xuất.")

    def refresh_history(self):
        rows = self.store.errors()
        ids = [r["id"] for r in rows]
        if ids == self.history_ids:
            return
        selected = self.selected_errors()
        self.history_ids = ids
        self.history_label.setText("500 lỗi gần nhất" if len(ids) == 500 else
                                   f"Lịch sử lỗi ({len(ids)})" if ids else "Chưa ghi nhận lỗi")
        modes = {"upload": "Đăng bài", "upload_photo": "Đăng ảnh", "deep_nurture": "Nuôi chuyên sâu", "login": "Đăng nhập", "interact": "Tương tác", "rotate": "Xoay proxy",
                 "full": "Toàn bộ", "info": "Lấy thông tin", "app": "Ứng dụng",
                 "cleanup": "Dọn video", "delete": "Xóa profile", "close": "Đóng Chrome",
                 "manual": "Thủ công"}
        self.history.clearSelection()
        self.history.setRowCount(len(rows))
        for i, r in enumerate(rows):
            for j, value in enumerate((r["created"], r["account_id"] or "—",
                                       modes.get(r["mode"], r["mode"]), r["message"])):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.history.setItem(i, j, item)
                if r["id"] in selected:
                    item.setSelected(True)
        self.history.resizeRowsToContents()

    def selected_errors(self):
        return {self.history_ids[index.row()] for index in self.history.selectionModel().selectedRows()}

    def delete_history(self, clear_all):
        if not self.history_ids:
            return
        selected = self.selected_errors()
        if not clear_all and not selected:
            self.statusBar().showMessage("Chọn dòng lỗi cần xóa.", 3000)
            return
        cutoff = self.history_ids[0] if clear_all else None
        question = "Xóa tất cả lỗi trong lịch sử?" if clear_all else f"Xóa {len(selected)} lỗi đã chọn?"
        if QMessageBox.question(self, "Xóa lịch sử lỗi", question,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.store.delete_errors(selected, all_through=cutoff)
            self.refresh_history()

    def resolve_media(self):
        try:
            accounts = self.selected()
            self.ensure_idle(accounts)
            keys = {a["key"] for a in accounts}
            claims = [r for r in self.store.media_history() if r["account_key"] in keys and r["state"] == "submitted"]
            jobs = list(dict.fromkeys(r["job_id"] for r in claims))
            if not jobs:
                raise AppError("Các tài khoản đã chọn không có bài chờ xác minh.")
            captions = [next(r["path"] for r in claims if r["job_id"] == job) + " | " + job[:8] for job in jobs]
            selected, ok = QInputDialog.getItem(self, "Chọn bài cần kiểm tra", "Chỉ xử lý sau khi anh đã xem bài trên TikTok", captions, 0, False)
            if not ok:
                return
            dialog = QMessageBox(self)
            dialog.setWindowTitle("Kết quả kiểm tra thủ công")
            dialog.setText("Anh đã kiểm tra kết quả thực tế của bài này trên TikTok?")
            posted = dialog.addButton("Đã đăng thành công", QMessageBox.AcceptRole)
            not_posted = dialog.addButton("Chưa đăng, cho phép chọn lại", QMessageBox.DestructiveRole)
            dialog.addButton("Hủy", QMessageBox.RejectRole)
            dialog.exec()
            if dialog.clickedButton() in (posted, not_posted):
                self.store.resolve_media(jobs[captions.index(selected)], dialog.clickedButton() == posted)
                self.refresh()
                self.refresh_history()
        except AppError as exc:
            self.error(str(exc))

    def closeEvent(self, event):
        if self.installing_update:
            self.closing = True
            self.deletion_timer.stop()
            self.profile_timer.stop()
            event.accept()
            return
        if self.update_pending:
            self.error("Đang chuẩn bị cập nhật. Đợi quá trình lưu tiến độ hoàn tất.")
            event.ignore()
            return
        if self.busy or (self.engine and self.engine.running):
            self.error("Đang có tác vụ. Bấm Dừng và đợi hoàn tất trước khi đóng app.")
            event.ignore()
            return
        self.profile_timer.stop()
        self.deletion_timer.stop()
        if self.monitor_busy or self.deletion_busy:
            event.ignore()
            QTimer.singleShot(200, self.close)
            return
        if not self.save_settings(quiet=True):
            self.profile_timer.start(3000)
            self.deletion_timer.start(5000)
            event.ignore()
            return
        self.closing = True
        event.accept()

    def menu_accounts(self, keys):
        return [a for a in self.store.accounts() if a["key"] in keys]

    def account_menu(self, position):
        index = self.table.indexAt(position)
        if not index.isValid():
            return
        clicked = self.model.rows[index.row()]["key"]
        selected = {self.model.rows[i.row()]["key"] for i in self.table.selectionModel().selectedRows()}
        if clicked in self.model.checked:
            keys = set(self.model.checked)
        elif clicked in selected:
            keys = selected
        else:
            self.table.selectRow(index.row())
            keys = {clicked}
        menu = QMenu(self)
        self.last_context_menu = menu
        group_keys = set(self.model.checked) or keys
        groups = menu.addMenu(f"Gom nhóm ({len(group_keys)})")
        groups.addAction("Tạo nhóm mới…", lambda: self.edit_group(keys=group_keys))
        groups.addAction("Bỏ khỏi nhóm", lambda: self.assign_group(group_keys, 0))
        groups.addSeparator()
        for group_id, name in self.model.groups.items():
            groups.addAction(name.replace("&", "&&"), lambda checked=False, g=group_id: self.assign_group(group_keys, g))
        menu.addAction("Thêm / đổi proxy", lambda: self.edit_proxy(self.menu_accounts(keys)))
        menu.addAction("Khôi phục liên kết profile", lambda: self.recover_profiles(self.menu_accounts(keys)))
        menu.addAction("Tạo profile còn thiếu", lambda: self.create_missing_profiles(self.menu_accounts(keys)))
        menu.addAction("Chuyển vào thùng rác", lambda: self.delete_profile(self.menu_accounts(keys)))
        task_keys = set(self.model.checked) or keys
        workflows = menu.addMenu(f"Chạy ngay ({len(task_keys)} tài khoản)")
        targets = self.menu_accounts(task_keys)
        for mode, title in WORKFLOWS.items():
            action = workflows.addAction(title)
            action.setCheckable(True)
            action.setChecked(all(a.get("workflow", "full") == mode for a in targets))
            action.triggered.connect(lambda checked=False, m=mode: self.set_workflow(task_keys, m))
        menu.addSeparator()
        menu.addAction("Mở profile", lambda: self.open_accounts(self.menu_accounts(keys)))
        menu.addAction("Lấy thông tin", lambda: self.start("info", self.menu_accounts(task_keys)))
        menu.addAction("Đăng nhập tự động", lambda: self.start("login", self.menu_accounts(task_keys)))
        menu.exec(self.table.viewport().mapToGlobal(position))

    def create_missing_profiles(self, accounts):
        try:
            self.ensure_idle(accounts)
            settings = self.collect_settings()
            pending = [a for a in accounts if not a["profile_id"] and self.store.creation_attempt(a["key"])]
            if pending:
                if QMessageBox.question(self, "Đối chiếu và thử tạo lại", "Có lần tạo profile chưa rõ kết quả. Đối chiếu GPM trước khi thử lại?\nProfile đã tìm thấy sẽ được gắn lại; chỉ tạo mới khi không thấy profile trùng tên. Nếu vẫn có request đang xử lý trong GPM, hãy đợi hoàn tất trước.",
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
                self.async_task(lambda: Profiles(self.store, settings).retry_missing_profiles(accounts, confirmed=True), mutate=True)
            else:
                self.async_task(lambda: Profiles(self.store, settings).ensure_profiles(accounts), mutate=True)
        except AppError as exc:
            self.error(str(exc))

    def recover_profiles(self, accounts):
        try:
            self.ensure_idle(accounts)
            settings = self.collect_settings()
            def proposed(results):
                links, missing = [], []
                for account, candidates in results:
                    if not candidates:
                        missing.append(account["account_id"])
                        continue
                    labels = [p["name"] + " | " + p["id"] for p in candidates]
                    if len(candidates) > 1:
                        item, ok = QInputDialog.getItem(self, "Chọn profile cần khôi phục", account["account_id"], labels, 0, False)
                        if not ok:
                            continue
                        profile = candidates[labels.index(item)]
                    else:
                        profile = candidates[0]
                    links.append((account, profile))
                if links:
                    preview = "\n".join(a["account_id"] + " → " + p["id"] for a, p in links)
                    if QMessageBox.question(self, "Khôi phục liên kết", "Gắn lại các profile đã có trên GPM? Không tạo profile mới.\n\n" + preview,
                                            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                        for account, profile in links:
                            self.store.link_created_profile(account["key"], profile["id"], profile["name"])
                if missing:
                    QMessageBox.information(self, "Chưa tìm thấy profile", "Local API hiện tại không có profile trùng tên:\n" + "\n".join(missing) + "\nKiểm tra đúng phiên GPM/cổng API. App không tạo thêm và không xóa dữ liệu.")
            self.async_task(lambda: Profiles(self.store, settings).recovery_candidates(accounts), proposed)
        except AppError as exc:
            self.error(str(exc))

    def set_workflow(self, keys, mode):
        try:
            accounts = self.menu_accounts(keys)
            if self.busy or self.update_pending or self.deletion_busy or (self.engine and self.engine.running):
                raise AppError("Đợi lượt hiện tại kết thúc trước khi chạy tác vụ mới.")
            if not accounts:
                return
            self.store.set_workflows(keys, mode)
            for account in accounts:
                account["workflow"] = mode
            self.refresh()
            self.start(mode, accounts)
        except AppError as exc:
            self.error(str(exc))

    def edit_proxy(self, accounts):
        try:
            self.ensure_idle(accounts)
            text, ok = QInputDialog.getMultiLineText(self, "Thêm / đổi proxy",
                "Mỗi dòng IP:Port:tk:mk|link xoay. Một dòng áp dụng chung; nhiều dòng gán lần lượt cho tài khoản đã chọn.")
            if not ok:
                return
            specs = [parse_proxy(line) for line in text.splitlines() if line.strip()]
            if not specs:
                raise AppError("Danh sách proxy trống.")
            settings = self.collect_settings()
            def apply():
                service = Profiles(self.store, settings)
                for i, account in enumerate(accounts):
                    spec = specs[i % len(specs)]
                    service.proxy(account, spec.raw + ("|" + spec.rotate_url if spec.rotate_url else ""))
            self.async_task(apply, mutate=True)
        except AppError as exc:
            self.error(str(exc))

    def toggle_profile(self, key):
        account = self.store.account(key)
        if not account:
            return
        if account["profile_id"] in self.model.open_profiles:
            settings = self.collect_settings()
            self.async_task(lambda: Profiles(self.store, settings).close(account))
        else:
            self.open_accounts([account])

    def open_accounts(self, accounts):
        if self.update_pending:
            return
        settings = self.collect_settings()
        def apply():
            service = Profiles(self.store, settings)
            existing = {s["profile_id"] for s in self.store.sessions()}
            pending = [a for a in accounts if a["profile_id"] not in existing]
            count = len(existing) + len(pending)
            for i, account in enumerate(pending, len(existing)):
                if not self.store.session(account["profile_id"]):
                    service.open(account, placement(i, count))
        self.async_task(apply)

    def arrange_profiles(self, force=False):
        if self.installing_update or self.closing:
            return
        sessions = self.store.sessions()
        moved = self.window_layout.arrange(sessions, force)
        if force:
            self.statusBar().showMessage(f"Đã xếp {moved}/{len(sessions)} cửa sổ Chrome trên màn hình chính.", 4000)

    def monitor_profiles(self):
        sessions = self.store.sessions()
        # Proxy-only leftovers have no browser to monitor and used to survive forever.
        if not self.busy and not self.deletion_busy and not self.update_pending and not (self.engine and self.engine.running):
            changed = False
            for snapshot in self.store.lease_snapshots():
                if not snapshot["active"] and not any(r.startswith("profile:") for r in snapshot["resources"]):
                    changed = self.store.release_idle_lease(snapshot) or changed
            if changed:
                self.refresh()
        if self.monitor_busy or not sessions or self.installing_update or self.update_pending:
            return
        self.monitor_busy = True
        settings = dict(self.settings)
        def check():
            def one(session):
                process = json.loads(session["process"]) if session.get("process") else None
                client = GPM(settings)
                return session, client.cdp_state(session["cdp"], process) if process else client.cdp_state(session["cdp"])
            with ThreadPoolExecutor(max_workers=8) as pool:
                return list(pool.map(one, sessions))
        task = Task(check)
        self.tasks.add(task)
        def result(values):
            changed = False
            for session, state in values:
                identity = (session["profile_id"], session["cdp"])
                if state == "closed" and time.time() - session.get("opened", 0) >= 10:
                    self.closed_observations[identity] = self.closed_observations.get(identity, 0) + 1
                else:
                    self.closed_observations.pop(identity, None)
                if self.closed_observations.get(identity, 0) >= 2:
                    changed = self.store.externally_closed(session["profile_id"], session["cdp"]) or changed
            if changed:
                self.refresh()
        def finished():
            self.monitor_busy = False
            self.tasks.discard(task)
        task.signals.result.connect(result)
        task.signals.finished.connect(finished)
        QThreadPool.globalInstance().start(task)

    def check_updates(self, checked=False, silent=False):
        if self.busy or self.update_pending:
            return
        if silent and not self.settings["auto_check_updates"]:
            return
        try:
            settings = self.collect_settings()
            if not settings["github_repo"]:
                if not silent:
                    self.error("Chưa cấu hình repository GitHub. Nhập ten-tai-khoan/auto_TikTok trong Cài đặt.")
                return
            self.update_status.setText("Đang kiểm tra GitHub...")
            def result(release):
                self.available_release = release
                self.update_button.setEnabled(bool(release))
                if release:
                    self.update_status.setText("Có bản cập nhật " + release.version)
                    if QMessageBox.question(self, "Có bản cập nhật mới", f"auto_TikTok {release.version} đã có. Tải và cập nhật ngay?\nTiến trình đang chạy sẽ được lưu và tiếp tục sau cập nhật.",
                                            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                        QTimer.singleShot(100, self.install_update)
                else:
                    self.update_status.setText("Anh đang dùng phiên bản mới nhất: " + __version__)
            self.async_task(lambda: GitHubUpdates(settings["github_repo"], settings["github_token"]).latest(), result,
                            error_handler=lambda message: self.update_status.setText(message) if silent else self.error(message))
        except AppError as exc:
            if not silent:
                self.error(str(exc))

    def install_update(self):
        if not self.available_release or self.busy or self.update_pending:
            return
        if not getattr(sys, "frozen", False):
            return self.error("Cập nhật tự động dành cho bản EXE; bản mã nguồn dùng Git để cập nhật.")
        if not self.save_settings(quiet=True):
            return
        release = self.available_release
        settings = dict(self.settings)
        target = Path(tempfile.mkdtemp(prefix="auto_TikTok_download_")) / release.asset["name"]
        self.update_status.setText("Đang tải gói cập nhật; tác vụ hiện tại vẫn tiếp tục...")
        def downloaded(path):
            self.downloaded_update = (path, release)
            self.update_pending = True
            self.update_button.setEnabled(False)
            self.update_status.setText("Đã xác minh SHA-256. Đang lưu tiến độ và chờ bước hiện tại hoàn tất...")
            if self.engine and self.engine.running:
                self.engine.prepare_update()
            else:
                QTimer.singleShot(100, self.finish_update)
        self.async_task(lambda: GitHubUpdates(settings["github_repo"], settings["github_token"]).download(release, target), downloaded)

    def finish_update(self):
        if not self.downloaded_update or self.busy or self.monitor_busy or self.deletion_busy:
            QTimer.singleShot(200, self.finish_update)
            return
        if self.engine and self.engine.running:
            QTimer.singleShot(200, self.finish_update)
            return
        path, release = self.downloaded_update
        run_id = self.engine.run_id if self.engine and self.engine.control.update_requested.is_set() else ""
        try:
            update_id = self.store.create_update(release.version, run_id)
            helper, plan_file, plan = prepare_installer(path, release.checksum, release.version, self.store.path.parent, update_id)
            launch_installer(helper, plan_file)
            self.installing_update = True
            self.close()
        except (AppError, OSError) as exc:
            self.update_pending = False
            self.update_loading_ui()
            self.error(str(exc) if isinstance(exc, AppError) else "Không khởi động được bộ cập nhật. Bản hiện tại được giữ nguyên.")
            if run_id:
                self.resume_run(run_id)

    def resume_run(self, run_id):
        if self.busy or self.deletion_busy:
            QTimer.singleShot(200, lambda: self.resume_run(run_id))
            return
        try:
            self.engine = Engine(self.store, self.settings, self.bridge.update.emit, self.bridge.finished.emit)
            self.engine.resume(run_id)
            self.run_mode.setEnabled(False)
            self.run_button.setEnabled(False)
            self.stop_button.setEnabled(True)
            self.pause_button.setEnabled(True)
            self.update_loading_ui()
            self.pause_button.setText("Tiếp tục" if self.engine.control.paused.is_set() else "Tạm dừng")
            self.statusBar().showMessage("Đã khôi phục lượt chạy sau cập nhật")
        except AppError as exc:
            self.error(str(exc))

    def resume_after_update(self, update_id, nonce):
        request = self.store.update_request(update_id)
        if not request or request["state"] != "prepared":
            return
        directory = self.store.path.parent / "updates" / update_id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "ready.json").write_text(json.dumps({"version": __version__, "nonce": nonce}), encoding="utf-8")
        started = time.monotonic()
        timer = QTimer(self)
        def committed():
            try:
                receipt = json.loads((directory / "committed.json").read_text(encoding="utf-8"))
                if receipt.get("nonce") != nonce or receipt.get("version") != __version__:
                    return
            except (OSError, ValueError):
                if time.monotonic() - started > 60:
                    timer.stop()
                    self.error("Chưa xác nhận hoàn tất cập nhật. Tiến độ đã lưu; chưa tự chạy lại.")
                return
            timer.stop()
            if self.store.consume_update(update_id):
                if request["run_id"]:
                    self.resume_run(request["run_id"])
                self.update_status.setText("Đã khôi phục bản cũ do bản mới không mở được" if receipt.get("rollback") else "Đã cập nhật thành công " + __version__)
        timer.timeout.connect(committed)
        timer.start(300)
