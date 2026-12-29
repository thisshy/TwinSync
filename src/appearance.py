"""TwinSync visual components. All icons are drawn locally for both palettes."""

import json
import os
from functools import lru_cache

from PySide6.QtCore import QByteArray, QLibraryInfo, QPointF, QRectF, QSize, Qt, QTranslator
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProxyStyle,
    QPushButton,
    QStyle,
    QTableWidget,
    QTextEdit,
    QTreeWidget,
    QVBoxLayout,
)

import core as c
from motion import ActionButton, Emblem, enabled
from visuals import Deck

PREFS = c.STATE / "preferences.json"


class Picker(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self.view().setTextElideMode(Qt.ElideMiddle)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#" + tone(4)[0]), 1.5, Qt.SolidLine, Qt.RoundCap))
        x, y = self.width() - 16, self.height() // 2
        p.drawLine(x - 4, y - 2, x, y + 2)
        p.drawLine(x, y + 2, x + 4, y - 2)
        p.end()


def read_prefs():
    try:
        prefs = json.loads(PREFS.read_text(encoding="utf8"))
        if isinstance(prefs, dict):
            return prefs
    except (OSError, ValueError):
        pass
    return {}


def write_prefs(settings):
    tmp = PREFS.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf8")
    os.replace(tmp, PREFS)


SHAPES = {
    "phone": '<rect x="5.5" y="2" width="13" height="20" rx="3"/><path d="M10 5h4m-3 14h2"/>',
    "moon": '<path d="M20.5 14A9 9 0 1 1 10 3.5 7.7 7.7 0 0 0 20.5 14Z"/><path d="M17 3v5m-2.5-2.5h5"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4m11.2 11.2L19 19M5 19l1.4-1.4M17.6 6.4L19 5"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.8"/><path d="m16 16 5 5"/>',
    "manual": '<path d="M3 6h9m6 0h3M3 12h2m6 0h10M3 18h10m6 0h2"/><circle cx="15" cy="6" r="2.5"/><circle cx="8" cy="12" r="2.5"/><circle cx="16" cy="18" r="2.5"/>',
    "terminal": '<rect x="2" y="4" width="20" height="16" rx="4"/><path d="m7 9 3 3-3 3m6 0h4"/>',
    "chat": '<path d="M6 4h12a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3h-8l-6 3v-4a3 3 0 0 1-1-2V7a3 3 0 0 1 3-3ZM8 9h8m-8 4h5"/>',
    "calendar": '<rect x="3" y="5" width="18" height="16" rx="3"/><path d="M7 3v4m10-4v4M3 10h18m-13 5h2m4 0h2"/>',
    "video": '<rect x="2" y="4" width="20" height="16" rx="3"/><path d="M10 8l6 4-6 4z" fill="currentColor" stroke="none"/>',
    "desktop": '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M12 17v4m-5 0h10"/>',
    "laptop": '<rect x="4" y="4" width="16" height="13" rx="2"/><path d="M2 20h20"/>',
    "history": '<path d="M3 5v5h5M3.5 10a9 9 0 1 1 1.5 7M12 7v5l3 2"/>',
    "backup": '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v11h14V9m-9 4h4"/>',
    "settings": '<path d="M3 7h3m5 0h10M3 17h10m5 0h3"/><circle cx="8.5" cy="7" r="2.5"/><circle cx="15.5" cy="17" r="2.5"/>',
    "folder": '<path d="M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
    "scan": '<path d="M21 4v6h-6M3 20v-6h6M20 10a8 8 0 0 0-15-2m-1 6a8 8 0 0 0 15 2"/>',
    "sync": '<path d="M3 7h17l-4-4M21 17H4l4 4"/>',
    "file": '<path d="M5 3h9l5 5v13H5zM14 3v6h5M9 13h6m-6 4h4"/>',
    "picture": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m3 17 5-5 4 4 3-3 6 6"/><circle cx="15" cy="9" r="1.5"/>',
    "storage": '<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v12c0 4 16 4 16 0V6M4 12c0 4 16 4 16 0"/>',
    "branch": '<circle cx="6" cy="5" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="6" cy="19" r="2.5"/><path d="M6 8v8m12-7c0 5-12 2-12 7"/>',
    "alert": '<path d="M10 4q2-3 4 0l8 14q1 3-2 3H4q-3 0-2-3zM12 9v5m0 3v.2"/>',
    "check": '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
    "forward": '<path d="M4 12h16m-6-6 6 6-6 6"/>',
    "back": '<path d="M20 12H4m6-6-6 6 6 6"/>',
    "grid": '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    "next": '<path d="m9 6 6 6-6 6"/>',
    "dot": '<circle cx="12" cy="12" r="5" fill="currentColor" stroke="none"/>',
}


@lru_cache(maxsize=150)
def icon(name, color="#087e70", px=20):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" color="{color}" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">{SHAPES[name]}</svg>'
    pix = QPixmap(px * 2, px * 2)
    pix.fill(Qt.transparent)
    paint = QPainter(pix)
    QSvgRenderer(QByteArray(svg.encode())).render(paint)
    paint.end()
    pix.setDevicePixelRatio(2)
    return QIcon(pix)


def tone(i=0):
    if QApplication.instance().property("twDark"):
        return [
            ("62ddc4", "183d39"),
            ("87bcff", "1c354e"),
            ("c1a9ff", "372d51"),
            ("ffbf78", "493626"),
            ("b4c7d8", "25384a"),
            ("ff989c", "462833"),
        ][i]
    return [
        ("007869", "e0f6ef"),
        ("2468c2", "e6f0ff"),
        ("7050c6", "efeaff"),
        ("98450c", "fff0dc"),
        ("506879", "eef3f8"),
        ("bc323e", "ffedf0"),
    ][i]


def mark(name, i=0, box=34, px=19):
    lab = Emblem() if box >= 34 else QLabel()
    lab.setAlignment(Qt.AlignCenter)
    lab.setFixedSize(box, box)
    lab.setProperty("art", f"{name} {i} {box} {px}")
    paint_mark(lab)
    return lab


def paint_mark(lab):
    name, i, box, px = lab.property("art").split()
    fg, bg = tone(int(i))
    lab.setPixmap(
        icon(name, "#" + fg, int(px)).pixmap(QSize(int(px), int(px)), lab.devicePixelRatioF())
    )
    lab.setStyleSheet(f"background:#{bg};border-radius:{int(box) // 3}px;")


def button(text, name="", style=""):
    b = ActionButton(text)
    b.setObjectName(style)
    b.setCursor(Qt.PointingHandCursor)
    if name:
        b.setProperty("symbol", name)
    return b


def label(text="", style=""):
    widget = QLabel(text)
    widget.setObjectName(style)
    widget.setTextFormat(Qt.PlainText)
    if style in ("pill", "route"):
        widget.setFixedHeight(24)
        widget.setAlignment(Qt.AlignCenter)
    return widget


def panel(name="panel", pad=18, gap=8, vertical=True):
    w = Deck() if name == "card" else QFrame()
    w.setObjectName(name)
    layout = (QVBoxLayout if vertical else QHBoxLayout)(w)
    layout.setContentsMargins(pad, pad, pad, pad + (4 if name == "card" else 0))
    layout.setSpacing(gap)
    return w, layout


class TwinStyle(QProxyStyle):
    """Keep check marks readable even if Windows and the app use opposite themes."""

    def drawPrimitive(self, element, option, painter, widget=None):
        if element not in (QStyle.PE_IndicatorCheckBox, QStyle.PE_IndicatorItemViewItemCheck):
            return super().drawPrimitive(element, option, painter, widget)
        checked = bool(option.state & QStyle.State_On)
        mixed = bool(option.state & QStyle.State_NoChange)
        dark = QApplication.instance().property("twDark")
        active = checked or mixed
        edge = QColor("#00796a" if active else "#8394a5" if dark else "#8fa4b7")
        painter.save()
        if not option.state & QStyle.State_Enabled:
            painter.setOpacity(0.46)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect)
        box = QRectF(0, 0, 14, 14)
        box.moveCenter(r.center())
        painter.translate(box.topLeft())
        painter.setPen(QPen(edge, 1.2))
        painter.setBrush(edge if active else QColor("#1a2734" if dark else "#ffffff"))
        painter.drawRoundedRect(QRectF(0.6, 0.6, 12.8, 12.8), 3, 3)
        if active:
            pen = QPen(QColor("#ffffff"), 1.8)
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            if mixed:
                painter.drawLine(QPointF(3.5, 7), QPointF(10.5, 7))
            else:
                painter.drawLine(QPointF(3.3, 7.1), QPointF(6, 9.7))
                painter.drawLine(QPointF(6, 9.7), QPointF(10.8, 4.4))
        painter.restore()


