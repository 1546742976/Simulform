"""Desktop colour tokens. Circuit and heat-map colours are fixed physical legends."""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

# Keep roles paired between light and dark. Values are opaque so controls remain
# legible on every surface, including detached drop-downs and native dialogs.
SWATCHES = {
    "base": ("#ffffff", "#18232f"),
    "surface": ("#f4f7fa", "#121b25"),
    "tint": ("#f7f9fb", "#1c2936"),
    "edge": ("#dde5ec", "#2c3a49"),
    "line": ("#ced9e3", "#3b4c5e"),
    "ink": ("#23364e", "#deebf6"),
    "bold": ("#13263f", "#f1f7fa"),
    "muted": ("#4d6278", "#afc1d3"),
    "quiet": ("#546980", "#9eb0c3"),
    "disabled": ("#92a3b4", "#75889c"),
    "hover": ("#edf3f7", "#283a4a"),
    "mark": ("#def4ef", "#153e40"),
    "markink": ("#00675c", "#7de6cb"),
    "teal": ("#007569", "#5cdfc6"),
    "action": ("#007669", "#067368"),
    "active": ("#006155", "#006359"),
    "focus": ("#158072", "#59ceb9"),
    "blue": ("#2364b9", "#89bcff"),
    "violet": ("#7056bc", "#b4a1fd"),
    "orange": ("#aa570d", "#ffb768"),
    "error": ("#af3829", "#ffc4ad"),
    "errorbg": ("#fff0e6", "#4a3129"),
    "warn": ("#935800", "#ffce79"),
    "warnbg": ("#fff4d9", "#48381e"),
    "handle": ("#c6d2dd", "#4a5d71"),
    "ok": ("#076951", "#75debc"),
    "okbg": ("#dff6ec", "#153e35"),
    "badge": ("#eef2f7", "#283647"),
    "bar": ("#99e2d2", "#207c72"),
}


def colors():
    app = QApplication.instance()
    dark = int(bool(getattr(app, "dark", False)))
    return {k: v[dark] for k, v in SWATCHES.items()}


def apply_colors(app, cache):
    c = colors()
    p = QPalette()
    for role, name in [
        (QPalette.Window, "surface"),
        (QPalette.Base, "base"),
        (QPalette.Text, "ink"),
        (QPalette.WindowText, "ink"),
        (QPalette.ButtonText, "ink"),
        (QPalette.Button, "base"),
        (QPalette.BrightText, "bold"),
        (QPalette.AlternateBase, "tint"),
        (QPalette.Highlight, "mark"),
        (QPalette.HighlightedText, "markink"),
        (QPalette.ToolTipBase, "bold"),
        (QPalette.ToolTipText, "base"),
        (QPalette.PlaceholderText, "quiet"),
        (QPalette.Link, "teal"),
        (QPalette.LinkVisited, "violet"),
    ]:
        p.setColor(role, QColor(c[name]))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(c["disabled"]))
    app.setPalette(p)
    css = STYLE.replace("$cache", cache)
    for key in sorted(c, key=len, reverse=True):
        css = css.replace("$" + key, c[key])
    app.setStyleSheet(css)


