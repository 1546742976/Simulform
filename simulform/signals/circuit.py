"""Compile a strict, data-only subset of SPICE. No user text reaches a command interpreter."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from ..board import DesignError
from ..scenario import bounded
from .capture import Capture
from .ngspice import solve_encoded
from .waves import Stimulus, fmt, number, points, source_text

MODEL_PARAMS = {
    "D": "is n rs cjo vj m tt bv ibv eg xti fc",
    "NMOS": "level vto kp lambda rd rs cbd cbs is cgso cgdo cgbo gamma phi tox uo",
    "PMOS": "level vto kp lambda rd rs cbd cbs is cgso cgdo cgbo gamma phi tox uo",
    "NPN": "is bf br vaf var ikf ikr rb rc re cje cjc tf tr nf nr",
    "PNP": "is bf br vaf var ikf ikr rb rc re cje cjc tf tr nf nr",
    "SW": "ron roff vt vh",
}
PINS = {
    "R": 2,
    "L": 2,
    "C": 2,
    "I": 2,
    "V": 2,
    "E": 4,
    "G": 4,
    "D": 2,
    "Q": 3,
    "M": 4,
    "S": 4,
    "T": 4,
    "Y": 4,
}
MODELS = {"M": {"NMOS", "PMOS"}, "Q": {"NPN", "PNP"}, "D": {"D"}, "S": {"SW"}}
NAMES = re.compile(r"[A-Za-z0-9_+.:/\-\u4e00-\u9fff]{1,96}")
MODEL_CARD = re.compile(r"\.model\s+([A-Za-z_][\w.-]*)\s+([a-zA-Z]+)\s*(.*)", re.IGNORECASE)


@dataclass
class Analysis:
    kind: str = "tran"
    duration: float = 0.005
    step: float = 2.0e-6
    start_hz: float = 1.0
    end_hz: float = 1e6
    per_decade: int = 80
    temperature_c: float = 25.0

    profile: str = "analog"

    def encode(self):
        if self.profile not in ("analog", "cable", "cable_fine", "power", "power_fine"):
            raise DesignError("无效的求解精度")
        bounded(self.temperature_c, "电路温度", -100.0, 250.0)
        if self.kind == "tran":
            stop = bounded(self.duration, "分析时长 s", 1e-15, 1e7)
            step = bounded(self.step, "最大时间步长 s", 1e-18, stop)
            if stop / step > 500000:
                raise DesignError("均匀步数超过 50 万，请缩短分析时长或增大步长")
            return f".tran {fmt(step)} {fmt(stop)} 0 {fmt(step)}"
        if self.kind == "op":
            return ".op"
        if self.kind == "ac":
            bounded(self.start_hz, "起始频率 Hz", 1e-8, 1e15)
            bounded(self.end_hz, "终止频率 Hz", 1e-8, 1e15)
            bounded(self.per_decade, "每十倍频程采样数", 3, 2000)
            if self.end_hz <= self.start_hz or not isinstance(self.per_decade, int):
                raise DesignError("扫频的终点应高于起点，采样数应为整数")
            return f".ac dec {self.per_decade} {fmt(self.start_hz)} {fmt(self.end_hz)}"
        raise DesignError("分析类型只能是 op、tran 或 ac")


@dataclass
class Experiment:
    name: str
    circuit: str
    probes: list[str]
    analysis: Analysis = field(default_factory=Analysis)
    source: Stimulus = field(default_factory=Stimulus)
    mapping: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def data(self):
        return asdict(self)

    @classmethod
    def from_data(cls, data):
        try:
            exp = cls(
                **{
                    **data,
                    "analysis": Analysis(**data.get("analysis", {})),
                    "source": Stimulus(**data.get("source", {})),
                }
            )
            if (
                not isinstance(exp.circuit, str)
                or not isinstance(exp.name, str)
                or not isinstance(exp.probes, list)
            ):
                raise DesignError("电路名称、网表或探针格式错误")
            if not isinstance(exp.mapping, dict) or not isinstance(exp.notes, list):
                raise DesignError("引脚映射或备注格式错误")
            if not all(isinstance(probe, str) for probe in exp.probes) or not all(
                isinstance(n, str) for n in exp.notes
            ):
                raise DesignError("测点与备注需要使用文本")
            if not all(
                isinstance(v, list) and all(isinstance(p, str) for p in v) for v in exp.mapping.values()
            ):
                raise DesignError("每个节点需要对应一组焊盘编号")
            if not isinstance(exp.source.samples, list) or not isinstance(exp.source.wave, str):
                raise DesignError("信号源设置无效")
            return exp
        except (AttributeError, TypeError, KeyError) as e:
            raise DesignError("电路配置不完整") from e


def _args(text, allowed):
    rest = text.strip()
    if rest.startswith("(") and rest.endswith(")"):
        rest = rest[1:-1].strip()
    pairs = {}
    for part in re.split(r"[\s,]+", re.sub(r"\s*=\s*", "=", rest)):
        if not part:
            continue
        key, _, value = part.partition("=")
        key = key.lower()
        if key not in allowed.split() or key in pairs or not value:
            raise DesignError("不支持或重复的模型参数 " + part[:50])
        val = number(value)
        if key == "level" and val != 1:
            raise DesignError("MOS 模型只开放 LEVEL=1 的等效模型")
        pairs[key] = val
    return pairs


def _pairs(d):
    return " ".join(k + "=" + fmt(v) for k, v in d.items())


def _supply(text, exp):
    if text.lower() == "@source":
        return exp.source.encode(exp.analysis.duration if exp.analysis.kind == "tran" else 0.001)
    fields = re.fullmatch(
        r"(?:(?:DC\s+)?([^\s()]+)\s*)?(?:AC\s+([^\s()]+)\s*)?(?:(SIN|PULSE|PWL)\s*\(([^()]*)\))?",
        text,
        re.IGNORECASE,
    )
    if not fields or not any(fields.groups()):
        raise DesignError("源应为数值、@source、DC、AC、SIN、PULSE 或 PWL")
    dc, ac, kind, raw = fields.groups()
    if kind:
        kind = kind.upper()
        args = [number(x) for x in re.split(r"[\s,]+", raw.strip()) if x]
        if kind == "PWL":
            if len(args) % 2:
                raise DesignError("PWL 时间与电压需成对")
            points(list(zip(args[::2], args[1::2], strict=True)))
        elif kind == "PULSE":
            if (
                len(args) != 7
                or min(args[2:]) < 0
                or not args[6]
                or args[3] + args[4] + args[5] > args[6] * (1 + 1e-10)
            ):
                raise DesignError("PULSE 需要低电平、高电平、延时、上升、下降、宽度、周期")
        elif not 3 <= len(args) <= 6 or args[2] <= 0:
            raise DesignError("SIN 需要偏置、峰值幅度和频率，可追加延时、阻尼、相位")
        if dc is None:
            dc = args[1] if kind == "PWL" else args[0]
        return source_text(number(dc), number(ac or 0), kind, args)
    if dc is None and ac is None:
        raise DesignError("源缺少电平值")
    return source_text(number(dc or 0), number(ac or 0), "", [])


def lines(text):
    if not isinstance(text, str) or len(text) > 3_500_000:
        raise DesignError("电路网表超过限制")
    prev = None
    for no, s in enumerate(text.splitlines(), 1):
        s = s.strip()
        if not s or s.startswith(("*", ";")):
            continue
        if s.startswith("+"):
            if not prev:
                raise DesignError(f"第 {no} 行缺少续行前的元件")
            prev = (prev[0], prev[1] + " " + s[1:])
            continue
        if prev:
            yield prev
        prev = (no, s)
    if prev:
        yield prev


def _looks_like_title(tokens, text):
    """Only the first physical line can be an unmarked SPICE title."""
    name = tokens[0]
    if name.startswith(".") or any(q.isdigit() for q in name):
        return False
    kind = name[0].upper()
    width = PINS.get(kind, 2) + 2
    if len(tokens) < width:
        return True
    # Keep numeric arguments and explicit source cards for normal validation.
    if not all(q.isalpha() for q in tokens) or tokens[-1].lower() in ("ac", "dc"):
        return False
    # A valid model-based device can consist entirely of words, e.g.
    # "Dclamp out gnd limiter". Look ahead for its actual inline model.
    if kind in MODELS and len(tokens) == width:
        model = tokens[-1].lower()
        for _, line in lines(text):
            card = MODEL_CARD.fullmatch(line)
            if card and card[1].lower() == model and card[2].upper() in MODELS[kind]:
                return False
    return True


def import_cir(path):
    file = Path(path)
    if file.stat().st_size > 3_500_000:
        raise DesignError("网表文件超过限制")
    text = file.read_text("utf-8-sig")
    body = []
    probes = []
    settings = Analysis()
    count = 0
    notes = []
    ended = False
    for no, s in lines(text):
        if ended:
            raise DesignError(f"第 {no} 行位于 .end 之后")
        a = s.split()
        code = a[0].lower()
        if code == ".title" or no == 1 and _looks_like_title(a, text):
            notes.append("网表标题  " + s[:150])
            continue
        if code == ".end":
            ended = True
        if code == ".temp" and len(a) == 2:
            settings.temperature_c = number(a[1])
            continue
        if code in (".tran", ".ac", ".op"):
            count += 1
            if count > 1:
                raise DesignError("一次只导入一个分析命令，请先拆分网表")
            if code == ".tran" and len(a) in (3, 4, 5) and (len(a) < 4 or number(a[3]) == 0):
                settings.duration = number(a[2])
                settings.step = number(a[4] if len(a) == 5 else a[1])
            elif code == ".ac" and len(a) == 5 and a[1].lower() == "dec":
                settings.per_decade = int(a[2])
                settings.start_hz, settings.end_hz = map(number, a[3:])
            elif code != ".op" or len(a) != 1:
                raise DesignError(f"第 {no} 行不支持该分析选项")
            settings.kind = code[1:]
        elif code in (".save", ".probe"):
            probes.extend(a[1:])
        else:
            body.append(s)
    if not probes:
        names = []
        for s in body:
            a = s.split()
            if a[0][0].upper() in PINS:
                for key in a[1:3]:
                    if key.lower() not in ("0", "gnd") and key not in names:
                        names.append(key)
        probes = [f"V({n})" for n in names[:8]]
    spec = Experiment(file.stem, "\n".join(body), probes, settings, notes=notes)
    compile_net(spec)
    return spec


def compile_net(exp: Experiment):
    """Emit only normalized numeric arguments and generated ASCII identifiers."""
    directive = exp.analysis.encode()
    models = {}
    parts = {}
    nodes = {"0": "0", "gnd": "0"}
    card_model = []
    done = False

    def node(k):
        if not NAMES.fullmatch(k):
            raise DesignError("节点名称无效 " + k[:45])
        return nodes.setdefault(k.lower(), "n" + str(len(nodes) - 1))

    for no, s in lines(exp.circuit):
        try:
            pieces = s.split()
            ident = pieces[0].lower()
            if done:
                raise DesignError(".end 后有额外语句")
            if ident == ".end" and len(pieces) == 1:
                done = True
                continue
            if ident == ".model":
                m = MODEL_CARD.fullmatch(s)
                if not m or m[2].upper() not in MODEL_PARAMS:
                    raise DesignError("无法识别器件模型")
                key, kind = m[1].lower(), m[2].upper()
                if key in models:
                    raise DesignError("模型名称重复 " + key)
                model_id = f"md{len(models)}"
                opts = _args(m[3], MODEL_PARAMS[kind])
                card_model.append(f".model {model_id} {kind}({_pairs(opts)})")
                models[key] = (model_id, kind)
                continue
            kind = ident[0].upper()
            if kind not in PINS or not NAMES.fullmatch(ident):
                raise DesignError("不支持的语句或元件 " + ident[:50])
            if ident in parts:
                raise DesignError("元件名重复 " + ident)
            count = PINS[kind]
            if len(pieces) < count + 2:
                raise DesignError("缺少引脚或参数 " + ident)
            terminals = [node(k) for k in pieces[1 : count + 1]]
            if terminals[0] == terminals[1]:
                raise DesignError(ident + " 两端短接")
            argument = " ".join(pieces[count + 1 :])
            parts[ident] = (no, kind, terminals, argument)
            if len(parts) > 5000 or len(models) > 500:
                raise DesignError("一次最多分析 5000 个器件、500 个模型")
        except ValueError as err:
            raise DesignError(f"网表第 {no} 行  {err}") from err
    if not parts:
        raise DesignError("网表为空")
    if not any("0" in p[2] for p in parts.values()):
        raise DesignError("电路缺少参考地 0 或 GND")
    for name in exp.mapping:
        if name.lower() not in nodes:
            raise DesignError("焊盘映射引用了网表中不存在的节点 " + str(name))
    if not 1 <= len(exp.probes) <= 48:
        raise DesignError("请选择 1 到 48 个电压或电流探针")
    probes = {}
    for probe in exp.probes:
        m = re.fullmatch(
            r"([iv])\(\s*([^,\s()]+)\s*(?:,\s*([^\s(),]+)\s*)?\)", str(probe).strip(), re.IGNORECASE
        )
        if not m:
            raise DesignError("测点应写成 V(out)、V(a,b) 或 I(R1)")
        kind = m[1].upper()
        pin = m[2].lower()
        ref = (m[3] or "0").lower()
        if kind == "V":
            if pin not in nodes or ref not in nodes:
                raise DesignError(f"找不到节点 {probe}")
            if nodes[pin] == nodes[ref]:
                raise DesignError("测点两端为同一节点 " + probe)
            probes[probe] = (kind, nodes[pin], nodes[ref])
        else:
            if pin not in parts or m[3]:
                raise DesignError(f"找不到电流探针元件 {probe}")
            probes[probe] = (kind, pin, "")
    need = {a for k, a, b in probes.values() if k == "I"}
    current = {}
    settings = {
        "analog": "reltol=1e-6 abstol=1e-12 vntol=1e-9",
        "power": "reltol=1e-5 abstol=1e-8 vntol=1e-6",
        "power_fine": "reltol=1e-6 abstol=1e-9 vntol=1e-7",
        "cable": "reltol=1e-5 abstol=1e-8 vntol=1e-6",
        "cable_fine": "reltol=2e-6 abstol=1e-9 vntol=1e-7",
    }[exp.analysis.profile]
    method = "gear" if exp.analysis.profile.startswith("power") else "trap"
    deck = [
        "Simulform",
        f".temp {fmt(exp.analysis.temperature_c)}",
        f".options {settings} numdgt=14 method={method}",
        *card_model,
    ]
    for i, (name, (no, k, pins, argument)) in enumerate(parts.items(), 1):
        try:
            code = k.lower() + str(i)
            if name in need:
                if k == "V":
                    current[name] = code
                else:
                    sense = f"vs{i}"
                    aux = f"z{i}"
                    current[name] = sense
                    deck.append(f"{sense} {pins[0]} {aux} 0")
                    pins[0] = aux
            if k in ("V", "I"):
                data = _supply(argument, exp)
            elif k in MODELS:
                args = argument.split(maxsplit=1)
                model = args[0].lower()
                if model not in models or models[model][1] not in MODELS[k]:
                    raise DesignError(f"{name} 缺少匹配的 .model {model}")
                data = models[model][0]
                if len(args) > 1:
                    params = _args(args[1], "w l" if k == "M" else "area" if k in ("D", "Q") else "")
                    if any(v <= 0 for v in params.values()):
                        raise DesignError("器件几何参数必须为正")
                    data += " " + _pairs(params)
            elif k == "Y":
                # Four-terminal, normalized conductance control for finite-slew
                # switches. The expression itself is fixed by this compiler.
                ron = number(argument)
                if ron <= 1e-9:
                    raise DesignError("受控导通电阻应大于 1 nΩ")
                p, n, a, b = pins
                code = f"b{i}"
                pins = [p, n]
                drive = f"v({a})" if b == "0" else f"v({a},{b})"
                drop = f"v({p})" if n == "0" else f"v({p},{n})"
                data = f"i=min(1,max(0,{drive}))*{drop}/{fmt(ron)}"
            elif k == "T":
                params = _args(argument, "z0 td")
                if set(params) != {"z0", "td"} or min(params.values()) <= 0:
                    raise DesignError("传输线需要正的 Z0 和 TD")
                if exp.analysis.profile == "cable":
                    params.update(rel=1.7, abs=1e6)
                if exp.analysis.profile == "cable_fine":
                    params.update(rel=1.0, abs=1e5)
                data = _pairs(params)
            else:
                value = number(argument)
                if k in ("R", "C", "L") and value <= 0:
                    raise DesignError(name + " 参数应为正，零欧跳线请按实际电阻建模")
                data = fmt(value)
            deck.append(" ".join([code, *pins, data]))
        except ValueError as err:
            raise DesignError(f"网表第 {no} 行  {err}") from err
    vectors = {}
    for key, (kind, a, b) in probes.items():
        if kind == "I":
            vectors[key] = (f"i({current[a]})", None, "A")
        else:
            vectors[key] = tuple(None if x == "0" else f"v({x})" for x in (a, b)) + ("V",)
    observed = list(dict.fromkeys(name for v in vectors.values() for name in v[:2] if name))
    for i in range(0, len(observed), 12):
        deck.append(".save " + " ".join(observed[i : i + 12]))
    deck.extend([directive, ".end", ""])
    return "\n".join(deck), vectors


def simulate(exp: Experiment, *, cancel=None):
    encoded, probes = compile_net(exp)
    result, engine, warnings = solve_encoded(encoded, cancel=cancel)
    axis = {"ac": "frequency", "op": "point", "tran": "time"}[exp.analysis.kind]
    x = result[axis].real if axis != "point" else np.array([0.0])
    if axis == "time" and x[-1] < exp.analysis.duration * (1.0 - 1e-8):
        raise DesignError("瞬态仿真未达到终止时间，请检查收敛和电路参数")
    values = {}
    units = {}
    for name, (a, b, u) in probes.items():
        try:
            values[name] = (result[a] if a else 0.0) - (result[b] if b else 0.0)
        except KeyError as exc:
            raise DesignError("求解器没有返回测点 " + name) from exc
        units[name] = u
    info = dict(
        title=exp.name,
        engine=engine,
        experiment=exp.data(),
        warnings=warnings + exp.notes,
        spice=encoded,
        current_reference="元件首引脚流向第二引脚，电源向外供电时 I(V) 为负",
    )
    return Capture(axis, x, values, units, info)