def set_details(box, text):
    box.setDetailedText(text)
    # The native default is only a few lines high, with a very narrow path column.
    info = box.findChild(QLabel, "qt_msgbox_informativelabel")
    if info:
        info.setMinimumWidth(440)
    editor = box.findChild(QTextEdit)
    if editor:
        editor.setFixedHeight(196)


def section(title, symbol, color=0):
    row = QHBoxLayout()
    row.setSpacing(10)
    row.addWidget(mark(symbol, color, 36, 20))
    row.addWidget(label(title, "h"))
    row.addStretch()
    return row


class EmptyState(QLabel):
    """A non-interactive prompt in a list viewport, outside its data model."""

    def __init__(self, view, text, symbol="folder"):
        super().__init__(text)
        self.setObjectName("sub")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(True)
        self.setMinimumSize(0, 0)
        self.setTextFormat(Qt.PlainText)
        content = QVBoxLayout(view.viewport())
        content.setSpacing(10)
        content.addStretch()
        self.art = mark(symbol, 4, 44, 23)
        self.art.setAttribute(Qt.WA_TransparentForMouseEvents)
        content.addWidget(self.art, 0, Qt.AlignHCenter)
        content.addWidget(self)
        content.addStretch()
        self.hide()

    def setVisible(self, on):
        self.art.setVisible(on)
        super().setVisible(on)


