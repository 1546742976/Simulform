"""Native Qt style and original line icons."""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QSize, Qt, QTemporaryDir
from PySide6.QtGui import QFont, QFontDatabase, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .palette import apply_colors, colors

ICONS = {
    "reset": '<path d="M3 5v6h6M4 10a8.4 8.4 0 1 1 1 7M12 8v5l3 1.5"/>',
    "light": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
    "dark": '<path d="M20.8 14A9 9 0 0 1 10 3.2 9 9 0 1 0 20.8 14Z"/>',
    "search": '<circle cx="10" cy="10" r="6.8"/><path d="m15 15 6 6"/>',
    "list": '<path d="M4 6h1m4 0h11M4 12h1m4 0h11M4 18h1m4 0h11"/>',
    "check": '<path d="m5 12 4 4 10-10"/>',
    "checkring": '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
    "warn": '<path d="m3 19 9-16 9 16zM12 9v4m0 3v.1"/>',
    "wire": '<circle cx="5" cy="17" r="2.4"/><circle cx="19" cy="7" r="2.4"/><path d="M7.4 17H10l5-10h1.6"/>',
    "power": '<path d="m14 2-10 12h7l-1 8 10-13h-7z"/>',
    "ground": '<path d="M12 3v10m-9 0h18m-15 4h12m-9 4h6"/>',
    "chip": '<rect x="5" y="5" width="14" height="14" rx="3"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 2v3m6-3v3m-6 14v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3"/>',
    "edit": '<path d="M4 16 16 4a2 2 0 0 1 4 4L8 20l-5 1zM14 6l4 4"/>',
    "eye": '<path d="M2 12q10-14 20 0-10 14-20 0z"/><circle cx="12" cy="12" r="3"/>',
    "eyeoff": '<path d="M3 3l18 18M2 12q1-2 4-4m4-3q7-1 12 7l-3 4m-4 2Q8 21 2 12"/>',
    "left": '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M9 4v16M5 8h1m-1 4h1"/>',
    "right": '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M15 4v16m3-12h1m-1 4h1"/>',
    "bottom": '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M2 14h20"/>',
    "compare": '<path d="M4 4v16h17M8 16v-4m5 4V5m5 11V9"/>',
    "scope": '<path d="M2 12h4l3-8 5 16 3-8h5"/>',
    "arrow": '<path d="M5 6 17 18M7 18h10V8"/>',
    "tune": '<path d="M4 6h8m5 0h3M4 12h3m5 0h8M4 18h9m5 0h2"/><circle cx="14.5" cy="6" r="2"/><circle cx="9.5" cy="12" r="2"/><circle cx="15.5" cy="18" r="2"/>',
    "expand": '<path d="M4 10V4h6m4 0h6v6m0 4v6h-6m-4 0H4v-6"/>',
    "terminal": '<path d="m4 7 5 5-5 5m8 0h8"/>',
    "tag": '<path d="M3 4h10l8 8-9 9-9-9z"/><circle cx="8" cy="9" r="1.5"/>',
    "open": '<path d="M3 18V5h6l2 3h9v3M3 19l3-8h16l-3 8z"/>',
    "save": '<path d="M4 3h12l4 4v14H4zM8 3v6h8V3M8 20v-7h8v7"/>',
    "export": '<path d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5"/>',
    "layers": '<path d="m2 8 10-5 10 5-10 5zM3 12l9 5 9-5M3 16l9 5 9-5"/>',
    "copy": '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M5 16H3V3h12v2"/>',
    "play": '<path d="m7 4 13 8-13 8z" fill="currentColor"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor"/>',
    "trash": '<path d="M3 6h18m-13 0V3h8v3m3 1-1 14H6L5 7m5 3v7m4-7v7"/>',
    "plus": '<path d="M5 12h14M12 5v14"/>',
    "minus": '<path d="M5 12h14"/>',
    "fit": '<path d="M3 9V3h6M15 3h6v6m0 6v6h-6M9 21H3v-6"/><rect x="8" y="8" width="8" height="8" rx="1"/>',
    "flip": '<path d="M12 2v20M8 5 2 18h6zm8 0 6 13h-6z"/>',
    "pins": '<circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2"/><path d="M12 1v4m0 14v4M1 12h4m14 0h4"/>',
    "board": '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M8 8h4v4h4m-4 0v5"/><circle cx="7" cy="8" r="1"/><circle cx="17" cy="12" r="1"/>',
    "gear": '<path d="M3 7h5m4 0h9M3 17h9m4 0h5"/><circle cx="10" cy="7" r="2"/><circle cx="14" cy="17" r="2"/>',
    "chart": '<path d="M3 3v17h18M6 13h3V6h4v10h4v-6h4"/>',
    "help": '<circle cx="12" cy="12" r="9"/><path d="M9.3 9a2.8 2.8 0 1 1 4.5 2.2Q12 12.4 12 14m0 3h.01"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-11v1"/>',
    "probe": '<path d="m4 20 5-5m-2-2 4 4L21 7l-4-4zM3 21l1-1"/>',
    "disclosure": '<path d="m9 6 6 6-6 6"/>',
    "chevron": '<path d="m6 9 6 6 6-6"/>',
    "heat": '<path d="M9 14V5a3 3 0 0 1 6 0v9a5 5 0 1 1-6 0M12 8v9M18 5h3m-3 4h2"/>',
    "logo": '<rect x="1" y="1" width="22" height="22" rx="6" fill="#008c7b" stroke="none"/>'
    '<path d="M17 6H9L6 9l3 3h6l3 3-3 3H7" stroke="white" stroke-width="2.1"/>'
    '<circle cx="17" cy="6" r="1.8" fill="#a4f4d9" stroke="none"/><circle cx="7" cy="18" r="1.8" fill="#a4f4d9" stroke="none"/>',
}


