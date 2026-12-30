"""Compare native samples on common support. Raw curves and metrics stay unchanged."""

from __future__ import annotations

from dataclasses import dataclass, field
from html import escape
from pathlib import Path

import numpy as np

from ..board import DesignError
from ..project import atomic_write, write_json
from ..results import write_rows
from .report import LABELS, engineering, svg_plot
from .schema import check_abort


@dataclass
class Comparison:
    axis: str
    x: np.ndarray
    x_unit: str
    lines: dict
    info: dict = field(default_factory=dict)

    def channels(self):
        return self.lines


def successful(cases):
    return [case for case in cases if case.capture is not None]


RF_METRICS = {"当前传输": "transfer", "当前反射": "reflection"}


def common_traces(cases):
    results = [c.capture for c in successful(cases)]
    if not results:
        return []
    first = results[0]
    keys = [
        k
        for k in first.values
        if all(c.axis == first.axis and c.units.get(k) == first.units[k] for c in results)
    ]
    selected = []
    if first.axis == "angle" and "steering_deg" in first.info.get("measurements", {}):
        # The array lies on Y. Steering moves the lobe on the YZ (H) cut.
        selected.append("H")
    if first.axis == "frequency":
        for name, field_name in RF_METRICS.items():
            names = [c.info.get("rf", {}).get(field_name) for c in results]
            if not all(k and k in c.values for k, c in zip(names, results, strict=True)):
                continue
            if len(set(names)) > 1:
                # For a port sweep each case may be probing a different entry of
                # the same matrix. Keep fixed entries available as well.
                keys.append(name)
                selected.append(name + " 幅值")
            else:
                selected.append(names[0] + " 幅值")
        keys = [k + " 幅值" for k in keys] + [k + " 相位" for k in keys]
    preferred = [
        "V(OUT)",
        "V(OUT) 幅值",
        "V(SDA)",
        "V(FEXT)",
        "V(NEXT)",
        "V(BACK)",
        "V(RX)",
        "V(HOLD)",
        "V(G)",
        "I(R1)",
        *selected,
        "S21 幅值",
        "S11 幅值",
        *first.info.get("visible", []),
    ]
    return list(dict.fromkeys(k for k in [*preferred, *keys] if k in keys))


def shared_grid(results):
    low = max(c.x[0] for c in results)
    high = min(c.x[-1] for c in results)
    if low > high:
        raise DesignError("各组横坐标范围没有交集，仍可比较原始测量值")
    x = results[0].x
    if all(np.array_equal(c.x, x) for c in results):
        return x
    grids = [c.x[(c.x >= low) & (c.x <= high)] for c in results]
    if sum(map(len, grids)) > 3_000_000:
        raise DesignError("合并采样点过多，仍可查看各组原始波形和测量值")
    return np.unique(np.concatenate(grids))


def overlay(cases, trace):
    good = successful(cases)
    if not good or trace not in common_traces(cases):
        raise DesignError("没有可比的共同通道")
    first = good[0].capture
    x = shared_grid([case.capture for case in good])
    lines = {}
    for case in good:
        c = case.capture
        label = f"{case.index} · {case.label}"
        if c.axis == "frequency":
            name, field_name = trace.rsplit(" ", 1)
            if name in RF_METRICS:
                name = c.info["rf"][RF_METRICS[name]]
                label += " · " + name
            f = c.values[name]
            if field_name == "幅值":
                y = 20 * np.log10(np.maximum(np.abs(f), 1e-18))
                unit = "dB"
            else:
                y = c.phase_degrees(name)
                unit = "°"
            grid = np.log10(c.x)
            target = np.log10(x)
        else:
            grid = c.x
            target = x
            y = c.values[trace]
            unit = c.units[trace]
        lines[label] = (y if c.x is x else np.interp(target, grid, y), unit)
    return Comparison(first.axis, x, first.x_unit, lines)


def readings(case):
    if not case.capture:
        return {"诊断": case.error}
    c = case.capture
    table = {k: str(v) for k, v in c.info.get("readings", {}).items()}
    for name, row in c.stats().items():
        for key, v in row.items():
            if v is None or key == "value" and c.axis != "point" or key != "value" and c.axis == "point":
                continue
            unit = {"frequency_hz": "Hz", "rise_s": "s", "fall_s": "s", "duty_pct": "%"}.get(
                key, c.units[name]
            )
            if key.endswith("_db"):
                unit = "dB"
            if key.endswith("_hz"):
                unit = "Hz"
            label = LABELS[key].removesuffix(" Hz").removesuffix(" s").removesuffix(" %")
            table[f"{name} · {label}"] = engineering(v, unit, 7)
    table["计算引擎"] = c.info.get("engine", "")
    table["原始采样点"] = str(len(c.x))
    return table


