"""Tema escuro e ícones vetoriais desenhados em código (sem arquivos externos)."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication

# Paleta ---------------------------------------------------------------------
BG = "#0f1115"
SIDEBAR = "#14171d"
SURFACE = "#1a1e25"
SURFACE_2 = "#222731"
SURFACE_3 = "#2b313d"
BORDER = "#2a2f3a"
TEXT = "#e8eaf0"
MUTED = "#8b93a7"
ACCENT = "#0a84ff"
ACCENT_HOVER = "#3396ff"
ACCENT_SOFT = "rgba(10, 132, 255, 0.16)"
DANGER = "#ff453a"

FONT_FAMILIES = ["Segoe UI Variable Text", "Segoe UI", "Inter", "Cantarell", "Ubuntu", "Noto Sans", "sans-serif"]

QSS = f"""
* {{ color: {TEXT}; font-size: 10pt; }}
QMainWindow, #central {{ background: {BG}; }}
QToolTip {{ background: {SURFACE_2}; color: {TEXT}; border: 1px solid {BORDER}; padding: 6px 8px; border-radius: 6px; }}

#sidebar {{ background: {SIDEBAR}; border-right: 1px solid {BORDER}; }}
#brand {{ font-size: 15pt; font-weight: 700; padding: 2px 0; }}
#brandSub {{ color: {MUTED}; font-size: 9pt; }}
#sectionLabel {{ color: {MUTED}; font-size: 8pt; font-weight: 700; letter-spacing: 1px; padding: 14px 6px 4px 6px; }}

QListWidget {{ background: transparent; border: none; outline: none; }}
QListWidget::item {{ border-radius: 8px; padding: 6px 6px; margin: 1px 0; }}
QListWidget::item:hover {{ background: {SURFACE_2}; }}
QListWidget::item:selected {{ background: {ACCENT_SOFT}; color: {TEXT}; }}
#deviceName {{ font-weight: 600; }}
#deviceSub {{ color: {MUTED}; font-size: 8.5pt; }}

#topbar {{ background: {BG}; border-bottom: 1px solid {BORDER}; }}
QToolButton {{ background: transparent; border: none; border-radius: 8px; padding: 6px; }}
QToolButton:hover {{ background: {SURFACE_2}; }}
QToolButton:pressed {{ background: {SURFACE_3}; }}
QToolButton:checked {{ background: {SURFACE_3}; }}
#crumb {{ background: transparent; border: none; border-radius: 6px; padding: 4px 8px; font-weight: 600; color: {MUTED}; }}
#crumb:hover {{ background: {SURFACE_2}; color: {TEXT}; }}
#crumbLast {{ background: transparent; border: none; padding: 4px 8px; font-weight: 700; color: {TEXT}; }}
#crumbSep {{ color: {MUTED}; }}

QLineEdit {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px 10px;
             selection-background-color: {ACCENT}; }}
QLineEdit:focus {{ border-color: {ACCENT}; }}

QPushButton {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 7px 14px; font-weight: 600; }}
QPushButton:hover {{ background: {SURFACE_3}; }}
QPushButton:disabled {{ color: {MUTED}; background: {SURFACE}; }}
QPushButton#primary {{ background: {ACCENT}; border-color: {ACCENT}; color: white; }}
QPushButton#primary:hover {{ background: {ACCENT_HOVER}; }}
QPushButton#primary:disabled {{ background: #1d3a5c; border-color: #1d3a5c; color: #9fb4cc; }}
QPushButton#danger {{ color: {DANGER}; }}
QPushButton#link {{ background: transparent; border: none; color: {ACCENT}; padding: 4px; }}

