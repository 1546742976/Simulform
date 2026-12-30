"""Electrical terminals, operating conditions and explicit vs estimated inputs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from math import isfinite

import numpy as np

from .board import Board, DesignError

Pins = tuple[str, ...]


@dataclass
class Source:
    positive: Pins
    negative: Pins
    volts: float = 5.0


@dataclass
class Load:
    name: str
    positive: Pins
    negative: Pins
    amps: float
    distribution: str = "bonded"  # bonded metal vs equal current per pad


@dataclass
class Link:
    """A real two-pin series component or deliberate cable connection."""

    name: str
    a: str
    b: str
    ohms: float


@dataclass
class Heat:
    ref: str
    watts: float


@dataclass
class Settings:
    precise: bool = False
    mesh_mm: float = 0.45
    temperature_c: float = 20.0
    copper_um: list[float | None] = field(default_factory=list)
    gaps_mm: list[float | None] = field(default_factory=list)
    board_mm: float | None = None
    plating_um: float | None = None
    rho20: float | None = None  # ohm metres at 20 C
    tcr: float | None = None
    thermal: bool = False
    thermal_mm: float = 1.0
    h_top: float | None = None
    h_bottom: float | None = None
    k_board: float | None = None
    k_copper: float | None = None
    airflow: str = "自然对流"
    max_iterations: int = 20
    tolerance_c: float = 0.02

    def check_format(self, layers=None):
        """Validate input types before formatting values or doing arithmetic."""
        if not all(isinstance(x, bool) for x in (self.thermal, self.precise)):
            raise DesignError("温升和仿真模式只能为开或关")
        if not isinstance(self.airflow, str):
            raise DesignError("散热条件应为文字")
        if type(self.max_iterations) is not int:
            raise DesignError("最大迭代次数应为整数")
        for key, label in (
            ("mesh_mm", "电网格步长"),
            ("temperature_c", "工作温度"),
            ("thermal_mm", "热网格步长"),
            ("tolerance_c", "热收敛阈值"),
            ("board_mm", "板厚"),
            ("plating_um", "孔铜厚"),
            ("rho20", "铜电阻率"),
            ("tcr", "温度系数"),
            ("h_top", "顶面换热"),
            ("h_bottom", "底面换热"),
            ("k_board", "基板导热"),
            ("k_copper", "铜导热"),
        ):
            value = getattr(self, key)
            if value is None and key not in ("mesh_mm", "temperature_c", "thermal_mm", "tolerance_c"):
                continue
            if not _finite(value):
                raise DesignError(f"{label}（{key}）应填写有限数值")
        for values, name, offset in ((self.copper_um, "铜厚", 0), (self.gaps_mm, "介质厚度", 1)):
            if not isinstance(values, list) or not all(x is None or _finite(x) for x in values):
                raise DesignError(name + "应为数值列表，可用 null 表示留空")
            if layers is not None and any(x is not None for x in values[layers - offset :]):
                raise DesignError(f"{name}超出板图的 {layers} 层范围，请核对层叠")


@dataclass
class Scenario:
    name: str
    source: Source
    loads: list[Load]
    links: list[Link] = field(default_factory=list)
    settings: Settings = field(default_factory=Settings)
    heat: list[Heat] = field(default_factory=list)
    probes: list[str] = field(default_factory=list)

    def data(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        def pair(ctor, row):
            for k in ("positive", "negative"):
                if not isinstance(row[k], (tuple, list)) or not all(isinstance(i, str) for i in row[k]):
                    raise DesignError("端子必须是焊盘编号列表")
            return ctor(**{**row, "positive": tuple(row["positive"]), "negative": tuple(row["negative"])})

        if not isinstance(d, dict):
            raise DesignError("工况配置应为对象")
        for key in ("loads", "links", "heat", "probes"):
            if key in d and not isinstance(d[key], list):
                raise DesignError(f"工况中的 {key} 应为列表")
        try:
            case = cls(
                d["name"],
                pair(Source, d["source"]),
                [pair(Load, q) for q in d["loads"]],
                [Link(**q) for q in d.get("links", [])],
                Settings(**d.get("settings", {})),
                [Heat(**q) for q in d.get("heat", [])],
                list(d.get("probes", [])),
            )
        except (KeyError, TypeError) as ex:
            raise DesignError(f"工况配置不完整 ({ex})") from ex
        labels = [case.name, *(q.name for q in case.loads), *(q.name for q in case.links)]
        if not all(isinstance(s, str) and s.strip() for s in labels):
            raise DesignError("工况、负载和串联器件名称应为非空文字")
        if not all(isinstance(p, str) and p.strip() for p in (*case.pins(), *case.probes)):
            raise DesignError("端子和测点应使用焊盘编号")
        if not _finite(case.source.volts):
            raise DesignError("电源电压应填写有限数值")
        for load in case.loads:
            if not _finite(load.amps):
                raise DesignError(f"{load.name} 的负载电流应填写有限数值")
        for link in case.links:
            if not _finite(link.ohms):
                raise DesignError(f"{link.name} 的电阻应填写有限数值")
        for heat in case.heat:
            if not isinstance(heat.ref, str) or not heat.ref.strip() or not _finite(heat.watts):
                raise DesignError("器件发热需要有效的位号和有限功率")
        case.settings.check_format()
        return case

    def pins(self):
        for obj in [self.source, *self.loads]:
            yield from obj.positive
            yield from obj.negative
        for link in self.links:
            yield link.a
            yield link.b

    def check_editor(self, board: Board):
        """An unfinished project may have empty terminals, but must be safe to edit."""
        if not self.loads:
            raise DesignError("工况中必须有负载，空载请设置为 0 A")
        bounded(self.source.volts, "电源电压", 0.0001, 1.0e5)
        for q in self.loads:
            bounded(q.amps, "负载电流", 0.0, 1.0e5)
            if q.distribution not in ("bonded", "equal"):
                raise DesignError("多脚分流方式无效")
        for pin in (*self.pins(), *self.probes):
            board.pad(pin)
        self.settings.check_format(len(board.layers))

    def validate(self, board: Board):
        nets = set()
        bounded(self.source.volts, "电源电压", 1.0e-9, 1.0e5)
        if not self.loads:
            raise DesignError("至少选择一个负载，空载可设为 0 A")
        for label, items in [("负载", self.loads), ("串联元件", self.links)]:
            if len({x.name for x in items}) != len(items) or any(not x.name.strip() for x in items):
                raise DesignError(label + "名称为空或重复")
        for obj in [self.source, *self.loads]:
            name = getattr(obj, "name", "电源")
            if isinstance(obj, Load):
                bounded(obj.amps, name + " 的负载电流", 0.0, 1.0e6)
                if obj.distribution not in ("equal", "bonded"):
                    raise DesignError("负载引脚分流方式无效")
            for side, pins in [("正端", obj.positive), ("回流端", obj.negative)]:
                if not pins:
                    raise DesignError(f"缺少 {name} 的{side}")
                if len({board.pad(i).ident for i in pins}) != len(pins):
                    raise DesignError(f"{name} {side}焊盘重复")
                if len({board.pad(i).net for i in pins}) > 1:
                    raise DesignError(f"{name} 的{side}接入了不同网络，请通过串联器件明确连接")
        for link in self.links:
            bounded(link.ohms, f"{link.name} 电阻", 1e-9, 1.0e12)
            if board.pad(link.a) == board.pad(link.b):
                raise DesignError(f"{link.name} 两端选中了同一焊盘")
        for pin in self.pins():
            pad = board.pad(pin)
            if not pad.net:
                raise DesignError(f"{pad.name} 没有关联网络")
            if not pad.plated and pad.drill:
                raise DesignError(f"{pad.name} 为非金属化孔")
            nets.add(pad.net)
        for pin in self.probes:
            board.pad(pin)
        for q in self.heat:
            bounded(q.watts, "器件发热功率", 0.0, 1e6)
            if not any(x.ref == q.ref for x in board.components):
                raise DesignError(f"找不到发热器件 {q.ref}")
        errors = [str(i) for i in board.issues if i.blocking and i.net in nets | {"*"}]
        if errors:
            raise DesignError("所选回路有未解决的导入问题\n" + "\n".join(errors[:8]))
        for v in board.vias:
            if v.net in nets and (not v.layers or not (0 <= v.start < v.end < len(board.layers))):
                raise DesignError(f"{v.ident} 过孔起止层无效")
        return nets


def _finite(value):
    try:
        return isinstance(value, (float, int)) and not isinstance(value, bool) and isfinite(value)
    except OverflowError:
        return False


def bounded(value, label, low, high):
    if not _finite(value) or not low <= value <= high:
        raise DesignError(f"{label} 应在 {low:g} 到 {high:g} 之间")
    return float(value)


@dataclass
class Materials:
    copper_um: np.ndarray
    z: np.ndarray
    thickness_mm: float
    plating_um: float
    rho20: float
    tcr: float
    h_top: float
    h_bottom: float
    k_board: float
    k_copper: float
    assumptions: list[str]

    def rho_mm(self, temperature):
        return self.rho20 * 1000 * (1 + self.tcr * (temperature - 20))


def resolve(board: Board, cfg: Settings, nets) -> Materials:
    """Fill only material defaults. The connection graph never receives defaults."""
    assumed = []
    missing = []
    n = len(board.layers)
    cfg.check_format(n)

    def value(x, label, default, low, high, required=True):
        if x is None:
            if required:
                assumed.append(f"{label} = {default:g}")
                missing.append(label)
            x = default
        return bounded(x, label, low, high)

    def at(values, i, auto):
        return values[i] if i < len(values) and values[i] is not None else auto

    bounded(cfg.mesh_mm, "电网格步长 mm", 0.01, 20.0)
    bounded(cfg.temperature_c, "工作温度 °C", -100.0, 250.0)
    if cfg.board_mm is not None:
        bounded(cfg.board_mm, "板厚 mm", 0.01, 100.0)
    copper = np.array(
        [
            value(at(cfg.copper_um, i, l.copper_um), f"L{i + 1} 铜厚 µm", 35.0, 0.5, 2000.0)
            for i, l in enumerate(board.layers)
        ]
    )
    holes = any(v.net in nets for v in board.vias) or any(p.net in nets and p.drill for p in board.pads)
    plating = value(cfg.plating_um, "孔铜厚 µm", 20.0, 0.1, 500.0, holes)
    gaps = [at(cfg.gaps_mm, i, l.dielectric_mm) for i, l in enumerate(board.layers[:-1])]
    unknown = []
    for i, gap in enumerate(gaps, 1):
        pair = f"L{i}–L{i + 1}"
        if gap is None:
            unknown.append(pair)
        else:
            bounded(gap, pair + " 介质厚度 mm", 0.0001, 100.0)
    # A total thickness determines one missing dielectric, never two.
    if holes and unknown and (cfg.board_mm is None or len(unknown) > 1):
        missing.append("、".join(unknown) + " 介质厚度 mm（填写板厚 mm 后，可反推其中一段）")
    elif cfg.thermal and cfg.board_mm is None and (unknown or n == 1):
        missing.append("板厚 mm")
    thermal = cfg.thermal
    rho20 = value(cfg.rho20, "铜电阻率 Ω·m", 1.724e-8, 1.0e-10, 1.0)
    tcr = value(cfg.tcr, "温度系数 1/°C", 0.00393, 0.0, 0.008, thermal or cfg.temperature_c != 20.0)
    h_top = value(cfg.h_top, "顶面换热 W/(m²·K)", 10.0, 0.0, 1.0e5, thermal)
    h_bottom = value(cfg.h_bottom, "底面换热 W/(m²·K)", 10.0, 0.0, 1.0e5, thermal)
    k_board = value(cfg.k_board, "基板导热 W/(m·K)", 0.3, 0.001, 1.0e4, thermal)
    k_copper = value(cfg.k_copper, "铜导热 W/(m·K)", 390.0, 1.0, 1.0e4, thermal)
    if missing and cfg.precise:
        raise DesignError("精确模式需要补齐以下参数\n" + "\n".join(missing))
    total_cu = sum(copper) * 0.001
    if unknown or n == 1:
        board_h = cfg.board_mm
        if board_h is None:
            board_h = 1.6
            if thermal or (holes and unknown):
                assumed.append("板厚 mm = 1.6")
    else:
        board_h = total_cu + sum(gaps)
        if cfg.board_mm is not None and abs(cfg.board_mm - board_h) > 0.001:
            raise DesignError("总板厚与已知铜层、介质厚度总和不符，请逐层调整")
    if unknown:
        remaining = board_h - total_cu - sum(x for x in gaps if x is not None)
        if remaining <= 0:
            raise DesignError("板厚不足以容纳全部铜层和介质层")
        inferred = bounded(remaining / len(unknown), "、".join(unknown) + " 介质厚度 mm", 0.0001, 100.0)
        if len(unknown) > 1 and holes:
            assumed.append(f"{len(unknown)} 个未知介质层等厚，各 {inferred:.5g} mm")
        gaps = [inferred if h is None else h for h in gaps]
    z = np.r_[0.0, np.cumsum(np.array(gaps) + 0.0005 * (copper[:-1] + copper[1:]))]
    if 1 + tcr * (cfg.temperature_c - 20) <= 0:
        raise DesignError("温度系数与工作温度使电阻率不为正")
    if thermal:
        bounded(cfg.thermal_mm, "热网格步长 mm", 0.05, 100.0)
        bounded(cfg.max_iterations, "最大迭代次数", 1, 200)
        bounded(cfg.tolerance_c, "热收敛阈值 °C", 1.0e-6, 5.0)
        if any("缺少闭合板框" in i.message for i in board.issues):
            raise DesignError("板框未闭合，不能计算温升")
    result = Materials(
        copper,
        z,
        board_h,
        plating,
        rho20,
        tcr,
        h_top,
        h_bottom,
        k_board,
        k_copper,
        assumed,
    )
    if thermal and result.h_top + result.h_bottom <= 0:
        raise DesignError("必须至少有一个可散热的板面")
    return result