def comparison_table(cases):
    headers = ["项目", *(f"{c.index} · {c.label}" for c in cases)]
    rows = [["状态", *(c.status for c in cases)]]
    fields = [readings(c) for c in cases]
    keys = dict.fromkeys(k for d in fields for k in d)
    for key in keys:
        rows.append([key, *(d.get(key, "—") for d in fields)])

    # Put measurable changes first. For bus tests show both the timing and
    # current limits when the measured transitions otherwise look identical.
    def priority(row):
        if row[0] == "诊断":
            return -1
        if len(set(row[1:])) == 1:
            return 3
        if row[0] in ("30% → 70% 上升", "低电平 / 灌电流") or "−3 dB" in row[0]:
            return 0
        if any("未通过" in value for value in row[1:]):
            return 1
        return 2

    rows[1:] = sorted(rows[1:], key=priority)
    return headers, rows


def _measurement_columns(measurements, prefix="measure"):
    """Preserve direction for nested measurements such as ab and ba."""
    for key, value in measurements.items():
        name = f"{prefix}.{key}"
        if isinstance(value, dict):
            yield from _measurement_columns(value, name)
        elif isinstance(value, (int, float)) or value is None:
            yield name, value


def columns(cases):
    """Flatten numeric data without rounding. Units use the solver's SI conventions."""
    for case in cases:
        d = {"case": case.index, "value": case.value, "status": case.status, "error": case.error}
        if case.capture:
            c = case.capture
            for k, v in c.info.get("checks", {}).items():
                d["check." + k] = v
            d.update(_measurement_columns(c.info.get("measurements", {})))
            for label, stats in c.stats().items():
                for k, v in stats.items():
                    unit = c.units[label]
                    d[f"{label} [{unit}].{k}"] = v
        yield d


def export_sweep(path, parameter, cases, trace=None, cancel=None):
    """Use a fresh directory, with one reproducible recipe and report per run."""
    target = Path(path)
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise DesignError("对比目录已有文件，请指定空目录")
    target.mkdir(parents=True, exist_ok=True)
    title = parameter.label + " · 多工况对比"
    html = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{escape(title)}</title>",
        """<style>body{font:15px/1.7 system-ui;color:#182f48;background:#f3f7f8;max-width:1250px;margin:30px auto;padding:0 20px}
        a{color:#00675d}h1{margin:0}figure{background:#101e2c;margin:12px 0;padding:14px 16px;border-radius:8px}
        svg{width:100%}svg.graph text{font-size:13px;fill:#bdd1df}svg.graph path{stroke:#31465b}
        section{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap;background:white}
        td,th{border-bottom:1px solid #dde6ec;padding:7px 13px;text-align:right;font-variant-numeric:tabular-nums}
        th{color:#115048;background:#dbefeb}td:first-child,th:first-child{text-align:left;position:sticky;left:0;background:#eaf2f4}
        .bad{color:#a64025}p{overflow-wrap:anywhere}</style>""",
        f"<small>SIMULFORM　/　参数扫描</small><h1>{escape(title)}</h1>",
        f'<p>扫描 {escape(parameter.key)}，单位 {escape(parameter.spec.unit or "无量纲")}　·　<a href="sweep.csv">数值 CSV</a>　·　<a href="sweep.json">实验索引</a></p>',
    ]
    listing = []
    for case in cases:
        check_abort(cancel)
        name = f"case-{case.index:02d}"
        dest = target / name
        write_json(dest / "experiment.json", case.data)
        label = escape(f"{case.index} · {case.label}")
        item = dict(
            index=case.index,
            value=case.value,
            recipe=name + "/experiment.json",
            status=case.status,
            error=case.error,
        )
        if case.capture:
            path = case.capture.export(dest)
            item["report"] = name + "/" + path.name
            html.append(f'<a href="{item["report"]}">{label}</a>　{escape(case.status)}　　')
        else:
            html.append(f'<p class="bad">{label}　{escape(case.error)}</p>')
        listing.append(item)
    check_abort(cancel)
    raw = list(columns(cases))
    keys = dict.fromkeys(k for item in raw for k in item)
    write_rows(
        target / "sweep.csv",
        [
            {"parameter": parameter.key, "unit": parameter.spec.unit, **{k: r.get(k) for k in keys}}
            for r in raw
        ],
    )
    names = common_traces(cases)
    if not trace and names:
        trace = names[0]
    if trace:
        try:
            graph = overlay(cases, trace)
            html.append(f"<h2>{escape(trace)}</h2>")
            html.append(svg_plot(graph, list(graph.lines.items())))
            html.append(
                "<p>仅叠加共同区间，按时间、角度或对数频率插值。相位已展开。表格和分组报告按各自原始采样计算。</p>"
            )
        except DesignError as e:
            html.append(f"<p>{escape(str(e))}</p>")
    write_json(
        target / "sweep.json",
        dict(
            parameter=parameter.key,
            label=parameter.spec.label,
            unit=parameter.spec.unit,
            trace=trace,
            cases=listing,
        ),
    )
    headers, rows = comparison_table(cases)
    html.append("<section><table><tr>" + "".join(f"<th>{escape(t)}</th>" for t in headers) + "</tr>")
    for row in rows:
        html.append("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>")
    html.append("</table></section></html>")
    entry = target / "sweep.html"
    atomic_write(entry, "\n".join(html).encode("utf8"))
    return entry
