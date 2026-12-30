"""Bridge a board selection and its measured or calculated parameters to a local circuit."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from ..board import DesignError
from .circuit import Analysis, Experiment
from .waves import Stimulus, fmt, number


@dataclass
class Passive:
    ref: str
    kind: str
    pads: tuple
    value: float | None
    original: str


def passive_value(part):
    """Never infer a passive value from a footprint number or from an IC name."""
    raw = part.value.strip()
    kind = part.ref[0].upper()
    if not re.fullmatch(r"[RCL]\d+[A-Za-z]?", part.ref, re.IGNORECASE) or re.search(
        r"(?i)\b(dnp|nc|nfitted|dni|noload)\b", raw
    ):
        return None
    # 4K7, 2R2 and 1n5 on passive legends are decimal notations.
    short = re.fullmatch(r"(\d+)([RrKkMpnu])(\d+)", raw)
    if short:
        multiplier = {"R": "", "r": "", "M": "meg"}.get(short[2], short[2])
        return number(short[1] + "." + short[3] + multiplier)
    unit = {"R": r"(?:Ω|[oO][hH][mM]|[rR])?", "C": "[Ff]?", "L": "[Hh]?"}[kind]
    match = re.fullmatch(
        r"(\d+(?:\.\d*)?|\.\d+)\s*(meg|[gGMKkmµuμnp])?"
        + unit
        + r"(?:\s+(?:[±+/-]*\d+(?:\.\d+)?\s*(?:[VAvawW%]|[vV][dD][cC])|X[57]R|C0G))*",
        raw,
    )
    if not match:
        return None
    mult = match[2] or ""
    if mult == "M":
        mult = "meg"
    value = number(match[1] + mult)
    return value if value > 0 else None


def candidates(board):
    groups = defaultdict(list)
    for pad in board.pads:
        if pad.net:
            groups[pad.ref].append(pad)
    parts = []
    for q in board.components:
        pads = groups[q.ref]
        if (
            len(pads) == 2
            and pads[0].net != pads[1].net
            and re.fullmatch(r"[RCL]\d+[A-Za-z]?", q.ref, re.IGNORECASE)
        ):
            pads = tuple(sorted(pads, key=lambda p: p.number))
            parts.append(Passive(q.ref, q.ref[0].upper(), pads, passive_value(q), q.value))
    return parts


def local_circuit(board, selection, drive, ground):
    """selection maps real component references to explicitly confirmed SI values."""
    catalog = {part.ref: part for part in candidates(board)}
    if not selection or drive == ground:
        raise DesignError("请至少选择一个两端元件，并选择不同的激励与参考网络")
    mapping = defaultdict(list)
    aliases = {ground: "0", drive: "IN"}
    body = ["Vstim IN 0 @source"]
    probes = ["V(IN)"]
    for ref, val in selection.items():
        if ref not in catalog:
            raise DesignError("板上未找到两端器件 " + ref)
        unit = catalog[ref]
        if val is None or number(val) <= 0:
            raise DesignError(f"{ref} 缺少有效参数，请补齐数值")
        pair = []
        for pin in unit.pads:
            key = aliases.setdefault(pin.net, f"N{len(aliases) - 1}")
            pair.append(key)
            mapping[key].append(pin.ident)
            if key not in ("0", "IN") and f"V({key})" not in probes:
                probes.append(f"V({key})")
        body.append(" ".join([ref, *pair, fmt(val)]))
    if "0" not in mapping or "IN" not in mapping:
        raise DesignError("参考地和激励网络都需要连接到所选器件")
    probes.append("I(Vstim)")
    if len(probes) > 48:
        raise DesignError("所选网络超过 48 个，请缩小分析范围")
    return Experiment(
        "局部电路 · " + drive,
        "\n".join(body),
        probes,
        mapping=dict(mapping),
        notes=[
            "只包含选中的 R、L、C 元件，同名网络在此模型中视为等电位。",
            "网络映射  " + "  ·  ".join(f"{alias} = {net}" for net, alias in aliases.items()),
        ],
    )


def load_port(project, run, load_index):
    """Return incremental feed/return resistance and both other-load offsets."""
    i = project.index
    if not run or not run.matches(project, i):
        raise DesignError("请先计算当前工况，再选择负载")
    case = project.case
    if type(load_index) is not int or not 0 <= load_index < len(case.loads):
        raise DesignError("请先选择负载")
    load = case.loads[load_index]
    result = run.meta["loads"][load_index]
    if load.amps <= 0 or result["voltage_v"] <= 0:
        raise DesignError("需要正负载电流与有效的负载电压")
    impedances = run.meta.get("port_resistance_ohm")
    if not impedances or not impedances[load_index]:
        raise DesignError("结果中没有增量电阻，请重新计算该板级工况")
    rp, rn = (max(r, 0.0) for r in impedances[load_index])
    # The other loads draw constant current through any shared copper.
    # Preserve both offsets, not just their difference at the target port.
    bias_p = result["supply_drop_v"] - rp * load.amps
    bias_n = result["return_drop_v"] - rn * load.amps
    return rp, rn, bias_p, bias_n


def loop_experiment(project, run, load_index=0, capacitance=10e-6):
    """Reduce one loaded DC case at its actual bias. Retain the two sides separately."""
    rp, rn, bias_p, bias_n = load_port(project, run, load_index)
    case = project.case
    load = case.loads[load_index]
    if not 1e-15 <= capacitance <= 100:
        raise DesignError("去耦电容数值无效")
    steps = max(rp + rn, 1e-5) * capacitance
    stop = max(1.0e-8, steps * 15)
    pins = {"SRC": list(case.source.positive), "0": list(case.source.negative)}
    card = ["VDC SRC 0 " + fmt(case.source.volts)]
    a, b = "SRC", "0"
    if abs(bias_p) > 1e-12:
        card.append("VsharedP SRC PBIAS " + fmt(bias_p))
        a = "PBIAS"
    if abs(bias_n) > 1e-12:
        card.append("VsharedN NBIAS 0 " + fmt(bias_n))
        b = "NBIAS"
    if rp > 1e-12:
        card.append(f"Rfeed {a} POS " + fmt(rp))
        a = "POS"
    if rn > 1e-12:
        card.append(f"Rreturn NEG {b} " + fmt(rn))
        b = "NEG"
    pins.setdefault(a, []).extend(load.positive)
    pins.setdefault(b, []).extend(load.negative)
    card.extend([f"Cdec {a} {b} {fmt(capacitance)}", f"Istep {a} {b} @source"])
    notes = [
        f"{case.name} / {load.name}    供电 {rp * 1e3:.6g} mΩ    回流 {rn * 1e3:.6g} mΩ",
        "从供电和回流网络提取增量电阻，包含串联器件。其他支路电流与铜温固定在该工作点。",
        f"外接理想电容 {capacitance * 1e6:.6g} µF，电流源的高低值单位为 A。未计走线电感、封装和电容 ESR。",
    ]
    if len(case.loads) > 1:
        notes.append(
            f"其他支路在共用铜段的压降为 {(bias_p + bias_n) * 1e3:.6g} mV，"
            f"本支路从 0 A 开始时端电压为 {case.source.volts - bias_p - bias_n:.9g} V。"
        )
    notes.extend(run.meta.get("assumptions", []))
    return Experiment(
        "负载阶跃 · " + load.name,
        "\n".join(card),
        [f"V({a},{b})", "I(Istep)", "I(Cdec)"],
        Analysis(duration=stop, step=stop / 2000, temperature_c=case.settings.temperature_c),
        Stimulus("step", high=load.amps, delay=0.1 * stop, edge=stop * 0.002),
        pins,
        notes,
    )


def validate_mapping(exp, project):
    """Return an inspectable pin/net map and reject stale or ambiguous pad groups."""
    board = project.board
    result = {}
    for key, pins in exp.mapping.items():
        if (
            not isinstance(key, str)
            or not isinstance(pins, list)
            or not pins
            or not all(isinstance(p, str) for p in pins)
        ):
            raise DesignError("电路节点需要映射到一组焊盘")
        pads = [board.pad(i) for i in pins]
        if len({p.net for p in pads}) != 1:
            raise DesignError(key + " 对应多个 PCB 网络，请拆分节点")
        result[key] = dict(net=pads[0].net, pads=[p.name for p in pads])
    return {
        "board": board.title,
        "fingerprint": board.fingerprint,
        "board_key": board.key,
        "condition": project.case.name,
        "mapping": result,
    }