def icon(name, color=None):
    if color is None:
        color = colors()["ink"]
    data = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'
        + ICONS[name].replace("currentColor", color)
        + "</svg>"
    )
    pix = QPixmap(96, 96)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    QSvgRenderer(data.encode()).render(p)
    p.end()
    return QIcon(pix)


def theme(app, dark=None):
    if dark is None:
        dark = os.environ.get("SIMULFORM_THEME", "light") == "dark"
    app.dark = dark
    if not hasattr(app, "icon_cache"):
        app.setStyle("Fusion")
    if sys.platform.startswith("win") and not QFontDatabase.families():
        for file in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "segoeuib.ttf"):
            QFontDatabase.addApplicationFont(
                os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", file)
            )
    families = QFontDatabase.families()
    chosen = next(
        (
            name
            for name in ["Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans CJK SC", "WenQuanYi Micro Hei"]
            if name in families
        ),
        app.font().family(),
    )
    font = QFont(chosen)
    font.setPixelSize(13)
    app.setFont(font)
    app.setWindowIcon(icon("logo"))
    if not hasattr(app, "icon_cache"):
        app.icon_cache = QTemporaryDir()
    from PySide6.QtGui import QTransform

    for name, flip in [("up", 180), ("down", 0)]:
        pic = icon("chevron", colors()["muted"]).pixmap(16, 16)
        pic.transformed(QTransform().rotate(flip)).save(app.icon_cache.filePath(name + ".png"))
    icon("check", "white").pixmap(16, 16).save(app.icon_cache.filePath("check.png"))
    apply_colors(app, app.icon_cache.path())
    for w in app.allWidgets():
        if isinstance(w, QPushButton) and w.property("sfIcon"):
            set_glyph(w, w.property("sfIcon"))
        if isinstance(w, QLabel) and w.property("sfGlyph"):
            w.setPixmap(
                icon(w.property("sfGlyph"), colors()[w.property("sfTint")]).pixmap(
                    w.property("sfSize"), w.property("sfSize")
                )
            )


def set_glyph(w, code):
    w.setProperty("sfIcon", code)
    tint = {
        "primary": "white",
        "danger": "white",
        "secondary": colors()["markink"],
        "mini": colors()["muted"],
        "tool": colors()["muted"],
    }.get(w.objectName())
    w.setIcon(icon(code, tint))


def glyph(code, tint="muted", size=17):
    w = label("")
    w.setProperty("sfGlyph", code)
    w.setProperty("sfTint", tint)
    w.setProperty("sfSize", size)
    w.setPixmap(icon(code, colors()[tint]).pixmap(size, size))
    w.setFixedSize(size, size)
    w.setAttribute(Qt.WA_TransparentForMouseEvents)
    return w


def state(w, name, value):
    if w.property(name) != value:
        w.setProperty(name, value)
        w.style().unpolish(w)
        w.style().polish(w)
        w.update()


def label(text, name="", wrap=False):
    w = QLabel(str(text))
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(name)
    w.setWordWrap(wrap)
    return w