QListView, QTreeView {{ background: {BG}; border: none; outline: none; }}
QListView::item {{ border-radius: 10px; padding: 6px; color: {TEXT}; }}
QListView::item:hover {{ background: {SURFACE}; }}
QListView::item:selected {{ background: {ACCENT_SOFT}; }}
QTreeView::item {{ padding: 5px 4px; border: none; }}
QTreeView::item:hover {{ background: {SURFACE}; }}
QTreeView::item:selected {{ background: {ACCENT_SOFT}; color: {TEXT}; }}
QHeaderView {{ background: {BG}; }}
QHeaderView::section {{ background: {BG}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER};
                        padding: 6px 8px; font-weight: 600; font-size: 9pt; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {SURFACE_3}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #3a4150; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {SURFACE_3}; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; border: none; width: 0; height: 0; }}

#actionbar {{ background: {BG}; border-top: 1px solid {BORDER}; }}
#selectionInfo {{ color: {MUTED}; }}

#transferCard {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 14px; }}
#transferTitle {{ font-weight: 700; }}
#transferSub {{ color: {MUTED}; font-size: 9pt; }}
QProgressBar {{ background: {SURFACE_3}; border: none; border-radius: 4px; height: 8px; max-height: 8px; }}
QProgressBar::chunk {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ACCENT}, stop:1 #5ac8fa); border-radius: 4px; }}

#emptyTitle {{ font-size: 17pt; font-weight: 700; }}
#emptyText {{ color: {MUTED}; font-size: 10.5pt; }}
#stepNum {{ background: {ACCENT_SOFT}; color: {ACCENT}; border-radius: 12px; font-weight: 700; min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px; }}

#dropOverlay {{ background: rgba(10, 132, 255, 0.10); border: 2px dashed {ACCENT}; border-radius: 16px; }}
#dropLabel {{ color: {ACCENT}; font-size: 13pt; font-weight: 700; background: transparent; }}

#banner {{ background: rgba(255, 214, 10, 0.10); border: 1px solid rgba(255, 214, 10, 0.35); border-radius: 10px; }}
#statusPanel {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px; }}
#statusPanel QProgressBar {{ height: 6px; max-height: 6px; border-radius: 3px; }}
#chip {{ background: transparent; border: 1px solid {BORDER}; border-radius: 13px; padding: 4px 12px; font-weight: 600; color: {MUTED}; }}
#chip:hover {{ color: {TEXT}; border-color: {SURFACE_3}; }}
#chip:checked {{ background: {ACCENT_SOFT}; border-color: {ACCENT}; color: {TEXT}; }}
#qrBox {{ background: white; border-radius: 16px; }}
#urlLabel {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 8px 10px; font-family: Consolas, monospace; }}
QScrollArea, QScrollArea > QWidget > QWidget#scrollBody {{ background: transparent; border: none; }}
QLineEdit#urlLabel {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 7px 10px;
                     font-family: Consolas, "DejaVu Sans Mono", monospace; }}
#toast {{ background: {SURFACE_3}; border: 1px solid {BORDER}; border-radius: 10px; padding: 10px 16px; }}

QMenu {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 10px; padding: 6px; }}
QMenu::item {{ padding: 7px 22px 7px 12px; border-radius: 6px; }}
QMenu::item:selected {{ background: {ACCENT}; color: white; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 5px 8px; }}

