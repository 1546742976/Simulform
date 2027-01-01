"""Build a bounded single-variable sweep from a lab recipe without mutating it."""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ..board import DesignError
from .circuit import Experiment, compile_net
from .lab import MODELS, run_lab
from .schema import Field, check_abort
from .waves import NUMBER, fmt, notation, number

LIMIT = 8
# Keep curves and individual results available together on a desktop.
MAX_BYTES = 256 * 1024 * 1024

PREFERRED = {
    "i2c": "pullup",
    "adc": "rs",
    "pwm": "duty",
    "threephase": "dead",
    "xtalk": "length_mm",
    "skew": "skew",
    "can": "rate",
    "rs485": "rate",
    "uart": "rate",
    "spi": "rate",
    "pair": "c_ab",
    "tdr": "length_mm",
    "rfline": "length_mm",
    "rfmatch": "r_load",
    "touchstone": "fc",
    "patch": "length",
    "array": "scan",
    "dipole": "loss",
    **dict.fromkeys(("eye", "usb", "ethernet", "ddr", "pcie", "hdmi"), "edge"),
    **dict.fromkeys(("stm32f407", "fe310", "esp32", "esp32c3"), "c"),
}


@dataclass(frozen=True)
class Parameter:
    key: str
    spec: Field
    value: float
    line: int | None = None
    suggested: tuple = ()

    @property
    def label(self):
        return self.spec.label + (" · " + self.spec.unit if self.spec.unit else "")

    def show(self, value):
        """A label can become the name of a saved experiment. Keep its exact setting."""
        unit = self.spec.unit
        if unit in ("Ω", "F", "H", "s", "Hz", "A", "V", "W", "m"):
            digits, prefix = NUMBER.fullmatch(notation(value)).groups()
            prefix = {"u": "µ", "meg": "M"}.get(prefix, prefix)
            return f"{digits} {prefix}{unit}"
        return f"{fmt(value)} {unit}".strip()

    def suggestion(self):
        """Start close to the current setting. Never silently change the input."""
        base = self.value
        if self.key == "pullup" and base in (2200.0, 4700.0):
            return "1k, 2.2k, 4.7k"
        center = Decimal(str(base))
        delta = abs(center) / 2 or Decimal(1)
        if self.spec.integer:
            delta = Decimal(max(1, round(delta)))
        numbers = []
        for value in (
            base,
            *self.suggested,
            float(center - delta),
            float(center + delta),
            float(center + delta * 2),
            float(center - delta / 2),
            float(center + delta / 2),
            self.spec.lo,
            self.spec.hi,
        ):
            try:
                n = self.spec.check(value)
            except ValueError:
                continue
            if n not in numbers:
                numbers.append(n)
            if (
                len(numbers) == 3
                or self.key in ("in_port", "out_port")
                and self.suggested
                and len(numbers) == len({base, *self.suggested})
            ):
                break

        def param_text(v):
            if self.spec.unit in ("Ω", "F", "H", "s", "Hz", "A", "V", "W"):
                return notation(v)
            return fmt(v)

        return ", ".join(param_text(v) for v in sorted(numbers))

    def vary(self, base, text):
        """Reject misspelled units, duplicates and out-of-range values up front."""
        # A space can separate cases or join a number and its unit (e.g. 50 kHz).
        text = " ".join(text.split())
        tokens = [s.strip() for s in re.split(r"[,，;；]| (?=[+\-.0-9])", text) if s.strip()]
        if not 2 <= len(tokens) <= LIMIT:
            raise DesignError(f"一次填写 2 到 {LIMIT} 个数值，用逗号或空格分开")
        cfg = base["config"]
        values = []
        cases = []
        for index, s in enumerate(tokens, 1):
            try:
                val = self.spec.check(s)
                if val in values:
                    raise DesignError("数值重复，请检查单位和倍率")
                values.append(val)
                # Attachments remain immutable. Only the configuration varies.
                data = {**base, "config": deepcopy(cfg)}
                profile = data["config"]
                if self.line is not None:
                    lines = profile["circuit"].splitlines()
                    line = lines[self.line]
                    lines[self.line] = line[: line.rfind(line.split()[-1])] + fmt(val)
                    profile["circuit"] = "\n".join(lines)
                elif base["type"] == "circuit":
                    group, key = self.key.split(".")
                    profile.setdefault(group, {})[key] = val
                else:
                    profile.setdefault("params", {})[self.key] = val
                if base["type"] == "circuit":
                    compile_net(Experiment.from_data(profile))
                stamp = self.show(val)
                title = cfg.get("name", "实验")
                summary = f"{self.spec.label} = {stamp}"
                profile["name"] = title[: max(1, 94 - len(summary))] + " · " + summary
                cases.append(Case(index, val, stamp, data))
            except (ValueError, OverflowError) as exc:
                raise DesignError(f"第 {index} 组 {self.spec.label}　{exc}") from exc
        return cases


def _suggestions(kind, v):
    """Use the time scale, units and context of the selected lab."""
    hints = {}
    if "rj" in v:
        ui = 1 / v["rate"]
        hints.update(
            rj=(0.005 * ui, 0.01 * ui),
            sj=(0.05 * ui, 0.1 * ui),
            delay_override=(0.1 * ui, 0.5 * ui),
            noise=(0.01 * v["swing"], 0.05 * v["swing"]),
            min_height=(0.1 * v["swing"], 0.25 * v["swing"]),
        )
    if kind == "touchstone":
        hints.update(new_ref=(50, 75), delay_in=(-50e-12, 50e-12), delay_out=(-50e-12, 50e-12))
    if kind == "rfmatch":
        hints.update(c_load=(1e-12, 10e-12), l_load=(1e-9, 10e-9), quality=(25, 100))
    if kind == "rfline":
        hints.update(
            via_l=(0.5e-9, 1e-9),
            via_c=(0.1e-12, 0.5e-12),
            launch_mm=(1.5 * v["width_mm"], 2 * v["width_mm"]),
        )
    if kind == "spi":
        hints["skew"] = (-0.1 / v["rate"], 0.1 / v["rate"])
    return {key: values for key, values in hints.items() if v[key] == 0}


