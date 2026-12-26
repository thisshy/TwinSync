"""TwinSync visual components. All icons are drawn locally for both palettes."""

import json
import os

from PySide6.QtCore import QByteArray, QLibraryInfo, QPointF, QRectF, QSize, Qt, QTranslator
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProxyStyle,
    QPushButton,
    QStyle,
    QTextEdit,
    QVBoxLayout,
)

import core as c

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
            ("a3b5c7", "263746"),
        ][i]
    return [
        ("007869", "e0f6ef"),
        ("2468c2", "e6f0ff"),
        ("7050c6", "efeaff"),
        ("b95811", "fff0dc"),
        ("627588", "eff3f7"),
    ][i]


def mark(name, i=0, box=34, px=19):
    lab = QLabel()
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
    b = QPushButton(text)
    b.setObjectName(style)
    b.setCursor(Qt.PointingHandCursor)
    if name:
        b.setProperty("symbol", name)
    return b


def label(text="", style=""):
    widget = QLabel(text)
    widget.setObjectName(style)
    widget.setTextFormat(Qt.PlainText)
    return widget


def panel(name="panel", pad=18, gap=8, vertical=True):
    w = QFrame()
    w.setObjectName(name)
    layout = (QVBoxLayout if vertical else QHBoxLayout)(w)
    layout.setContentsMargins(pad, pad, pad, pad)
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


def apply_theme(win, dark):
    app = QApplication.instance()
    app.setProperty("twDark", dark)
    if not app.property("twStyle"):
        translator = QTranslator(app)
        if translator.load("qtbase_zh_CN", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
            app.installTranslator(translator)
        app.setStyle(TwinStyle("Fusion"))
        app.setProperty("twStyle", True)
    bg, paper, ink, muted, line, alt, tag, accent, hover, sel, weak = (
        (
            "#101820",
            "#18232e",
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
            "#f6f9fb",
            "#ffffff",
            "#142c3d",
            "#566e82",
            "#dfe8ee",
            "#fbfcfd",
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
    app.setStyleSheet(f"""
    QWidget{{color:{ink};font:10pt 'Microsoft YaHei UI'}}
    QMainWindow,QDialog,QMessageBox,QWidget#canvas{{background:{bg}}}
    QFrame#panel,QFrame#card,QFrame#toolbar{{background:{paper};border:1px solid {line};border-radius:13px}}
    QFrame#stripe{{background:{alt};border-radius:10px}}
    QLabel{{background:transparent;border:none}}
    QLabel#brand{{font:700 20pt 'Segoe UI';letter-spacing:-1px}}
    QLabel#num{{font:600 15pt 'Segoe UI'}}
    QLabel#count{{font:600 13pt 'Segoe UI'}}
    QLabel#small,QLabel#sub{{color:{muted};font-size:9pt}}
    QLabel#sub{{font-size:10pt}}
    QLabel#h{{font-weight:600;font-size:12pt}}
    QLabel#strong{{font-weight:600}}
    QLabel#ok{{color:{accent};font-weight:600}}
    QLabel#pill{{background:{tag};color:{muted};padding:3px 8px;border-radius:6px;font:600 9pt 'Segoe UI'}}
    QPushButton,QComboBox,QLineEdit{{background:{paper};border:1px solid {line};border-radius:7px;min-height:20px;padding:6px 11px}}
    QPushButton:hover,QComboBox:hover,QLineEdit:focus{{border-color:{accent};background:{hover}}}
    QPushButton#plain,QPushButton#link{{background:transparent;border:1px solid transparent;padding:6px 10px}}
    QPushButton#plain:hover,QPushButton#link:hover{{background:{tag}}}
    QPushButton#link{{color:{accent};font-weight:600}}
    QPushButton#primary{{background:#00796a;color:#fff;border:1px solid #00796a;font-weight:600;padding:6px 17px}}
    QPushButton#primary:hover{{background:#006759}}
    QPushButton:disabled,QPushButton#primary:disabled{{background:{tag};color:{weak};border:1px solid {tag}}}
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
    QCheckBox{{spacing:9px}}
    QTabWidget::pane{{border:0;background:transparent}}
    QTabBar{{background:transparent}}
    QTabBar::tab{{color:{muted};margin-right:15px;padding:8px 12px;border-bottom:3px solid transparent}}
    QTabBar::tab:hover{{color:{ink}}}
    QTabBar::tab:selected{{color:{accent};font-weight:600;border-color:{accent}}}
    QTableWidget,QPlainTextEdit,QTextEdit{{background:{paper};color:{ink};alternate-background-color:{alt};border:1px solid {line};border-radius:10px;selection-background-color:{sel};selection-color:{ink};outline:none;padding:4px}}
    QPlainTextEdit,QTextEdit{{padding:12px}}
    QMessageBox{{background:{paper}}}
    QMessageBox QTextEdit,QMessageBox QPlainTextEdit{{background:#ffffff;color:#142c3d;border:1px solid #cfdae5;border-radius:6px;padding:7px;selection-background-color:#ccece6;selection-color:#142c3d}}
    QAbstractSpinBox{{background:{paper};color:{ink};border:1px solid {line};padding:5px}}
    QHeaderView::section{{background:{tag};color:{ink};font-weight:500;border:none;padding:8px}}
    QHeaderView,QTableCornerButton::section{{background:{paper};border:0}}
    QProgressBar{{border:none;background:{tag};border-radius:2px}}QProgressBar::chunk{{background:#0caa91;border-radius:2px}}
    QToolTip{{background:{paper};color:{ink};padding:6px;border:1px solid {line}}}
    QScrollBar:vertical{{background:{alt};width:10px}}
    QScrollBar::handle:vertical{{background:{line};border-radius:4px;min-height:28px}}
    QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0}}
    """)
    for lab in win.findChildren(QLabel):
        if lab.property("art"):
            paint_mark(lab)
    recolor_buttons(win)


def recolor_buttons(win):
    for b in win.findChildren(QPushButton):
        if name := b.property("symbol"):
            b.setIcon(
                icon(name, "#ffffff" if b.objectName() == "primary" else "#" + tone(4)[0], 18)
            )
            b.setIconSize(QSize(17, 17))
