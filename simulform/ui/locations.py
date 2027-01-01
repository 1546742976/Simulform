"""Exact board references supplement fuzzy commands without ranking every pin per keystroke."""

from collections import defaultdict
from functools import cached_property, partial
from unicodedata import normalize

from ..board import Component, Pad
from .features import BUSY, Feature


def _key(text):
    # J2.1 and J21 are different objects. Retain punctuation and power-rail signs.
    return normalize("NFKC", text.strip()).casefold()


class BoardLocations:
    def __init__(self, window):
        self.window = window
        self.board = window.project.board

    @cached_property
    def by_name(self):
        names = defaultdict(list)
        for part in self.board.components:
            if part.ref and 0 <= part.side < len(self.board.layers):
                names[_key(part.ref)].append(part)
        for pin in self.board.pads:
            if pin.layers and 0 <= self.board.terminal_layer(pin) < len(self.board.layers):
                names[_key(pin.name)].append(pin)
        for net in self.board.nets:
            names[_key(net)].append(net)
        return names

    def __call__(self, query):
        term = _key(query)
        if len(term) < 2:
            return []
        blocked = BUSY if self.window.job or self.window.reader else ""
        matches = []
        for obj in self.by_name.get(term, ()):
            if isinstance(obj, Component):
                title, group, icon = obj.ref, "元件", "chip"
                hint = "  ·  ".join(filter(None, (obj.value, obj.footprint)))
            elif isinstance(obj, Pad):
                title, group, icon = obj.name, "焊盘", "pins"
                x, y = obj.pos
                hint = f"{obj.net}   X {x:.3f}   Y {y:.3f} mm"
            else:
                title, group, icon = obj, "网络", "wire"
                hint = "高亮此网络的走线与焊盘。"
            matches.append(Feature(title, group, partial(self.open, obj), icon, hint, (), blocked=blocked))
        return matches

    def open(self, obj):
        w = self.window
        if w.project.board is not self.board or w.reader or w.job:
            return
        w.editor.cancel_pick()
        if isinstance(obj, Pad):
            w.focus_pin(obj.ident)
        elif isinstance(obj, Component):
            w.view.focus_part(obj)
            w.sel.setText(obj.ref)
            w.sel.setToolTip(obj.ref)
        else:
            w.highlight(obj)
        w.view.setFocus()