def pane(name="pane"):
    w = QFrame()
    w.setObjectName(name)
    return w


def divider(vertical=False):
    w = pane("line")
    if vertical:
        w.setFixedWidth(1)
    else:
        w.setFixedHeight(1)
    return w


def layout(parent=None, *, row=False, margin=0, spacing=8):
    l = QHBoxLayout(parent) if row else QVBoxLayout(parent)
    if isinstance(margin, int):
        margin = (margin,) * 4
    l.setContentsMargins(*margin)
    l.setSpacing(spacing)
    return l


def dialog_form(dialog, width, height, *, margin=18, spacing=12):
    """Keep actions reachable when long forms exceed the available screen height."""
    area = dialog.screen().availableGeometry()
    available = area.height() - 40
    dialog.resize(min(width, area.width() - 40), min(height, available))
    if available >= height:
        body = layout(dialog, margin=margin, spacing=spacing)
        return body, body
    outer = layout(dialog, margin=10, spacing=7)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    surface = pane()
    body = layout(surface, margin=(2, 2, 9, 2), spacing=7)
    scroll.setWidget(surface)
    outer.addWidget(scroll, 1)
    return body, outer


def btn(text="", code="", fn=None, style="", tip="", size=16):
    w = QPushButton(text)
    w.setObjectName(style)
    if code:
        set_glyph(w, code)
        w.setIconSize(QSize(size, size))
    if fn:
        w.clicked.connect(lambda checked=False: fn())
    if text:
        w.setAccessibleName(text)
    if tip:
        w.setToolTip(tip)
        w.setAccessibleName(tip)
    w.setCursor(Qt.PointingHandCursor)
    w.setAutoDefault(False)
    return w


def row(parent, *items, spacing=7):
    l = layout(row=True, spacing=spacing)
    for w in items:
        if w is None:
            l.addStretch()
        elif isinstance(w, tuple):
            l.addWidget(*w)
        elif isinstance(w, str):
            l.addWidget(label(w))
        else:
            l.addWidget(w)
    parent.addLayout(l)
    return l


class _ReadingTable(QTableWidget):
    """Keep full numeric readings visible, even when the window is narrower than the table."""

    _widths = ()

    def fit_readings(self, rows):
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        measure = self.fontMetrics().horizontalAdvance
        widths = [max(42, header.sectionSizeHint(j)) for j in range(self.columnCount())]
        # Qt's default content sizing samples only part of a large board. A tiny
        # current near the end of the list may be the only one with an exponent.
        for row in rows:
            for j, value in enumerate(row):
                widths[j] = max(widths[j], min(360, measure(str(value)[:80]) + 20))
        self._widths = widths
        self._fit_viewport()

    def _fit_viewport(self):
        widths = self._widths
        if not widths:
            return
        available = self.viewport().width()
        if max(widths) * len(widths) <= available:
            widths = [0] * len(widths)
        extra, remainder = divmod(max(0, available - sum(widths)), len(widths))
        for j, width in enumerate(widths):
            self.setColumnWidth(j, width + extra + int(j < remainder))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_viewport()


def table(cols):
    # Grids with dynamic headers (events, statistics and sweeps) size their own columns.
    t = _ReadingTable(0, len(cols)) if cols else QTableWidget()
    t.setHorizontalHeaderLabels(cols)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(32)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.horizontalHeader().setMinimumSectionSize(42)
    t.setShowGrid(False)
    t.setWordWrap(False)
    return t


def fill_table(t, rows):
    t.setUpdatesEnabled(False)
    t.setRowCount(len(rows))
    for i, values in enumerate(rows):
        for j, v in enumerate(values):
            item = QTableWidgetItem(str(v))
            item.setTextAlignment(Qt.AlignCenter)
            item.setToolTip(str(v))
            t.setItem(i, j, item)
    if isinstance(t, _ReadingTable) and t.editTriggers() == QAbstractItemView.NoEditTriggers:
        t.fit_readings(rows)
    t.setUpdatesEnabled(True)


def number(v=0, lo=0, hi=1.0e6, units="", dec=3, step=0.1):
    w = QDoubleSpinBox()
    w.setDecimals(dec)
    w.setRange(lo, hi)
    w.setValue(v)
    w.setSingleStep(step)
    w.setKeyboardTracking(False)
    w.setAlignment(Qt.AlignRight)
    w.setSuffix(units)
    return w