QDialog, QMessageBox, QInputDialog {{ background: {SURFACE}; }}
QComboBox {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px 10px; }}
QComboBox:hover {{ border-color: {SURFACE_3}; }}
QComboBox QAbstractItemView {{ background: {SURFACE_2}; border: 1px solid {BORDER}; selection-background-color: {ACCENT}; outline: none; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid {BORDER}; background: {SURFACE_2}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(FONT_FAMILIES)
    font.setPointSizeF(10)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)
    app.setStyleSheet(QSS)


# ---------------------------------------------------------------------------
# Ícones de linha (24x24)
# ---------------------------------------------------------------------------
_LINE_ICONS: dict[str, list[tuple]] = {
    "back": [("poly", [(15, 5), (8, 12), (15, 19)])],
    "forward": [("poly", [(9, 5), (16, 12), (9, 19)])],
    "up": [("poly", [(5, 15), (12, 8), (19, 15)])],
    "refresh": [("arc", 5, 5, 14, 14, 60, 290), ("poly", [(18.5, 4.5), (18.5, 9), (14, 9)])],
    "grid": [("rect", 4, 4, 7, 7, 2), ("rect", 13, 4, 7, 7, 2), ("rect", 4, 13, 7, 7, 2), ("rect", 13, 13, 7, 7, 2)],
    "list": [("line", 9, 6, 20, 6), ("line", 9, 12, 20, 12), ("line", 9, 18, 20, 18),
             ("dot", 5, 6), ("dot", 5, 12), ("dot", 5, 18)],
    "search": [("circle", 10.5, 10.5, 6), ("line", 15, 15, 20, 20)],
    "settings": [("circle", 12, 12, 3), ("circle", 12, 12, 7.5),
                 ("line", 12, 2, 12, 4.5), ("line", 12, 19.5, 12, 22), ("line", 2, 12, 4.5, 12), ("line", 19.5, 12, 22, 12),
                 ("line", 4.9, 4.9, 6.7, 6.7), ("line", 17.3, 17.3, 19.1, 19.1), ("line", 4.9, 19.1, 6.7, 17.3), ("line", 17.3, 6.7, 19.1, 4.9)],
    "download": [("line", 12, 4, 12, 15), ("poly", [(7, 10), (12, 15), (17, 10)]), ("line", 5, 20, 19, 20)],
    "upload": [("line", 12, 16, 12, 5), ("poly", [(7, 10), (12, 5), (17, 10)]), ("line", 5, 20, 19, 20)],
    "newfolder": [("poly", [(3, 7), (3, 19), (21, 19), (21, 9), (11, 9), (9, 6), (3, 6), (3, 7)]),
                  ("line", 12, 11.5, 12, 16.5), ("line", 9.5, 14, 14.5, 14)],
    "trash": [("line", 4, 7, 20, 7), ("poly", [(9, 7), (9, 4), (15, 4), (15, 7)]),
              ("poly", [(6, 7), (7, 20), (17, 20), (18, 7)]), ("line", 10, 11, 10, 16), ("line", 14, 11, 14, 16)],
    "close": [("line", 6, 6, 18, 18), ("line", 18, 6, 6, 18)],
    "folderopen": [("poly", [(3, 18), (3, 5), (9, 5), (11, 7), (19, 7), (19, 10)]),
                   ("poly", [(3, 18), (6, 10), (22, 10), (19, 18), (3, 18)])],
    "info": [("circle", 12, 12, 9), ("line", 12, 11, 12, 16.5), ("dot", 12, 7.8)],
    "open": [("poly", [(14, 4), (20, 4), (20, 10)]), ("line", 20, 4, 11, 13),
             ("poly", [(17, 14), (17, 20), (4, 20), (4, 7), (10, 7)])],
    "wifi": [("arc", 3, 7, 18, 18, 45, 90), ("arc", 6.5, 10.5, 11, 11, 45, 90), ("dot", 12, 18.5)],
    "photos": [("rect", 3, 5, 18, 14, 3), ("poly", [(6, 16), (10, 11), (13, 14), (15, 12), (18, 16)]),
               ("circle", 15.5, 8.8, 1.3)],
    "qr": [("rect", 4, 4, 6, 6, 1), ("rect", 14, 4, 6, 6, 1), ("rect", 4, 14, 6, 6, 1),
           ("line", 14, 14, 14, 15), ("line", 17, 14, 20, 14), ("line", 14, 18, 14, 20), ("line", 17, 17, 20, 20)],
    "copy": [("rect", 8, 8, 12, 12, 2), ("poly", [(16, 8), (16, 5), (14, 4), (5, 4), (4, 5), (4, 14), (5, 16), (8, 16)])],
    "rename": [("poly", [(4, 20), (4, 16), (15, 5), (19, 9), (8, 20), (4, 20)]), ("line", 13, 7, 17, 11)],
}


def _draw_ops(p: QPainter, ops: list[tuple]) -> None:
    for op in ops:
        kind = op[0]
        if kind == "poly":
            path = QPainterPath(QPointF(*op[1][0]))
            for pt in op[1][1:]:
                path.lineTo(QPointF(*pt))
            p.drawPath(path)
        elif kind == "line":
            p.drawLine(QPointF(op[1], op[2]), QPointF(op[3], op[4]))
        elif kind == "circle":
            p.drawEllipse(QPointF(op[1], op[2]), op[3], op[3])
        elif kind == "rect":
            p.drawRoundedRect(QRectF(op[1], op[2], op[3], op[4]), op[5], op[5])
        elif kind == "arc":
            path = QPainterPath()
            rect = QRectF(op[1], op[2], op[3], op[4])
            path.arcMoveTo(rect, op[5])
            path.arcTo(rect, op[5], op[6])
            p.drawPath(path)
        elif kind == "dot":
            pen = p.pen()
            p.save()
            p.setBrush(pen.color())
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(op[1], op[2]), 1.3, 1.3)
            p.restore()


