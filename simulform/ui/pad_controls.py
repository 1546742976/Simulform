"""Add non-destructive test sources and loads directly on real PCB pads."""

from __future__ import annotations

from collections import Counter
from functools import partial

from PySide6.QtCore import QObject, QPointF
from PySide6.QtWidgets import QMenu

from ..board import DesignError, Pad
from ..signals.pad_setup import KEY, Circuit, circuits, default_reference, return_pad, store, usable
from ..signals.pad_stimulus import Drive, Load
from ..signals.report import PALETTE
from .style import icon

ROLES = {"source": "信号源", "load": "负载"}
ROUTING = {"port", "physical", "reference", "return_pin", "pick_return"}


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
        self._candidates = {}
        self._return_marker = None
        self._before_return = None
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
        self._candidates.clear()
        self._return_marker = None
        self._before_return = None
        if self.editor:
            self.editor.picking(False)
            self.editor.hide()
        self.groups = circuits(self.owner.project)

    def begin(self, role, field=None):
        if self.owner.reader:
            return
        self.cancel_pick()
        self.owner.editor.cancel_pick()
        self.waves.show_split(True)
        self.view.port_mode = role
        self.field = field
        self.view.setFocus()
        if role in ROLES:
            self.owner.message(f"请点选放置{ROLES[role]}的焊盘，按 Esc 取消")
        self.waves.refresh_status()

    def cancel_pick(self):
        if self.view.port_mode:
            self.owner.message("已取消放置，右键焊盘可添加信号源或负载")
        if self._before_return is not None:
            previous, selected = self._before_return
            self._before_return = None
            self.owner.highlight(previous)
            self.view.selected = selected
            self.editor.picking(False)
        self.field = None
        self.view.port_mode = ""
        self.waves.refresh_status()

    def close_editor(self):
        if self._before_return is not None:
            self.cancel_pick()
        self.active = None
        self._return_marker = None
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
            self.editor.portRequested.connect(self.switch)
            self.editor.physicalChanged.connect(self.change_mode)
            self.editor.returnChanged.connect(self.change_return)
            self.editor.pickReturnRequested.connect(self.pick_return)
            self.editor.measureReturnRequested.connect(self.measure_return)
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
        self.routing()
        self.owner.adapt_layout()
        if opening:
            self.owner.split.setSizes([0, max(320, self.owner.split.width() - 306), 0, 304])
        self.waves.markers()
        self.view.reveal_wave_marker()
        self.response()
        self.owner.message(f"{pad.name}  ·  修改{ROLES[role]}参数后自动更新波形    Ctrl+S 保存工程")
        if field:
            self.editor.focus_field(field)

    def routing(self):
        """List contacts from the actual board. Duplicate pin names remain distinguishable."""
        pad, role = self.active
        group = self.groups[pad.net]
        ports = {}
        names = Counter((self.board.by_id[ident].name, key) for ident, key, _ in group.ports())
        for ident, key, _ in group.ports():
            contact = self.board.by_id[ident]
            name = contact.name if names[contact.name, key] == 1 else f"{contact.name} ({ident})"
            ports[ident, key] = f"{ROLES[key]}  ·  {name}  ·  {pad.net}"
        ref = group.reference
        choices = {}
        if group.physical and ref:
            if ref not in self._candidates:
                contacts = [p for p in self.board.pads if p.net == ref and usable(p)]
                counts = Counter(p.name for p in contacts)
                self._candidates[ref] = {
                    p.ident: p.name if counts[p.name] == 1 else f"{p.name}  ·  {p.ident}" for p in contacts
                }
            choices = self._candidates[ref]
        selected = group.return_id(pad.ident, role)
        auto = return_pad(self.board, group.with_return(pad.ident, role, ""), pad.ident, role)
        self._return_marker = self.board.by_id.get(selected, auto) if group.physical else None
        auto_name = choices[auto.ident] if auto else ""
        self.editor.routing(ports, group.physical, choices, auto_name, selected if group.physical else "")

    def switch(self, ident, role):
        if not self.active:
            return
        pad = self.board.by_id.get(ident)
        if not pad or pad.net != self.active[0].net or not self.groups[pad.net].item(ident, role):
            return
        self.cancel_pick()
        layer = self.board.terminal_layer(pad)
        self.view.selected = pad
        self.owner.picked(pad)
        if layer not in self.view.visible:
            self.view.set_layer(layer)
        self.view.highlight = pad.net
        self.place(pad, role)
        self.view.reveal_wave_marker()

    def pick_return(self):
        if not self.active or self.owner.reader:
            return
        if self._before_return is not None:
            self.cancel_pick()
            return
        pad, role = self.active
        group = self.groups[pad.net]
        if not group.physical or not group.reference:
            self.editor.picking(False)
            self.editor.focus_field("reference")
            return
        self.begin("return")
        self._before_return = self.view.highlight, self.view.selected
        self.owner.highlight(group.reference)
        self.editor.picking(True)
        self.owner.message(
            f"单击 {group.reference} 上的回流焊盘，连接到 {pad.name} 的{ROLES[role]}，按 Esc 取消"
        )

    def measure_return(self):
        """Pin this port's actual negative contact while keeping the source editor open."""
        if self.owner.reader:
            return
        self.cancel_pick()
        if not self.active:
            self.edit_field("source", "return_pin")
        if not self.active:
            return
        pad = self._return_marker
        if not pad or not self.groups[self.active[0].net].sources:
            self.editor.focus_field("return_pin")
            self.owner.message("请先添加信号源并选择板上回流焊盘")
            return
        panel = self.waves
        layer = self.board.terminal_layer(pad)
        existing = next((n for n, pt in panel.points.items() if pt.obj is pad and pt.layer == layer), None)
        if existing is None and len(panel.points) >= len(PALETTE):
            self.owner.message("8 个测点已满，请先移除一个再测回流")
            return
        if panel.source.currentData() not in ("auto", "pads"):
            panel.source.setCurrentIndex(panel.source.findData("pads"))
        if not panel.paired:
            panel.toggle_paired()
        panel.manual.pop(existing, None)
        panel.channels.pop(existing, None)
        self.measure(pad, layer)
        self.owner.message(f"测量 {pad.name} 回流压降和流入铜面的总电流")

    def change_mode(self, physical):
        if self.active:
            old = self.groups[self.active[0].net]
            self._apply(old.with_reference(old.reference, physical))

    def change_return(self, ident):
        if not self.active:
            return
        pad, role = self.active
        group = self.groups[pad.net]
        if not group.physical:
            return
        if ident and ident not in self._candidates.get(group.reference, {}):
            self.owner.highlight(group.reference)
            self.owner.message(f"请选择 {group.reference} 上的电气焊盘，按 Esc 取消")
            return
        self.cancel_pick()
        self._apply(group.with_return(pad.ident, role, ident))
        pin = self._return_marker
        if pin:
            self.owner.message(
                f"{pad.name} {ROLES[role]}   ·   {'手动' if ident else '自动'}回流到 {pin.name}（{pin.net}）"
            )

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
        extra = None
        for n, point in panel.points.items():
            reading = panel.readings.get(n)
            if not reading:
                continue
            info = reading.capture.info if reading.capture else {}
            extra = info.get("port_response", {}).get(role, {}).get(pad.ident) or extra
            if point.obj is not pad or point.layer != self.board.terminal_layer(pad):
                continue
            self.editor.response(n, info.get("response", {}).get(f"{n}.{role}") or extra, reading.reason)
            return
        if extra:
            self.editor.response(metrics=extra)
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
        if action == "return":
            if self._before_return is not None:
                self.change_return(pad.ident)
            return
        if action != "menu":
            self.place(pad, action, field=self.field)
            return
        self.cancel_pick()
        menu = self.popup
        menu.clear()
        menu.addSection(f"{pad.name}  ·  {pad.net}".replace("&", "&&"))
        circuit = self.groups.get(pad.net)
        if self.active:
            current, role = self.active
            group = self.groups[current.net]
            if group.physical and group.reference == pad.net:
                title = f"设为 {current.name} {ROLES[role]}的回流焊盘".replace("&", "&&")
                menu.addAction(icon("pins"), title, partial(self.change_return, pad.ident))
                menu.addSeparator()
        for role, name in ROLES.items():
            item = circuit and circuit.item(pad.ident, role)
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
            current = Circuit(pad.net, default_reference(self.board, pad.net), physical=True)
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
        # A source and load can share the positive pad but use different
        # negative contacts. Keep the selected U/I pair after the editor closes.
        group = self.groups[pad.net]
        point = panel.points.get(panel.active)
        if (
            point
            and point.obj is pad
            and point.layer == self.board.terminal_layer(pad)
            and group.item(pad.ident, "source")
            and group.item(pad.ident, "load")
        ):
            if role == "load":
                panel.channels[panel.active] = "负载电流"
            elif panel.channels.get(panel.active, "").startswith("负载"):
                panel.channels[panel.active] = "源电流"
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
        self._apply(self.groups[pad.net].connect(pad, item, reference))

    def _apply(self, new):
        pad, _ = self.active
        old = self.groups[pad.net]
        if new == old:
            return
        remap = (old.reference, old.physical, old.returns) != (new.reference, new.physical, new.returns)
        try:
            self.commit(new)
        except DesignError as exc:
            self.show_editor(*self.active)
            self.owner.message(str(exc))
            return
        if remap:
            self.cancel_pick()
            self.routing()
            self.waves.markers()
        panel = self.waves
        if not any(p.obj.net == pad.net for p in panel.points.values()) and len(panel.points) < len(
            PALETTE
        ):
            panel.add(pad, self.board.terminal_layer(pad), pad.pos, refresh=False)
            panel.draw()
        panel.ports_edited(pad.net, remap=remap)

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
        elif self.active and self.active[0].net == pad.net:
            self.routing()
        self.waves.ports_edited(pad.net, structural=True)
        self.owner.message(f"已移除 {pad.name} 的{ROLES[role]}，测点保留")

    def ports(self):
        for circuit in self.groups.values():
            for pin, role, item in circuit.ports():
                yield self.board.by_id[pin], role, item

    def open_port(self, pad, role, field=None):
        if self.board.by_id.get(pad.ident) is not pad:
            return
        self.cancel_pick()
        self.view.selected = pad
        self.view.focus_at(pad.pos, self.board.terminal_layer(pad), pad.net, zoom=1.2)
        self.place(pad, role, field=field)

    def edit_field(self, role, field):
        point = self.waves.points.get(self.waves.active)
        group = self.groups.get(point.obj.net) if point else None
        if field in ROUTING:
            if self.active:
                role = self.active[1]
            elif group:
                contact = next((k for pin, k, _ in group.ports() if pin == point.obj.ident), None)
                role = contact or ("source" if group.sources else "load")
            elif self.groups and not any(c.sources for c in self.groups.values()):
                role = "load"
        if self.active and self.active[1] == role:
            self.show_editor(self.active[0], role, field)
            return
        if group and isinstance(point.obj, Pad) and group.item(point.obj.ident, role):
            self.open_port(point.obj, role, field)
            return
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
        if self._return_marker:
            key = self._return_marker.ident
            tags[key] = tags.get(key, "") + "回"
        result = []
        for number, pos, layer, tint, active in markers:
            obj = points[number].obj
            tag = tags.pop(obj.ident, "") if isinstance(obj, Pad) else ""
            caption = f"{number} {tag}" if tag else number
            result.append((caption, pos, layer, tint, active))
        for key, text in tags.items():
            pad = self.board.by_id[key]
            layer = self.view.layer if self.view.layer in pad.layers else self.board.terminal_layer(pad)
            tint = "#b3caff" if text == "回" else "#66e4cc" if "源" in text else "#ffd080"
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
            paired=panel.paired,
            paired_override=panel._paired_override,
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
        default_paired = any(len(group.sources) > 1 for group in self.groups.values())
        panel.paired = data["paired"] if type(data.get("paired")) is bool else default_paired
        panel._paired_override = data.get("paired_override") is True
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
