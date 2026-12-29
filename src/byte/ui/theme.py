"""Shared visual vocabulary for the palette and the four local settings pages."""

from functools import lru_cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

INK = "#202335"
MUTED = "#666C80"
VIOLET = "#6048D9"
SOFT = "#F2EFFF"
BORDER = "#E5E5EF"
GREEN = "#197459"

# Original 21 × 18 pixel mark. Integer sampling keeps the whiskers crisp in the tray.
_CAT = (
    "   ##           ##   ",
    "   #o##       ##o#   ",
    "   #ooo#######ooo#   ",
    "   #opooyoyoyooop#   ",
    "  #oppooyoyoyooppo#  ",
    "  #ooooyyyyyyyoooo#  ",
    " #ooooyyyyyyyyyoooo# ",
    " #oyyyyyyyyyyyyyyyo# ",
    " #yy##yyyyyyyyy##yy# ",
    " #yy##yyyyyyyyy##yy# ",
    "##yy##yyy###yyy##yy##",
    " #yppyywww#wwwyyppy# ",
    "##yywww#w#w#wwwwyyy##",
    " #yywwww#www#wwwwyy# ",
    "  #yywwwwwwwwwwwyy#  ",
    "   ##ywwwwwwwwwy##   ",
    "     ###wwwww###     ",
    "        #####        ",
)
_COLORS = {"#": "#31273A", "o": "#F0853D", "y": "#FFBD58", "p": "#FF8778", "w": "#FFF4D8"}


@lru_cache(maxsize=12)
def cat(size: int = 42) -> QPixmap:
    pm = QPixmap(21, 21)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    for y, row in enumerate(_CAT):
        for x, pixel in enumerate(row):
            if pixel in _COLORS:
                painter.fillRect(x, y + 1, 1, 1, QColor(_COLORS[pixel]))
    painter.end()
    return pm.scaled(
        size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation
    )


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 20, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(cat(size))
    return icon


# Small stroke icons drawn in a 24-unit view box. No network, font glyphs or theme dependency.
_PATHS = {
    "search": '<circle cx="10.5" cy="10.5" r="6.8"/><path d="m16 16 5 5"/>',
    "close": '<path d="m6 6 12 12M6 18 18 6"/>',
    "edit": '<path d="m4 15 13-13 5 5L9 20l-7 2zM14 5l5 5"/>',
    "add": '<path d="M12 5v14M5 12h14"/>',
    "next": '<path d="m9 6 6 6-6 6"/>',
    "back": '<path d="m14 6-6 6 6 6"/>',
    "enter": '<path d="M20 5v10H4m5 5-5-5 5-5"/>',
    "check": '<path d="m4 12 5 5L20 6"/>',
    "settings": '<path d="m9 3 .6-1h4.8l.6 2 2.2 1.3 2.2-.5 2.3 4-1.6 1.7v3l1.6 1.7-2.3 4-2.2-.5L15 20l-.6 2H9.6L9 20l-2.2-1.3-2.2.5-2.3-4 1.6-1.7v-3L2.3 8.8l2.3-4 2.2.5L9 4z"/><circle cx="12" cy="12" r="3.3"/>',
    "folder": '<path d="M2 7V5a2 2 0 0 1 2-2h5l3 3h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7zm0 2h20"/>',
    "folder-add": '<path d="M2 7V5a2 2 0 0 1 2-2h5l3 3h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7zM12 10v7m-3.5-3.5h7"/>',
    "note": '<path d="M5 3h10l4 4v12a2 2 0 0 1-2 2H5zM14 3v5h5M8 12h7m-7 4h5"/>',
    "note-add": '<path d="M5 3h10l4 4v12a2 2 0 0 1-2 2H5zM14 3v5h5M12 11v6m-3-3h6"/>',
    "apps": '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    "project": '<path d="m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16"/>',
    "open": '<path d="M14 3h7v7m0-7L10 14M10 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5"/>',
    "reveal": '<path d="M10 20H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h5l3 3h8a2 2 0 0 1 2 2v3"/><circle cx="16" cy="16" r="4"/><path d="m19 19 3 3"/>',
    "refresh": '<path d="M4 10a8 8 0 0 1 14-4l2 3m0-6v6h-6m6 5a8 8 0 0 1-14 4l-2-3m0 6v-6h6"/>',
    "warning": '<circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 3v.2"/>',
    "pause": '<path stroke-width="3" d="M8 6v12m8-12v12"/>',
    "play": '<path d="m7 4 13 8-13 8z"/>',
    "keyboard": '<rect x="2" y="5" width="20" height="14" rx="3"/><path d="M6 9h.1m3.9 0h.1m3.9 0h.1m3.9 0h.1M6 12h.1m3.9 0h.1m3.9 0h.1m3.9 0h.1M8 15h8"/>',
    "shield": '<path d="M12 2c3 2 6 3 9 3v6c0 5-4 9-9 11-5-2-9-6-9-11V5c3 0 6-1 9-3zm-4 9 3 3 5-5"/>',
    "copy": '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 5V3H3v13h2"/>',
}
_TINTS = {
    "folder": ("#A56212", "#FFF2D8"),
    "folder-add": ("#A56212", "#FFF2D8"),
    "apps": ("#315CC7", "#E9F0FF"),
    "project": ("#146F64", "#DFF6EF"),
    "note": ("#315CC7", "#E9F0FF"),
    "note-add": ("#137D67", "#E0F7EE"),
    "check": ("#177455", "#DEFAEC"),
    "warning": ("#A0530A", "#FFF0D6"),
    "pdf": ("#BF3C4B", "#FFECEF"),
    "image": ("#B14C92", "#FBE6FA"),
}