def _canvas(size: int) -> tuple[QPixmap, QPainter]:
    ratio = 2.0  # nítido em telas HiDPI
    pm = QPixmap(int(size * ratio), int(size * ratio))
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    return pm, p


@lru_cache(maxsize=256)
def line_icon(name: str, color: str = TEXT, size: int = 20) -> QIcon:
    icon = QIcon()
    for state_color, mode in ((color, QIcon.Mode.Normal), (MUTED, QIcon.Mode.Disabled)):
        pm, p = _canvas(size)
        p.scale(size / 24, size / 24)
        pen = QPen(QColor(state_color), 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        _draw_ops(p, _LINE_ICONS[name])
        p.end()
        icon.addPixmap(pm, mode)
    return icon


# ---------------------------------------------------------------------------
# Ícones de arquivos (coloridos)
# ---------------------------------------------------------------------------
KIND_BY_EXT = {
    **dict.fromkeys("jpg jpeg png heic heif gif bmp webp tif tiff dng raw avif".split(), "image"),
    **dict.fromkeys("mov mp4 m4v avi mkv 3gp hevc webm".split(), "video"),
    **dict.fromkeys("mp3 m4a aac wav flac caf aiff aif ogg opus".split(), "audio"),
    **dict.fromkeys("pdf txt doc docx xls xlsx ppt pptx pages numbers key rtf md csv json odt ods".split(), "doc"),
    **dict.fromkeys("zip rar 7z tar gz bz2 xz".split(), "archive"),
}
KIND_LABEL = {"image": "Imagem", "video": "Vídeo", "audio": "Áudio", "doc": "Documento",
              "archive": "Compactado", "file": "Arquivo", "folder": "Pasta"}
_KIND_COLOR = {"image": ("#ff9f0a", "#ffb340"), "video": ("#bf5af2", "#d083f5"), "audio": ("#ff375f", "#ff6482"),
               "doc": ("#0a84ff", "#5ac8fa"), "archive": ("#a2845e", "#c4a77d"), "file": ("#636366", "#8e8e93")}


def kind_for(name: str, is_dir: bool) -> str:
    if is_dir:
        return "folder"
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return KIND_BY_EXT.get(ext, "file")


@lru_cache(maxsize=64)
def file_icon(kind: str, size: int = 64) -> QIcon:
    pm, p = _canvas(size)
    p.scale(size / 64, size / 64)
    p.setPen(Qt.PenStyle.NoPen)
    if kind == "folder":
        grad = QLinearGradient(0, 14, 0, 54)
        grad.setColorAt(0, QColor("#4aa8ff"))
        grad.setColorAt(1, QColor("#0a6fe0"))
        back = QPainterPath()
        back.addRoundedRect(QRectF(6, 12, 22, 12), 4, 4)
        p.setBrush(QColor("#0a5cc0"))
        p.drawPath(back)
        body = QPainterPath()
        body.addRoundedRect(QRectF(6, 18, 52, 36), 6, 6)
        p.setBrush(QColor("#0b63cf"))
        p.drawPath(body)
        front = QPainterPath()
        front.addRoundedRect(QRectF(6, 23, 52, 31), 6, 6)
        p.setBrush(QBrush(grad))
        p.drawPath(front)
    else:
        c1, c2 = _KIND_COLOR.get(kind, _KIND_COLOR["file"])
        grad = QLinearGradient(0, 6, 0, 58)
        grad.setColorAt(0, QColor(c2))
        grad.setColorAt(1, QColor(c1))
        page = QPainterPath()
        page.moveTo(16, 6)
        page.lineTo(38, 6)
        page.lineTo(52, 20)
        page.lineTo(52, 52)
        page.quadTo(52, 58, 46, 58)
        page.lineTo(18, 58)
        page.quadTo(12, 58, 12, 52)
        page.lineTo(12, 12)
        page.quadTo(12, 6, 16, 6)
        p.setBrush(QBrush(grad))
        p.drawPath(page)
        fold = QPainterPath()
        fold.moveTo(38, 6)
        fold.lineTo(38, 16)
        fold.quadTo(38, 20, 42, 20)
        fold.lineTo(52, 20)
        fold.closeSubpath()
        p.setBrush(QColor(255, 255, 255, 90))
        p.drawPath(fold)
        p.setBrush(QColor(255, 255, 255, 235))
        pen = QPen(QColor(255, 255, 255, 235), 3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        if kind == "image":
            mountain = QPainterPath()
            mountain.moveTo(18, 48)
            mountain.lineTo(28, 34)
            mountain.lineTo(34, 41)
            mountain.lineTo(38, 37)
            mountain.lineTo(46, 48)
            mountain.closeSubpath()
            p.drawPath(mountain)
            p.drawEllipse(QPointF(40, 28), 3.5, 3.5)
        elif kind == "video":
            tri = QPainterPath()
            tri.moveTo(26, 30)
            tri.lineTo(42, 39)
            tri.lineTo(26, 48)
            tri.closeSubpath()
            p.drawPath(tri)
        elif kind == "audio":
            p.drawEllipse(QPointF(27, 46), 4.5, 4)
            p.setPen(pen)
            p.drawLine(QPointF(31, 46), QPointF(31, 30))
            p.drawLine(QPointF(31, 30), QPointF(40, 33))
        elif kind == "archive":
            for y in (26, 32, 38):
                p.drawRoundedRect(QRectF(29, y, 6, 4), 1, 1)
            p.drawRoundedRect(QRectF(27, 43, 10, 8), 2, 2)
        else:
            p.setPen(pen)
            for y, x2 in ((32, 44), (39, 44), (46, 36)):
                p.drawLine(QPointF(20, y), QPointF(x2, y))
    p.end()
    return QIcon(pm)


@lru_cache(maxsize=16)
def device_icon(kind: str = "iPhone", size: int = 32, color: str = TEXT) -> QIcon:
    pm, p = _canvas(size)
    p.scale(size / 24, size / 24)
    pen = QPen(QColor(color), 1.6)
    p.setPen(pen)
    if kind == "iPad":
        p.drawRoundedRect(QRectF(4, 3, 16, 18), 2.5, 2.5)
        p.drawEllipse(QPointF(12, 19), 0.5, 0.5)
    else:
        p.drawRoundedRect(QRectF(7, 2.5, 10, 19), 2.5, 2.5)
        if kind == "Android":  # furo da câmera no lugar do alto-falante
            p.drawEllipse(QPointF(12, 5.5), 0.6, 0.6)
            p.end()
            return QIcon(pm)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setWidthF(2)
        p.setPen(pen)
        p.drawLine(QPointF(10.5, 5), QPointF(13.5, 5))
    p.end()
    return QIcon(pm)


def hero_phone(size: int = 120) -> QPixmap:
    """Ilustração do estado vazio: aparelho com cabo e brilho azul."""
    pm, p = _canvas(size)
    p.scale(size / 120, size / 120)
    glow = QLinearGradient(0, 0, 0, 120)
    glow.setColorAt(0, QColor(10, 132, 255, 70))
    glow.setColorAt(1, QColor(10, 132, 255, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(glow))
    p.drawEllipse(QRectF(10, 4, 100, 100))
    body = QLinearGradient(0, 14, 0, 96)
    body.setColorAt(0, QColor("#2b313d"))
    body.setColorAt(1, QColor("#1a1e25"))
    p.setBrush(QBrush(body))
    p.setPen(QPen(QColor("#3a4150"), 2))
    p.drawRoundedRect(QRectF(38, 12, 44, 84), 10, 10)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#0f1115"))
    p.drawRoundedRect(QRectF(52, 17, 16, 5), 2.5, 2.5)
    p.setBrush(QColor(ACCENT))
    p.drawRoundedRect(QRectF(46, 40, 28, 28), 7, 7)
    pen = QPen(QColor("white"), 3)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.drawLine(QPointF(60, 47), QPointF(60, 60))
    p.drawLine(QPointF(54, 55), QPointF(60, 61))
    p.drawLine(QPointF(66, 55), QPointF(60, 61))
    cable = QPen(QColor("#8b93a7"), 3)
    cable.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(cable)
    path = QPainterPath(QPointF(60, 96))
    path.cubicTo(QPointF(60, 108), QPointF(40, 104), QPointF(34, 116))
    p.drawPath(path)
    p.end()
    return pm
