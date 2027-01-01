"""Add non-destructive test sources and loads directly on real PCB pads."""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import QObject, QPointF
from PySide6.QtWidgets import QMenu

from ..board import DesignError, Pad
from ..signals.pad_setup import KEY, Circuit, circuits, default_reference, store, usable
from ..signals.pad_stimulus import Drive, Load
from ..signals.report import PALETTE
from .style import icon

ROLES = {"source": "信号源", "load": "负载"}


class PadControls(QObject):
    """Coordinate an editable pad and the board without changing terminal picking."""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.view = owner.view
        self.waves = owner.waves
        self.groups = {}
        self.editor = None
        self.active = None
        self.field = None
        self.popup = QMenu(owner)
        self.view.portRequested.connect(self.request)
        self.menu = QMenu("焊盘信号源与负载", owner)
        self.menu.aboutToShow.connect(lambda: self.populate(self.menu))

    @property
    def board(self):
        return self.owner.project.board

    def install(self):
        self.popup.hide()
        self.active = None
        self.field = None
        if self.editor:
            self.editor.hide()
        self.groups = circuits(self.owner.project)

    def begin(self, role, field=None):
        if self.owner.reader:
            return
        self.owner.editor.cancel_pick()
        self.waves.show_split(True)
        self.view.port_mode = role
        self.field = field
        self.view.setFocus()
        self.owner.message(f"请点选放置{ROLES[role]}的焊盘，按 Esc 取消")
        self.waves.refresh_status()

    def cancel_pick(self):
        if self.view.port_mode:
            self.owner.message("已取消放置，右键焊盘可添加信号源或负载")
        self.field = None
        self.view.port_mode = ""
        self.waves.refresh_status()

    def close_editor(self):
        self.active = None
        if self.editor:
            self.editor.hide()
        self.owner.adapt_layout()
        self.waves.markers()
        self.view.setFocus()
        self.owner.message("点焊盘查看波形，右键添加信号源或负载")

    def show_editor(self, pad, role, field=None):
        if not self.editor:
            from .pad_editor import PadEditor

            self.editor = PadEditor(self.owner)
            self.editor.hide()
            self.editor.setMinimumWidth(286)
            self.editor.setMaximumWidth(410)
            self.editor.changed.connect(self.update_value)
            self.editor.closeRequested.connect(self.close_editor)
            self.editor.removeRequested.connect(self.remove_active)
            self.owner.split.addWidget(self.editor)
            self.owner.split.setStretchFactor(3, 0)
        circuit = self.groups[pad.net]
        item = circuit.item(pad.ident, role)
        if item is None:
            return
        opening = self.active is None or self.editor.isHidden()
        self.active = pad, role
        self.owner.focus_mode = False
        self.editor.edit(pad, item, ["", *(k for k in self.board.nets if k != pad.net)], circuit.reference)
        self.owner.adapt_layout()
        if opening:
            self.owner.split.setSizes([0, max(320, self.owner.split.width() - 306), 0, 304])
        self.waves.markers()
        self.view.reveal_wave_marker()
        self.response()
        self.owner.message(f"{pad.name}  ·  修改{ROLES[role]}参数后自动更新波形    Ctrl+S 保存工程")
        if field:
            self.editor.focus_field(field)

    def response(self):
        if not self.active:
            return
        pad, role = self.active
        panel = self.waves
        if panel.source.currentData() not in ("auto", "pads"):
            self.editor.response(hint="切到自动匹配查看响应")
            return
        if panel.queued or panel.job or panel.pending_edit:
            self.editor.response(hint="正在更新焊盘响应…")
            return
        for n, point in panel.points.items():
            if point.obj is not pad or point.layer != self.board.terminal_layer(pad):
                continue
            reading = panel.readings.get(n)
            if not reading:
                break
            info = reading.capture.info if reading.capture else {}
            self.editor.response(n, info.get("response", {}).get(f"{n}.{role}"), reading.reason)
            return
        self.editor.response(
            hint="8 个测点已满，移除一个再点此焊盘"
            if len(panel.points) >= len(PALETTE)
            else "点选此焊盘查看端口响应"
        )

    def follow(self, pad):
        """Clicking a configured pad reopens its editor, without creating another port."""
        if not isinstance(pad, Pad) or self.waves.source.currentData() not in ("auto", "pads"):
            return
        c = self.groups.get(pad.net)
        if c:
            if self.active and self.active[0] is pad:
                return
            for role in ROLES:
                if c.item(pad.ident, role):
                    self.show_editor(pad, role)
                    break

    def active_pad(self):
        spot = self.waves.points.get(self.waves.active)
        return spot.obj if spot and usable(spot.obj) else None

    def use_point(self, role):
        pad = self.active_pad()
        if pad is None:
            self.begin(role)
        else:
            self.place(pad, role)

    def request(self, pad, layer, action, global_position):
        if self.owner.reader or self.owner.editor.picking:
            return
        if action != "menu":
            self.place(pad, action, field=self.field)
            return
        self.cancel_pick()
        menu = self.popup
        menu.clear()
        menu.addSection(f"{pad.name}  ·  {pad.net}".replace("&", "&&"))
        circuit = self.groups.get(pad.net)
        for role, name in ROLES.items():
            item = circuit and circuit.item(pad.ident, role)
            if role == "source" and circuit and circuit.source and not item:
                existing = self.board.by_id[circuit.source]
                label = f"编辑本网络信号源  ·  {existing.name}".replace("&", "&&")
                menu.addAction(icon("power"), label, partial(self.place, existing, role))
                continue
            title = ("编辑" if item else "添加") + name
            title += "\t" + ("Shift + 单击" if role == "source" else "Ctrl + 单击")
            menu.addAction(
                icon("power" if role == "source" else "wire"),
                title,
                partial(self.place, pad, role),
            )
        menu.addSeparator()
        menu.addAction("添加波形测点", partial(self.measure, pad, layer))
        if circuit:
            for role, name in ROLES.items():
                if circuit.item(pad.ident, role):
                    menu.addAction("移除" + name, partial(self.remove, pad, role))
        menu.popup(global_position)

    def measure(self, pad, layer):
        self.waves.show_split(True)
        self.waves.add(pad, layer, pad.pos)
        self.view.reveal_wave_marker()

    def place(self, pad, role, *, field=None):
        if self.owner.reader or not usable(pad) or self.board.by_id.get(pad.ident) is not pad:
            return
        self.cancel_pick()
        panel = self.waves
        current = self.groups.get(pad.net)
        if current is None:
            current = Circuit(pad.net, default_reference(self.board, pad.net))
        if role == "source" and current.source and current.source != pad.ident:
            other = self.board.by_id[current.source]
            self.open_port(other, "source", field)
            self.owner.message(f"{pad.net} 已在 {other.name} 放置信号源。更换位置前请移除原信号源。")
            return
        created = current.item(pad.ident, role) is None
        if created:
            item = Drive() if role == "source" else Load()
            try:
                self.commit(current.connect(pad, item))
            except DesignError as exc:
                self.owner.message(str(exc))
                return
        panel.show_split(True)
        # The package lead and its current sensor are on the component face,
        # even if the user clicked the opposite side of a plated hole.
        panel.add(pad, self.board.terminal_layer(pad), pad.pos, refresh=False)
        self.show_editor(pad, role, field)
        if created or panel.source.currentData() not in ("auto", "pads"):
            panel.ports_edited(pad.net, structural=True)
        else:
            panel.draw()
            if panel.points.keys() - panel.readings.keys():
                panel.schedule()

    def commit(self, circuit):
        fresh = dict(self.groups)
        if circuit.count:
            fresh[circuit.net] = circuit
        else:
            fresh.pop(circuit.net, None)
        store(self.owner.project, fresh)
        self.groups = fresh
        self.owner.dirty = True
        self.owner.title()

    def update_value(self, item, reference):
        if not self.active:
            return
        pad, role = self.active
        if isinstance(item, Drive) != (role == "source"):
            return
        old = self.groups[pad.net]
        try:
            new = old.connect(pad, item, reference)
            if new == old:
                return
            self.commit(new)
        except DesignError as exc:
            self.owner.message(str(exc))
            return
        panel = self.waves
        if not any(p.obj.net == pad.net for p in panel.points.values()) and len(panel.points) < len(
            PALETTE
        ):
            panel.add(pad, self.board.terminal_layer(pad), pad.pos, refresh=False)
            panel.draw()
        panel.ports_edited(pad.net)

    def remove_active(self):
        if self.active:
            self.remove(*self.active)

    def remove(self, pad, role):
        if self.board.by_id.get(pad.ident) is not pad:
            return
        old = self.groups.get(pad.net)
        if not old or not old.item(pad.ident, role):
            return
        self.commit(old.remove(pad.ident, role))
        if self.active and self.active[0] is pad and self.active[1] == role:
            self.close_editor()
        self.waves.ports_edited(pad.net, structural=True)
        self.owner.message(f"已移除 {pad.name} 的{ROLES[role]}，测点保留")

    def ports(self):
        for circuit in self.groups.values():
            if circuit.drive:
                yield self.board.by_id[circuit.source], "source", circuit.drive
            for pin, load in circuit.loads:
                yield self.board.by_id[pin], "load", load

    def open_port(self, pad, role, field=None):
        if self.board.by_id.get(pad.ident) is not pad:
            return
        self.view.selected = pad
        self.view.focus_at(pad.pos, self.board.terminal_layer(pad), pad.net, zoom=1.2)
        self.place(pad, role, field=field)

    def edit_field(self, role, field):
        if self.active and self.active[1] == role:
            self.show_editor(self.active[0], role, field)
            return
        point = self.waves.points.get(self.waves.active)
        for local in (True, False):
            for pad, key, _ in self.ports():
                if key == role and (not local or point and pad.net == point.obj.net):
                    self.open_port(pad, role, field)
                    return
        self.begin(role, field)

    def find_remove(self, role):
        """Quick find locates a destructive control without invoking it."""
        self.edit_field(role, None)
        if self.active and self.active[1] == role:
            self.editor.remove_button.setFocus()

    def populate(self, menu):
        menu.clear()
        menu.addAction(icon("power"), "放置信号源…\tShift + 单击", partial(self.begin, "source"))
        menu.addAction(icon("wire"), "放置负载…\tCtrl + 单击", partial(self.begin, "load"))
        if self.groups:
            menu.addSeparator()
        for pad, role, item in self.ports():
            title = f"{pad.name}  ·  {ROLES[role]}   {item.summary()}".replace("&", "&&")
            menu.addAction(title, partial(self.open_port, pad, role))

    def markers(self, points, markers):
        if not self.groups:
            return []
        tags = {}
        for pad, role, _ in self.ports():
            label = "源" if role == "source" else "载"
            tags[pad.ident] = tags.get(pad.ident, "") + label
        result = []
        for number, pos, layer, tint, active in markers:
            obj = points[number].obj
            tag = tags.pop(obj.ident, "") if isinstance(obj, Pad) else ""
            caption = f"{number} {tag}" if tag else number
            result.append((caption, pos, layer, tint, active))
        for key, text in tags.items():
            pad = self.board.by_id[key]
            layer = self.view.layer if self.view.layer in pad.layers else self.board.terminal_layer(pad)
            tint = "#66e4cc" if "源" in text else "#ffd080"
            result.append((text, pad.pos, layer, tint, bool(self.active and self.active[0] is pad)))
        return result

    def save_probes(self):
        """Keep local measurement positions with an explicitly saved test setup."""
        if not self.groups:
            return
        panel = self.waves
        probes = [
            dict(
                number=n,
                kind=type(p.obj).__name__,
                key=p.obj.ident,
                net=p.obj.net,
                layer=int(p.layer),
                xy=[float(x) for x in p.xy],
                hidden=n in panel.hidden,
                channel=panel.channels.get(n),
            )
            for n, p in panel.points.items()
        ]
        data = self.owner.project.analysis
        editing = [self.active[0].ident, self.active[1]] if self.active else None
        data[KEY] = dict(
            data[KEY],
            probes=probes,
            separate=bool(panel.scope.separate),
            active=panel.active,
            editing=editing,
        )

    def restore_editor(self):
        if not self.groups or not self.waves.points:
            return
        requested = self.owner.project.analysis[KEY].get("editing")
        for pin, role, _ in self.ports():
            if requested == [pin.ident, role]:
                self.show_editor(pin, role)
                break

    def restore_probes(self):
        if not self.groups:
            return
        from math import isfinite

        from shapely import Point

        from ..board import Region
        from ..signals.pointwaves import Spot

        panel = self.waves
        data = self.owner.project.analysis[KEY]
        probes = data.get("probes")
        if probes is None:
            for pad, _, _ in self.ports():
                if len(panel.points) >= len(PALETTE):
                    break
                panel.add(pad, self.board.terminal_layer(pad), pad.pos, refresh=False)
            panel.show_split(True, manual=False)
            panel.draw()
            return
        if not isinstance(probes, list) or len(probes) > len(PALETTE):
            return
        # A display preference may be discarded, never redirect a probe by net name.
        lookup = {(type(obj).__name__, obj.ident): obj for obj in self.view.objects}
        for record in probes:
            try:
                n, layer = record["number"], record["layer"]
                if type(n) is not int or n not in range(1, len(PALETTE) + 1) or n in panel.points:
                    continue
                obj = lookup[record["kind"], record["key"]]
                layers = obj.layers if hasattr(obj, "layers") else (obj.layer,)
                if type(layer) is not int or layer not in layers or obj.net != record["net"]:
                    continue
                x, y = record["xy"]
                if not all(type(v) in (float, int) and isfinite(v) for v in (x, y)):
                    continue
                if isinstance(obj, Pad):
                    shape = obj.outer(layer)
                elif isinstance(obj, Region):
                    shape = obj.geometry
                elif hasattr(obj, "diameter"):
                    shape = Point(obj.pos).buffer(obj.diameter / 2)
                else:
                    shape = obj.shape()
                if not shape.covers(Point(x, y)) or not self.view._wave_target(QPointF(x, y), layer, obj):
                    continue
                panel.points[n] = Spot(n, obj, layer, (x, y))
                if record.get("hidden") is True:
                    panel.hidden.add(n)
                if isinstance(record.get("channel"), str):
                    panel.channels[n] = record["channel"]
            except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
                continue
        if panel.points:
            active = data.get("active")
            panel.active = (
                active if type(active) is int and active in panel.points else next(iter(panel.points))
            )
            if (data.get("separate") is True) != panel.scope.separate:
                panel.toggle_tracks()
            panel.show_split(True, manual=False)
            panel.draw()