@lru_cache(maxsize=256)
def graphic(name: str, size: int = 18, color: str = MUTED, tile: bool = False) -> QPixmap:
    background = SOFT
    if tile:
        color, background = _TINTS.get(name, (VIOLET, SOFT))
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    rect = QRectF(0, 0, size, size)
    if tile:
        painter.setBrush(QColor(background))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, 10, 10)
        rim = size * 0.21
        rect.adjust(rim, rim, -rim, -rim)
    content = _PATHS.get(name, _PATHS["note"])
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
        f"{content}</svg>"
    )
    QSvgRenderer(svg.encode()).render(painter, rect)
    painter.end()
    return pm


def icon(name: str, color: str = MUTED, size: int = 18) -> QIcon:
    return QIcon(graphic(name, size, color))


def font(size: int, bold: bool = False) -> QFont:
    result = QFont(QApplication.font())
    result.setPixelSize(size)
    result.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return result


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    face = QFont()
    face.setFamilies(["Segoe UI", "Noto Sans", "DejaVu Sans"])
    face.setPixelSize(14)
    app.setFont(face)
    app.setWindowIcon(app_icon())
    app.setStyleSheet(STYLE)


STYLE = """
QWidget { color: #202335; selection-color: white; selection-background-color: #6048D9; }
QDialog, QMainWindow, QMessageBox { background: #FFFFFF; }
QLabel { background: transparent; }
QLabel[role="muted"] { color: #666C80; font-size: 13px; }
QLabel[role="small"] { color: #676D80; font-size: 12px; }
QLabel[role="overline"] { color: #676D80; font-size: 12px; font-weight: 600; }
QLabel[role="title"] { color: #1D2032; font-size: 23px; font-weight: 600; }
QLabel[role="heading"] { color: #23253A; font-size: 16px; font-weight: 600; }
QLabel[role="brand"] { color: #23253A; font-size: 19px; font-weight: 700; }
QLabel[role="error"] { color: #AF3349; font-size: 13px; }
QLabel[role="success"] { color: #147357; font-size: 13px; }
QLabel[role="key"] { color: #666B7F; background: #FFFFFF; border: 1px solid #DCDDE8;
                    border-bottom: 2px solid #DCDDE8; padding: 2px 6px; border-radius: 5px;
                    font-size: 11px; font-weight: 600; }
QLabel[role="path"] { background: #F7F7FC; border: 1px solid #ECECF3; border-radius: 8px;
                     color: #343749; padding: 10px 12px; font-size: 13px; }
QFrame#surface { background: #FFFFFF; border-radius: 19px; border: 1px solid #D9DAE6; }
QFrame#footer { background: #F8F8FC; border-bottom-left-radius: 18px;
                 border-bottom-right-radius: 18px; border-top: 1px solid #EAEAF1; }
QFrame#query { background: #FCFCFF; border: 2px solid #8170E8; border-radius: 13px; }
QLineEdit#command { background: transparent; border: 0; padding: 0; font-size: 18px; }
QFrame#panel { background: #F8F8FD; border-radius: 12px; border: 1px solid #E9E9F3; }
QFrame#empty { background: #FAFAFE; border-radius: 14px; border: 1px dashed #D9DAE8; }
QFrame#divider { background: #E8E8F0; border: 0; }
QFrame#sidebar { background: #F7F7FC; border-right: 1px solid #EAEAF1; }
QPushButton, QToolButton { border-radius: 8px; padding: 7px 13px; min-height: 20px;
                         background: #FFFFFF; color: #37394F; border: 1px solid #DCDDE7;
                         font-size: 13px; font-weight: 500; }
QPushButton:hover, QToolButton:hover { background: #F1F1F8; border-color: #CCCDE0; }
QPushButton:focus, QToolButton:focus { border-color: #8977ED; }
QPushButton:disabled, QToolButton:disabled { background: #F5F5F9; color: #9B9EAD; border-color: #E9E9F1; }
QPushButton[role="primary"] { background: #6048D9; color: white; border: 1px solid #6048D9; font-weight: 600; }
QPushButton[role="primary"]:hover { background: #523CC7; }
QPushButton[role="primary"]:focus { border: 1px solid #32208B; }
QPushButton[role="primary"]:disabled { background: #C0B9E6; border-color: #C0B9E6; }
QPushButton[role="danger"] { color: #B0394D; }
QPushButton[role="soft"] { background: #F0EDFF; color: #5237C5; border-color: #F0EDFF; }
QPushButton[role="soft"]:hover { background: #E5E0FF; }
QPushButton[role="nav"] { text-align: left; background: transparent; border: 1px solid transparent;
                          font-size: 14px; padding: 10px 12px; }
QPushButton[role="nav"]:hover { background: #EDEDF7; }
QPushButton[role="nav"]:checked { background: #E8E4FF; color: #4F39C3; font-weight: 600; }
QToolButton { background: transparent; border: 1px solid transparent; padding: 4px; }
QToolButton:hover { background: #ECECF5; border: 1px solid transparent; }
QLineEdit, QComboBox, QPlainTextEdit, QKeySequenceEdit { color: #222536; background: #FFFFFF;
        padding: 8px 10px; border: 1px solid #D9DAE7; border-radius: 8px;
        font-size: 14px; }
QLineEdit, QComboBox, QKeySequenceEdit { min-height: 19px; }
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus { border-color: #705AE1; }
QLineEdit:disabled, QComboBox:disabled { background: #F8F8FC; color: #777D90; }
QComboBox { padding-right: 24px; }
QComboBox::drop-down { border: none; width: 25px; }
QComboBox::down-arrow { width: 0; height: 0; }
QComboBox QAbstractItemView { background: white; color: #23253A; padding: 4px; }
QPlainTextEdit[readOnly="true"] { background: #F8F8FC; }
QCheckBox { spacing: 7px; color: #32354B; min-height: 24px; }
QCheckBox::indicator { width: 17px; height: 17px; }
QCheckBox:disabled { color: #8A8DA0; }
QListWidget { background: white; border: 1px solid #E6E6EF; border-radius: 10px;
            padding: 5px; outline: 0; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { width: 9px; background: transparent; margin: 0; }
QScrollBar::handle:vertical { background: #D8D8E5; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:disabled { background: transparent; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QMenu { padding: 5px; background: white; border: 1px solid #E1E2ED; }
QMenu::item { padding: 7px 19px 7px 25px; border-radius: 5px; }
QMenu::item:selected { background: #F0EEFF; color: #4936AB; }
QMenu::separator { height: 1px; margin: 5px 10px; background: #EAEAF1; }
QToolTip { color: white; background: #36374D; border: none; padding: 5px; }
"""