def parameters(data):
    kind = data["type"]
    if kind == "circuit":
        exp = Experiment.from_data(data["config"])
        compile_net(exp)
        parts = {}
        source = []
        for i, line in enumerate(exp.circuit.splitlines()):
            tokens = line.split()
            if len(tokens) != 4:
                continue
            name = tokens[0]
            part = name[0].upper()
            if part in "RCL":
                val = number(tokens[-1])
                unit = {"R": "Ω", "L": "H", "C": "F"}[part]
                parts[name] = Parameter(name, Field(name, val, unit, 1e-30, 1e30), val, i)
            if part in "VI" and tokens[-1].lower() == "@source":
                source.append(part)

        def add(key, label, unit):
            group, name = key.split(".")
            value = getattr(getattr(exp, group), name)
            parts[key] = Parameter(key, Field(label, value, unit), value)

        if source:
            unit = "/".join(dict.fromkeys(source))
            wave = exp.source.wave
            if exp.analysis.kind == "ac":
                add("source.ac", "交流幅度", unit)
            if wave != "pwl" and (exp.analysis.kind == "tran" or wave in ("dc", "sine")):
                add("source.high", "直流值" if wave == "dc" else "高电平", unit)
            if wave not in ("pwl", "dc"):
                add("source.low", "低电平", unit)
            if exp.analysis.kind == "tran":
                if wave in ("sine", "square", "triangle"):
                    add("source.hz", "频率", "Hz")
                if wave == "square":
                    add("source.duty", "占空比", "%")
                if wave in ("step", "square", "pulse"):
                    add("source.edge", "边沿", "s")
                if wave == "pulse":
                    add("source.width", "脉宽", "s")
        add("analysis.temperature_c", "仿真温度", "°C")
        return parts
    if kind not in MODELS:
        raise DesignError("不支持的实验类型")
    from .controls import inactive
    from .touchstone import read_network

    model = MODELS[kind]
    current = model.values(data["config"].get("params"))
    network = read_network(data["network"]) if data.get("network") is not None else None
    hidden = inactive(kind, current, routed=bool(data.get("routes")), network=network)
    if network is not None and network.nports and (network.frequency > 0).sum() < 2:
        hidden.add("monitor")
    hints = _suggestions(kind, current)
    if kind == "touchstone":
        # Port IDs are signal selectors. Avoid comparing an input with itself
        # or the default output with the very same explicit port.
        ports = range(1, (network.nports if network is not None else 2) + 1)
        source = current["in_port"]
        sink = current["out_port"]
        inputs = tuple(p for p in ports if p != sink)
        outputs = tuple(p for p in ports if p != source)
        if len(inputs) < 2:
            hidden.add("in_port")
        if len(outputs) < 2:
            hidden.add("out_port")
        hints["in_port"] = inputs
        hints["out_port"] = outputs if sink else outputs[1:]
    return {
        k: Parameter(k, f, current[k], suggested=hints.get(k, ()))
        for k, f in model.fields.items()
        if not isinstance(f.default, str) and k not in hidden
    }


@dataclass
class Case:
    index: int
    value: float
    label: str
    data: dict
    capture: Any = None
    error: str = ""

    @property
    def status(self):
        if self.error:
            return "计算失败"
        if self.capture is None:
            return "未计算"
        checks = self.capture.info.get("checks", {})
        if not checks:
            return "已计算"
        if any(v is False for v in checks.values()):
            return "有未通过项"
        return "检查通过" if all(checks.values()) else "查看说明"


def run_cases(cases, project=None, progress=None, cancel=None):
    used = 0
    for case in cases:
        check_abort(cancel)
        if progress:
            progress(case.index, case.label)
        try:
            c = run_lab(case.data, project, cancel)
            size = c.x.nbytes + sum(v.nbytes for v in c.values.values())
            if used + size > MAX_BYTES:
                raise DesignError("累计波形超过 256 MB，请减少工况或采样点数")
            used += size
            case.capture = c
            case.error = ""
        except (ValueError, TypeError, RuntimeError, OSError, OverflowError) as exc:
            case.capture = None
            case.error = str(exc)
        check_abort(cancel)
    return cases


def cli(name, spec, output, design=None):
    from ..cli_output import OutputFolder
    from ..project import Project
    from .lab import recipe
    from .sweep_results import export_sweep

    data = recipe(name)
    variables = parameters(data)
    if spec == "list":
        for key, p in variables.items():
            print(key, p.label, p.show(p.value))
        return 0
    key, sep, values = spec.partition("=")
    if not sep or key not in variables:
        raise DesignError("请输入 参数=数值,数值，可用 --sweep list 查询当前实验的参数名")
    project = Project.load(design) if design else None
    par = variables[key]
    cases = par.vary(data, values)
    target = OutputFolder(output, ("sweep.html", "sweep.csv", "sweep.json"), numbered="case")
    if target.path.is_dir() and any(target.path.iterdir()):
        raise DesignError("对比目录已有文件，请用 -o 指定空目录")
    run_cases(cases, project)
    with target.stage() as draft:
        report = export_sweep(draft, par, cases)
    print(target.path / report.name)
    for case in cases:
        print(case.index, case.label, case.status, case.error)
    return int(any(c.error for c in cases))
