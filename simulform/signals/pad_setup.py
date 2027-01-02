"""Immutable sources, loads and their individual PCB return contacts."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import dist

from ..board import DesignError, Pad
from ..project import is_return
from .pad_stimulus import Drive, Load

KEY = "pad_signals"
MAX_PORTS = 64


def usable(pad):
    return (
        isinstance(pad, Pad)
        and bool(pad.net and pad.layers)
        and (not pad.drill or pad.plated)
        and any(not pad.outer(k).is_empty for k in pad.layers)
    )


def default_reference(board, net):
    grounds = [k for k in board.nets if k != net and (is_return(k) or k == "地")]
    if len(grounds) == 1:
        return grounds[0]
    return next((k for k in grounds if k.upper() == "GND"), "")


def return_pad(board, circuit, pin_id, role):
    """Prefer the nearest return on this component, otherwise the nearest on the board.

    Selection is geometric. The copper solver independently verifies the connection.
    Never reassign an explicitly chosen ground to hide a disconnected return.
    """
    if not circuit.physical or not circuit.reference:
        return None
    if chosen := circuit.return_id(pin_id, role):
        pad = board.by_id.get(chosen)
        return pad if usable(pad) and pad.net == circuit.reference else None
    contact = board.by_id[pin_id]
    candidates = (p for p in board.pads if p.net == circuit.reference and p.layers)

    def rank(p):
        return (not (contact.ref and contact.ref == p.ref), dist(p.pos, contact.pos), p.ident)

    return next((p for p in sorted(candidates, key=rank) if usable(p)), None)


@dataclass(frozen=True)
class Circuit:
    net: str
    reference: str = ""
    sources: tuple[tuple[str, Drive], ...] = ()
    loads: tuple[tuple[str, Load], ...] = ()
    physical: bool = False
    # Key by pad AND role. A driver and a receiver may share a positive lead
    # without sharing the same return connector.
    returns: tuple[tuple[str, str, str], ...] = ()

    @property
    def count(self):
        return len(self.sources) + len(self.loads)

    @property
    def source(self):
        """First driver sets the voltage datum, not a priority between drives."""
        return self.sources[0][0] if self.sources else ""

    @property
    def drive(self):
        return self.sources[0][1] if self.sources else None

    def ports(self):
        for pin, item in self.sources:
            yield pin, "source", item
        for pin, item in self.loads:
            yield pin, "load", item

    def item(self, pin, role):
        return dict(self.sources if role == "source" else self.loads).get(pin)

    def return_id(self, pin_id, role):
        return next((r for p, k, r in self.returns if (p, k) == (pin_id, role)), "")

    def with_reference(self, reference, physical):
        saved = self.returns if reference == self.reference else ()
        return replace(self, reference=reference, physical=physical, returns=saved)

    def with_return(self, pin_id, role, return_id):
        if role not in ("source", "load") or self.item(pin_id, role) is None:
            raise DesignError("请先在焊盘上添加信号源或负载")
        if not isinstance(return_id, str):
            raise DesignError("回流焊盘编号无效")
        pins = {(p, k): r for p, k, r in self.returns}
        if return_id:
            pins[pin_id, role] = return_id
        else:
            pins.pop((pin_id, role), None)
        return replace(self, returns=tuple(sorted((p, k, r) for (p, k), r in pins.items())))

    def connect(self, pad, item, reference=None):
        if not usable(pad) or pad.net != self.net:
            raise DesignError("请选择当前网络上有铜面的电气焊盘")
        if not isinstance(item, (Drive, Load)):
            raise DesignError("请选择信号源或负载")
        item.validate()
        circuit = self if reference is None else self.with_reference(reference, self.physical)
        key = "sources" if isinstance(item, Drive) else "loads"
        entries = dict(getattr(self, key))
        entries[pad.ident] = item
        return replace(circuit, **{key: tuple(entries.items())})

    def remove(self, pin, role):
        if role not in ("source", "load") or not self.item(pin, role):
            return self
        key = "sources" if role == "source" else "loads"
        return replace(
            self.with_return(pin, role, ""),
            **{key: tuple(entry for entry in getattr(self, key) if entry[0] != pin)},
        )

    def validate(self, board):
        if not self.count or not isinstance(self.net, str) or self.net not in board.nets:
            raise DesignError("焊盘激励缺少有效信号网络")
        if (
            type(self.physical) is not bool
            or not isinstance(self.reference, str)
            or (self.reference and (self.reference == self.net or self.reference not in board.nets))
        ):
            raise DesignError("请选择与信号网络不同的回流网络")
        seen = set()
        for pin, role, item in self.ports():
            if not isinstance(pin, str) or not pin:
                raise DesignError("焊盘编号无效")
            if (pin, role) in seen:
                raise DesignError("同一焊盘的信号源或负载重复")
            seen.add((pin, role))
            pad = board.by_id.get(pin)
            if not usable(pad) or pad.net != self.net:
                raise DesignError(f"焊盘与信号网络不匹配，请检查 {pin}")
            if not isinstance(item, Drive if role == "source" else Load):
                raise DesignError("焊盘激励类型无效")
            item.validate()
        for pin, role, key in self.returns:
            pad = board.by_id.get(key)
            if (pin, role) not in seen or not usable(pad) or pad.net != self.reference:
                raise DesignError(f"回流焊盘不在指定网络上，请检查 {key}")
            seen.remove((pin, role))

    def data(self):
        return dict(
            net=self.net,
            reference=self.reference,
            physical=self.physical,
            sources=[
                dict(pad=p, drive=item.data(), return_pad=self.return_id(p, "source"))
                for p, item in self.sources
            ],
            loads=[
                dict(pad=p, load=item.data(), return_pad=self.return_id(p, "load"))
                for p, item in self.loads
            ],
        )

    @classmethod
    def from_data(cls, row, board, version=2):
        if not isinstance(row, dict) or not isinstance(row.get("loads"), list):
            raise DesignError("焊盘激励格式错误")
        if version == 1:
            # v0.9 treated even a named reference plane as an ideal return.
            pin, drive = row["source"], row["drive"]
            if (
                not isinstance(pin, str)
                or bool(pin) != (drive is not None)
                or "sources" in row
                or "physical" in row
            ):
                raise DesignError("旧版焊盘信号源配置不完整")
            sources = [dict(pad=pin, drive=drive)] if pin else []
            physical = False
        else:
            if "drive" in row or "source" in row or not isinstance(row.get("sources"), list):
                raise DesignError("多源焊盘配置无效")
            sources, physical = row["sources"], row["physical"]
        if len(sources) + len(row["loads"]) > MAX_PORTS:
            raise DesignError("焊盘信号源和负载过多")
        assignments = []
        for role, entries in (("source", sources), ("load", row["loads"])):
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("return_pad", ""), str):
                    raise DesignError("回流焊盘设置无效")
                if version == 1 and "return_pad" in entry:
                    raise DesignError("旧版焊盘配置不支持独立回流焊盘")
                if entry.get("return_pad"):
                    assignments.append((entry["pad"], role, entry["return_pad"]))
        circuit = cls(
            net=row["net"],
            reference=row["reference"],
            physical=physical,
            sources=tuple((entry["pad"], Drive.from_data(entry["drive"])) for entry in sources),
            loads=tuple((entry["pad"], Load.from_data(entry["load"])) for entry in row["loads"]),
            returns=tuple(sorted(assignments)),
        )
        circuit.validate(board)
        return circuit


def circuits(project):
    """Validate even manually edited projects before they can be used in a solve."""
    raw = project.analysis.get(KEY)
    if raw is None:
        return {}
    try:
        if (
            not isinstance(raw, dict)
            or type(raw.get("version")) is not int
            or raw["version"] not in (1, 2)
            or not isinstance(raw.get("nets"), list)
            or len(raw["nets"]) > MAX_PORTS
        ):
            raise DesignError("不支持此焊盘激励配置")
        out = {}
        for row in raw["nets"]:
            circuit = Circuit.from_data(row, project.board, raw["version"])
            if circuit.net in out:
                raise DesignError(f"{circuit.net} 的焊盘激励配置重复")
            out[circuit.net] = circuit
        if sum(q.count for q in out.values()) > MAX_PORTS:
            raise DesignError(f"每个工程最多放置 {MAX_PORTS} 个信号源与负载")
        return out
    except (KeyError, TypeError, AttributeError, OverflowError, IndexError) as e:
        raise DesignError("焊盘激励配置不完整或数据类型错误") from e


def store(project, setup):
    """Replace instead of mutating nested data shared with a running board worker."""
    if sum(q.count for q in setup.values()) > MAX_PORTS:
        raise DesignError(f"每个工程最多放置 {MAX_PORTS} 个信号源与负载")
    rows = []
    for name, c in setup.items():
        if c.count:
            if name != c.net:
                raise DesignError("焊盘配置与所在网络不符")
            c.validate(project.board)
            rows.append(c.data())
    if rows:
        project.analysis[KEY] = dict(version=2, nets=rows)
    else:
        project.analysis.pop(KEY, None)
