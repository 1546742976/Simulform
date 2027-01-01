"""Project-owned, immutable test fixtures. The PCB and DC operating cases remain untouched."""

from __future__ import annotations

from dataclasses import dataclass, replace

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


@dataclass(frozen=True)
class Circuit:
    net: str
    reference: str = ""
    source: str = ""
    drive: Drive | None = None
    loads: tuple[tuple[str, Load], ...] = ()

    @property
    def count(self):
        return int(self.drive is not None) + len(self.loads)

    def item(self, pin, role):
        if role == "source":
            return self.drive if self.source == pin else None
        return dict(self.loads).get(pin)

    def connect(self, pad, item, reference=None):
        if not usable(pad) or pad.net != self.net:
            raise DesignError("请选择当前网络上有铜面的电气焊盘")
        item.validate()
        if isinstance(item, Drive):
            if self.source and self.source != pad.ident:
                raise DesignError("此网络已有信号源，移除原信号源后才能更换焊盘")
            return replace(
                self,
                source=pad.ident,
                drive=item,
                reference=self.reference if reference is None else reference,
            )
        loads = dict(self.loads)
        loads[pad.ident] = item
        return replace(self, loads=tuple(loads.items()))

    def remove(self, pin, role):
        if role == "source" and pin == self.source:
            return replace(self, source="", drive=None)
        if role == "load":
            return replace(self, loads=tuple(t for t in self.loads if t[0] != pin))
        return self

    def validate(self, board):
        if not self.count or not isinstance(self.net, str) or self.net not in board.nets:
            raise DesignError("焊盘激励缺少有效信号网络")
        if not isinstance(self.reference, str) or (
            self.reference and (self.reference == self.net or self.reference not in board.nets)
        ):
            raise DesignError("请选择与信号网络不同的参考地")
        if not isinstance(self.source, str) or bool(self.source) != (self.drive is not None):
            raise DesignError("焊盘信号源配置不完整")
        if len(dict(self.loads)) != len(self.loads):
            raise DesignError("焊盘负载重复")
        pairs = list(self.loads)
        if self.drive:
            pairs.append((self.source, self.drive))
        for key, item in pairs:
            pin = board.by_id.get(key)
            if not usable(pin) or pin.net != self.net:
                raise DesignError(f"焊盘与信号网络不匹配，请检查 {key}")
            item.validate()

    def data(self):
        return dict(
            net=self.net,
            reference=self.reference,
            source=self.source,
            drive=self.drive.data() if self.drive else None,
            loads=[dict(pad=pin, load=item.data()) for pin, item in self.loads],
        )

    @classmethod
    def from_data(cls, row, board):
        if not isinstance(row, dict) or not isinstance(row.get("loads"), list):
            raise DesignError("焊盘激励格式错误")
        if len(row["loads"]) > MAX_PORTS:
            raise DesignError("焊盘负载过多")
        drive = row["drive"]
        circuit = cls(
            net=row["net"],
            reference=row["reference"],
            source=row["source"],
            drive=Drive.from_data(drive) if drive is not None else None,
            loads=tuple((record["pad"], Load.from_data(record["load"])) for record in row["loads"]),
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
            or raw["version"] != 1
            or not isinstance(raw.get("nets"), list)
            or len(raw["nets"]) > MAX_PORTS
        ):
            raise DesignError("不支持此焊盘激励配置")
        out = {}
        for row in raw["nets"]:
            circuit = Circuit.from_data(row, project.board)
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
    for c in setup.values():
        if c.count:
            c.validate(project.board)
            rows.append(c.data())
    if rows:
        project.analysis[KEY] = dict(version=1, nets=rows)
    else:
        project.analysis.pop(KEY, None)