def apply_theme(win, dark):
    app = QApplication.instance()
    changed = app.property("twDark") != dark
    app.setProperty("twDark", dark)
    app.setProperty("reduceMotion", bool(getattr(win, "prefs", {}).get("reduce_motion", False)))
    if not app.property("twStyle"):
        translator = QTranslator(app)
        if translator.load("qtbase_zh_CN", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
            app.installTranslator(translator)
        app.setStyle(TwinStyle("Fusion"))
        app.setProperty("twStyle", True)
    bg, paper, ink, muted, line, alt, tag, accent, hover, sel, weak = (
        (
            "#101923",
            "#192632",
            "#edf4fb",
            "#a4b6c7",
            "#2c3c4b",
            "#1d2b37",
            "#233448",
            "#68d8c0",
            "#213b40",
            "#214d4c",
            "#8394a5",
        )
        if dark
        else (
            "#f4f8fb",
            "#ffffff",
            "#162e41",
            "#566e82",
            "#dfe8ee",
            "#f6f9fc",
            "#eaf0f5",
            "#007668",
            "#edf8f6",
            "#d9f3ed",
            "#899bac",
        )
    )
    # Qt creates some viewports lazily (including QMessageBox details).
    # Supply a complete foreground/background pair regardless of the Windows theme.
    palette = app.palette()
    for role, color in (
        (QPalette.Base, paper),
        (QPalette.AlternateBase, alt),
        (QPalette.Text, ink),
        (QPalette.Window, bg),
        (QPalette.WindowText, ink),
        (QPalette.PlaceholderText, muted),
        (QPalette.Button, paper),
        (QPalette.ButtonText, ink),
        (QPalette.Highlight, sel),
        (QPalette.HighlightedText, ink),
        (QPalette.ToolTipBase, paper),
        (QPalette.ToolTipText, ink),
    ):
        palette.setColor(role, QColor(color))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(weak))
    app.setPalette(palette)
    if changed or not app.styleSheet():
        app.setStyleSheet(f"""
    QWidget{{color:{ink};font:10pt 'Microsoft YaHei UI'}}
    QMainWindow,QDialog,QMessageBox,QWidget#canvas{{background:{bg}}}
    QFrame#panel,QFrame#toolbar{{background:{paper};border:1px solid {line};border-radius:14px}}
    QFrame#stripe{{background:{alt};border-radius:10px}}
    QLabel{{background:transparent;border:none}}
    QLabel#brand{{font:700 18pt 'Segoe UI';letter-spacing:-1px}}
    QLabel#island{{font-weight:600;font-size:9pt}}
    QLabel#route{{color:{accent};background:{hover};border-radius:10px;padding:4px 9px;font-size:9pt;font-weight:600}}
    QLabel#num{{font:600 17pt 'Segoe UI'}}
    QLabel#count{{font:600 13pt 'Segoe UI'}}
    QLabel#small,QLabel#sub{{color:{muted};font-size:9pt}}
    QLabel#sub{{font-size:10pt}}
    QLabel#h{{font-weight:600;font-size:12pt}}
    QLabel#strong{{font-weight:600}}
    QLabel#sensitive{{color:#{tone(3)[0]};font-weight:600}}
    QLabel#ok{{color:{accent};font-weight:600}}
    QLabel#pill{{background:{tag};color:{muted};padding:3px 8px;border-radius:6px;font:600 9pt 'Segoe UI'}}
    QPushButton,QComboBox,QLineEdit{{background:{paper};border:1px solid {line};border-radius:9px;min-height:20px;padding:6px 10px}}
    QPushButton:hover,QComboBox:hover,QComboBox:focus,QLineEdit:focus{{border-color:{accent};background:{hover}}}
    QPushButton#plain,QPushButton#link{{background:transparent;border:1px solid transparent;padding:6px 10px}}
    QPushButton#plain:hover,QPushButton#link:hover{{background:{tag}}}
    QPushButton#link{{color:{accent};font-weight:600}}
    QPushButton#primary{{background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #00816f,stop:1 #006f68);color:#fff;border:1px solid #007f70;font-weight:600;padding:6px 16px}}
    QPushButton#plain:focus,QPushButton#link:focus,QPushButton:focus{{border:1px solid {accent}}}
    QPushButton#primary:focus{{border-color:#59dbc8}}
    QPushButton:pressed,QPushButton#link:pressed,QPushButton#plain:pressed{{background:{sel}}}
    QPushButton#danger{{background:#b32535;color:white;border:1px solid #af2130;font-weight:600;padding:6px 14px}}
    QPushButton#danger:hover{{background:#9e1c2a}}
    QPushButton#danger:focus{{border-color:#ff9c99}}
    QPushButton#danger:pressed{{background:#871723}}
    QPushButton#risk{{color:#{tone(5)[0]};background:#{tone(5)[1]};font-weight:600;border:1px solid transparent}}
    QPushButton#risk:hover,QPushButton#risk:focus{{border-color:#{tone(5)[0]}}}
    QPushButton:checked{{background:{sel};color:{accent};border-color:{accent}}}
    QPushButton#primary:pressed{{background:#035e58}}
    QFrame#rule{{background:{line};border:none}}
    QPushButton#primary:hover{{background:#00786c}}
    QPushButton:disabled,QPushButton#primary:disabled,QPushButton#danger:disabled,QPushButton#risk:disabled{{background:{tag};color:{weak};border:1px solid {tag}}}
    QComboBox{{padding-right:26px}}
    QComboBox::down-arrow{{image:none;width:0;height:0}}
    QComboBox QAbstractItemView{{border:1px solid {line};padding:4px}}
    QComboBox QAbstractItemView::item,QMenu::item{{padding:7px 12px;border-radius:5px}}
    QMenu{{background:{paper};color:{ink};border:1px solid {line};padding:4px}}
    QMenu::item:selected,QTableWidget::item:hover:!selected,QTreeWidget::item:hover:!selected{{background:{hover}}}
    QMenu::item:disabled{{color:{weak}}}
    QMenu::separator{{height:1px;background:{line};margin:4px 8px}}
    QComboBox::drop-down{{subcontrol-position:center right;width:20px;border:none;margin-right:6px}}
    QComboBox QAbstractItemView,QTreeWidget,QListView{{background:{paper};selection-background-color:{sel};selection-color:{ink};color:{ink};outline:none}}
    QTreeWidget{{border:1px solid {line};border-radius:8px;padding:6px}}
    QTreeWidget::item{{height:30px}}
    QCheckBox,QRadioButton{{spacing:8px}}
    QRadioButton::indicator{{width:14px;height:14px;border-radius:8px;background:{paper};border:1px solid {weak}}}
    QRadioButton::indicator:checked{{width:8px;height:8px;border-radius:8px;background:{paper};border:4px solid {accent}}}
    QRadioButton:checked{{color:{accent};font-weight:600}}
    QCheckBox:disabled,QRadioButton:disabled,QComboBox:disabled,QLineEdit:disabled{{color:{weak}}}
    QTabWidget::pane{{border:0;background:transparent}}
    QTabBar{{background:transparent}}
    QTabBar::tab{{color:{muted};margin-right:0px;padding:9px 17px 11px;border:0}}
    QTabBar::tab:hover{{color:{ink}}}
    QTabBar::tab:selected{{color:{accent};font-weight:600}}
    QTableWidget,QPlainTextEdit,QTextEdit{{background:{paper};color:{ink};alternate-background-color:{alt};border:1px solid {line};border-radius:10px;selection-background-color:{sel};selection-color:{ink};outline:none;padding:4px}}
    QPlainTextEdit,QTextEdit{{padding:12px}}
    QMessageBox{{background:{paper}}}
    QMessageBox QTextEdit,QMessageBox QPlainTextEdit{{background:#ffffff;color:#142c3d;border:1px solid #cfdae5;border-radius:6px;padding:7px;selection-background-color:#ccece6;selection-color:#142c3d}}
    QAbstractSpinBox{{background:{paper};color:{ink};border:1px solid {line};padding:5px}}
    QHeaderView::section{{background:{alt};color:{muted};font-size:9pt;font-weight:600;border:none;padding:9px 8px}}
    QHeaderView,QTableCornerButton::section{{background:{paper};border:0}}
    QProgressBar{{border:none;background:{tag};border-radius:2px}}QProgressBar::chunk{{background:#0caa91;border-radius:2px}}
    QToolTip{{background:{paper};color:{ink};padding:6px;border:1px solid {line}}}
    QScrollBar:vertical{{background:{alt};width:10px}}
    QScrollBar::handle:vertical{{background:{weak};border-radius:4px;min-height:28px}}
    QScrollBar:horizontal{{background:{alt};height:10px}}
    QScrollBar::handle:horizontal{{background:{weak};border-radius:4px;min-width:28px}}
    QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal{{width:0}}
    QScrollBar::handle:hover{{background:{accent}}}
    QScrollBar::add-page,QScrollBar::sub-page{{background:transparent}}
    QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0}}
    """)
    for lab in win.findChildren(QLabel):
        if lab.property("art"):
            paint_mark(lab)
    recolor_buttons(win)


def paint_button(b):
    if name := b.property("symbol"):
        color = (
            "#ffffff"
            if b.objectName() in ("primary", "danger")
            else "#" + tone(0 if b.objectName() == "link" else 4)[0]
        )
        b.setIcon(icon(name, color, 18))
        b.setIconSize(QSize(17, 17))


def recolor_buttons(win):
    for b in win.findChildren(QPushButton):
        paint_button(b)
    for view in win.findChildren(QTableWidget) + win.findChildren(QTreeWidget):
        view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        view.setMouseTracking(True)
        if isinstance(view, QTreeWidget):
            view.setAnimated(enabled())
    for edit in win.findChildren(QLineEdit):
        if edit.placeholderText().startswith("搜索"):
            search = icon("search", "#" + tone(4)[0], 16)
            if not hasattr(edit, "search_action"):
                edit.search_action = edit.addAction(search, QLineEdit.LeadingPosition)
            else:
                edit.search_action.setIcon(search)