STYLE = """
QWidget{color:$ink;selection-background-color:$mark;selection-color:$markink}
QMainWindow,QDialog,QMessageBox{background:$surface}
QWidget#pane,QWidget#bar,QWidget#tab,QFrame#pane,QFrame#bar{background:$base}
QFrame#bar{border-bottom:1px solid $edge}
QFrame#line{background:$edge;border:0}
QFrame#strip{background:$tint;border-bottom:1px solid $edge}
QFrame#segment{background:$surface;border:1px solid $edge;border-radius:8px}
QFrame#featureList{background:$base;border:1px solid $line;border-radius:10px}
QLabel#keyCap{font-size:11px;color:$muted;background:$badge;border:1px solid $edge;border-radius:4px;padding:1px 5px}
QLabel#sub[blocked="true"]{color:$warn}
QFrame#well{background:$tint;border:1px solid $edge;border-radius:9px}
QLabel#brand{font-size:19px;font-weight:700;color:$bold}
QLabel#title{font-size:15px;font-weight:650;color:$bold}
QLabel#heading{font-size:14px;font-weight:600;color:$bold}
QLabel#sub{color:$muted;font-size:12px}
QLabel#small{font-size:11px;color:$quiet}
QLabel#shortValue{font-size:16px;font-weight:650;color:$bold}
QLabel#readout{font-size:19px;font-weight:650;color:$bold}
QLabel#tag,QLabel#count,QLabel#badge,QLabel#state{font-size:12px;font-weight:600;color:$muted;background:$badge;border-radius:5px;padding:2px 7px}
QLabel#tag,QLabel#state[status="ok"]{color:$ok;background:$okbg}
QLabel#state[status="warn"]{color:$warn;background:$warnbg}
QLabel#state[status="error"],QLabel#error{color:$error;background:$errorbg;border-radius:5px;padding:3px 7px}
QLabel#state[status="busy"]{color:$teal;background:$mark}
QLabel#count{font-size:11px;border-radius:8px}
QLabel#positive{color:$orange;font-size:13px}
QLabel#return{color:$blue;font-size:13px}
QPushButton{padding:5px 10px;border-radius:6px;background:$base;border:1px solid $line;min-height:21px}
QPushButton:hover{background:$hover;color:$bold;border-color:$focus}
QPushButton:pressed,QPushButton:checked{background:$mark;color:$markink;border-color:$focus}
QPushButton#primary{border:1px solid $action;background:$action;color:white;font-weight:600;padding:7px 16px}
QPushButton#primary:hover{background:$active;border-color:$active}
QPushButton#primary:pressed{background:#034c46}
QPushButton#danger{background:#b94232;color:white;border-color:#b94232}
QPushButton#flat,QPushButton#tool,QPushButton#mini,QPushButton#mode,QPushButton#metric{background:transparent;border:1px solid transparent;padding:5px 8px}
QPushButton#tool{padding:4px 6px;min-height:20px}
QPushButton#mini{padding:2px 5px;min-height:20px;font-size:12px;color:$muted}
QPushButton#metric{padding:0px;text-align:left}
QPushButton#mode{padding:3px 10px;min-height:22px;color:$muted;border-radius:6px}
QPushButton#flat:hover,QPushButton#mini:hover,QPushButton#tool:hover,QPushButton#mode:hover,QPushButton#metric:hover{background:$hover;color:$bold}
QPushButton#flat:checked,QPushButton#tool:checked,QPushButton#mini:checked{background:$mark;color:$markink}
QPushButton#mode:checked{background:$action;border-color:$action;color:white;font-weight:600}
QPushButton#mode:checked:hover{background:$active}
QPushButton#select{text-align:left;padding:4px 8px;background:$tint;border-color:$edge}
QPushButton#select:hover{border-color:$focus;background:$hover}
QPushButton#metric:checked{background:$mark;border-color:$focus}
QPushButton#fold,QPushButton#fold:checked{background:transparent;color:$bold;border:1px solid transparent;padding:3px 4px;font-weight:600}
QPushButton#fold:hover{background:$hover}
QPushButton#fold:focus,QPushButton#fold:pressed{border-color:$focus}
QPushButton#metric:pressed,QPushButton#flat:pressed,QPushButton#tool:pressed,QPushButton#mini:pressed,QPushButton#select:pressed{background:$mark;color:$markink;border-color:$focus}
QPushButton#select:checked{background:$mark;border-color:$teal}
QPushButton#secondary{background:$mark;color:$markink;border:1px solid $edge;font-weight:600;padding:7px 10px}
QPushButton#secondary:hover{border-color:$focus}
QPushButton#mode:disabled,QPushButton#flat:disabled,QPushButton#mini:disabled,QPushButton#tool:disabled{color:$disabled}
QPushButton:disabled,QLineEdit:disabled,QComboBox:disabled,QDoubleSpinBox:disabled,QPushButton#secondary:disabled{color:$disabled;border-color:$edge;background:$tint}
QPushButton#primary:disabled{background:$handle;border-color:$handle;color:$base}
QPushButton:focus,QPushButton#flat:focus,QPushButton#mini:focus,QPushButton#tool:focus,QPushButton#mode:focus,QPushButton#select:focus,QPushButton#secondary:focus,QPushButton#metric:focus{border-color:$focus}
QPushButton#primary:focus,QPushButton#mode:checked:focus{border:1px solid #52edcc}
QLineEdit,QDoubleSpinBox,QSpinBox,QComboBox,QPlainTextEdit,QTextEdit,QTextBrowser{border:1px solid $line;border-radius:6px;background:$base;padding:5px 8px;min-height:20px}
QLineEdit#search{background:$tint;border-color:$line;placeholder-text-color:$quiet}
QLineEdit:hover,QComboBox:hover,QDoubleSpinBox:hover,QSpinBox:hover,QLineEdit#search:hover{border-color:$handle}
QLineEdit:focus,QComboBox:focus,QDoubleSpinBox:focus,QSpinBox:focus,QPlainTextEdit:focus,QLineEdit#search:focus,QTextEdit:focus{border-color:$focus;background:$base}
QComboBox QAbstractItemView{background:$base;border:1px solid $line;padding:4px;outline:none}
QComboBox QAbstractItemView::item{min-height:26px}
QComboBox::drop-down{border:none;width:23px}
QComboBox::down-arrow{image:url("$cache/down.png");width:14px;height:14px}
QDoubleSpinBox::up-button,QDoubleSpinBox::down-button,QSpinBox::up-button,QSpinBox::down-button{width:19px;border:0}
QDoubleSpinBox::up-arrow,QSpinBox::up-arrow{image:url("$cache/up.png");width:12px;height:12px}
QDoubleSpinBox::down-arrow,QSpinBox::down-arrow{image:url("$cache/down.png");width:12px;height:12px}
QCheckBox{spacing:7px}
QCheckBox::indicator{width:14px;height:14px;border:1px solid $line;border-radius:4px;background:$base}
QCheckBox::indicator:checked{background:$action;image:url("$cache/check.png");border-color:$action}
QCheckBox::indicator:hover,QCheckBox::indicator:focus{border-color:$teal}
QCheckBox:disabled,QLabel:disabled{color:$disabled}
QAbstractItemView{background:$base;border:0;outline:none;alternate-background-color:$tint}
QTableView::item{padding:1px 4px;border-bottom:1px solid $edge}
QListWidget::item{border-radius:5px;padding:6px 7px}
QListWidget::item:hover,QTableView::item:hover{background:$hover}
QTableView::item:selected,QListWidget::item:selected{background:$mark;color:$markink}
QAbstractItemView::item:focus{border:1px solid $focus}
QHeaderView{background:$surface}
QHeaderView::section{border:0;border-bottom:1px solid $edge;padding:6px 4px;color:$muted;background:$tint;font-weight:500;font-size:12px}
QSplitter::handle{background:$edge}
QSplitter::handle:hover{background:$teal}
QTabWidget::pane{border:0;border-top:1px solid $edge;background:$base}
QTabBar::tab{padding:10px 10px;margin:0 2px;background:transparent;color:$muted;border-bottom:2px solid transparent}
QTabBar::tab:selected{color:$teal;font-weight:600;border-bottom:2px solid $teal}
QTabBar::tab:hover{background:$tint}
QTabBar:focus{border-top:1px solid $teal}
QScrollArea{border:none;background:transparent}
QScrollBar:vertical{background:transparent;width:9px;border:none;margin:0}
QScrollBar:horizontal{background:transparent;height:9px;border:none;margin:0}
QScrollBar::handle{background:$handle;border-radius:4px;min-height:24px;min-width:24px}
QScrollBar::handle:hover{background:$quiet}
QScrollBar::add-line,QScrollBar::sub-line{width:0;height:0}
QScrollBar::add-page,QScrollBar::sub-page{background:transparent}
QStatusBar{background:$tint;border-top:1px solid $edge;color:$muted;min-height:26px;padding:0 8px}
QStatusBar::item{border:none}
QToolTip{background:#17344a;border:1px solid #335064;padding:5px;color:#f8ffff}
QMenu{background:$base;border:1px solid $line;padding:5px}
QMenu::item{padding:8px 24px;border-radius:5px}
QMenu::item:disabled{color:$disabled}
QMenu::item:selected{background:$mark;color:$markink}
QMenu::separator{height:1px;background:$edge;margin:4px}
QProgressBar{height:3px;border:none;background:$edge}
QProgressBar::chunk{background:$teal}
"""
