"""Portable plots and labelled scalar results for engineering review."""

from __future__ import annotations

import math
from html import escape

import numpy as np

PALETTE = ("#45dec3", "#ffbd5c", "#93baff", "#ef92d5", "#baacff", "#99de6b", "#ff7e80", "#65cffa")
LABELS = {
    "min": "最小",
    "max": "最大",
    "peak": "峰值",
    "pp": "峰峰值",
    "mean": "平均",
    "rms": "有效值",
    "value": "工作点",
    "frequency_hz": "频率 Hz",
    "duty_pct": "高电平占比 %",
    "rise_s": "上升时间 s",
    "fall_s": "下降时间 s",
    "threshold": "门限",
    "first_db": "起点 dB",
    "max_db": "最大 dB",
    "min_db": "最小 dB",
    "min_hz": "最小值频率 Hz",
    "peak_hz": "峰值频率 Hz",
    "minus_3db_hz": "−3 dB 频率 Hz",
}

CHECK_LABELS = {
    "settled": "翻转前残差",
    "range": "输入范围",
    "nyquist": "奈奎斯特频率检查",
    "nonoverlap": "上下管无重叠",
    "bus_peak": "母线电流检查",
    "data": "报文与帧格式",
    "electrical": "采样电平与裕量",
    "rise": "30% → 70% 上升",
    "timing": "眼图边沿时序",
    "sink": "低电平 / 灌电流",
    "framing": "起始位 / 停止位",
    "clock_levels": "时钟各段高低电平",
    "chip_select": "片选覆盖与释放",
    "modes": "发送 / 接收模式",
    "ack": "应答 ACK",
    "crc": "帧校验 CRC",
    "next": "近端串扰 NEXT",
    "fext": "远端串扰 FEXT",
    "skew": "接收偏斜 N − P",
    "single_transition": "P / N / 差模过门限次数",
    "edge_resolved": "初次平台和反射分离",
    "eye": "眼图采样",
    "width": "眼宽下限",
    "height": "眼高下限",
    "passive": "采样无源性",
    "matching": "目标回波损耗",
    "power": "扫频功率检查",
    "no_grating_lobes": "无栅瓣检查",
    "near_mode": "单模近似适用性",
    "started": "启动输出",
    "feedback": "闭环反馈",
    "sampling": "同步步长",
    "clock": "最大时钟偏差",
    "ab": "A → B · 接收响应",
    "ba": "B → A · 接收响应",
    "sampling_ab": "A → B · 同步采样",
    "sampling_ba": "B → A · 同步采样",
}
MODEL_CHECK_LABELS = {
    "adc": {"settled": "建立误差 ≤ ½ LSB"},
    "i2c": {"data": "报文与应答", "timing": "时钟与数据建立", "electrical": "电气与时序"},
    "spi": {"data": "内容比对", "electrical": "时序与采样"},
    "can": {"data": "帧内容与回执", "electrical": "接收电平与裕量"},
}


def failed_checks(info):
    """Name every explicit failure, separately from notes and untested conditions."""
    labels = MODEL_CHECK_LABELS.get(info.get("model"), {})
    failed = []
    for key, result in info.get("checks", {}).items():
        if not isinstance(result, (bool, np.bool_)) or result:
            continue
        if key.startswith("return_"):
            failed.append(key.removeprefix("return_") + " · 参考地覆盖")
        else:
            failed.append(labels.get(key, CHECK_LABELS.get(key, key)))
    return failed


def engineering(x, unit="", digits=5):
    if x is None or not math.isfinite(x):
        return "—"
    if abs(x) < 1e-18:
        x = 0.0
    multiple = (
        max(-15, min(12, 3 * math.floor(math.log10(abs(x)) / 3)))
        if x and unit in ("s", "Hz", "V", "A", "Ω", "F", "H", "W", "m")
        else 0
    )
    prefix = {-15: "f", -12: "p", -9: "n", -6: "µ", -3: "m", 0: "", 3: "k", 6: "M", 9: "G", 12: "T"}[
        multiple
    ]
    return f"{x / 10**multiple:.{digits}g} {prefix}{unit}".strip()


def thin(x, y, columns):
    """Preserve min and max in each screen column, including subpixel spikes."""
    if len(x) <= columns * 3:
        return np.arange(len(x))
    groups = np.floor((x - x[0]) / (x[-1] - x[0]) * columns).astype(int).clip(0, columns - 1)
    idx = np.arange(len(x))
    lows = np.full(columns, np.inf)
    highs = np.full(columns, -np.inf)
    np.minimum.at(lows, groups, y)
    np.maximum.at(highs, groups, y)
    lo = np.full(columns, len(y), dtype=int)
    hi = np.full(columns, len(y), dtype=int)
    low = lows[groups] == y
    high = highs[groups] == y
    np.minimum.at(lo, groups[low], idx[low])
    np.minimum.at(hi, groups[high], idx[high])
    return np.unique(np.r_[0, lo[lo < len(y)], hi[hi < len(y)], len(y) - 1])


def limits(signals):
    lo = min(np.min(y) for y in signals)
    hi = max(np.max(y) for y in signals)
    span = hi - lo
    if span < max(1e-14, abs(hi) * 1e-9):
        span = max(0.02, abs(hi) * 0.2)
    return float(lo - 0.09 * span), float(hi + 0.09 * span)


REPORT_STYLE = """
body{max-width:1080px;margin:24px auto;padding:12px;font:15px/1.65 system-ui,sans-serif;
     background:#f4f7fa;color:#173047;overflow-wrap:anywhere}
body.sweep{max-width:1250px}
h1{margin:4px 0;font-size:clamp(1.45rem,5vw,1.9rem)}
h1,h2,figcaption{break-after:avoid}
a{color:#00695e;display:inline-block;max-width:100%;text-underline-offset:3px}
small,.scroll-help{color:#486178;font-size:.9rem}
aside{background:#fff3dc;padding:10px 14px}
.failed{background:#fff0eb;color:#80290b;border-left:4px solid #af401e;padding:10px 14px}
.failed h2{font-size:17px;margin:0}.failed ul{margin:4px 0;padding-left:22px}
.bad{color:#a64025}
.cases{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));
       padding:0;list-style:none;gap:8px}
.cases li{min-width:0;background:#fff;padding:8px 12px;border-left:3px solid #9abcb7}
.cases li.bad{border-color:#af401e}
.cases a{margin-right:1em}
.cases li span{display:inline-block;max-width:100%}
pre{white-space:pre-wrap;word-break:break-word}
[role=region]{overflow-x:auto;max-width:100%;overscroll-behavior-x:contain}
:focus-visible{outline:3px solid #00695e;outline-offset:3px}
figure{padding:clamp(10px,3vw,18px);margin:18px 0;background:#101e2b;color:#f4ffff;border-radius:10px}
figure :focus-visible{outline-color:#77e6de}
figure a{color:#77e6de}
figcaption{margin-bottom:6px}
figure p{margin:6px 0 0}
.plot{min-width:960px}
.wave{padding:0 20px}
svg{display:block;width:100%;height:auto}
svg.graph{overflow:visible}
svg.graph text{font-size:13px;fill:#bcd0df}
svg.graph path{stroke:#2b4051}
table{border-collapse:collapse;width:100%;background:#fff;font-variant-numeric:tabular-nums}
td,th{border-bottom:1px solid #dae3ea;padding:8px 12px;text-align:right}
th:first-child{text-align:left}
thead th{background:#deeeed}
tbody th{font-weight:500;background:#eef5f7}
.readings th{width:35%;min-width:7em}
.wide th:first-child{position:sticky;left:0;min-width:6em;max-width:clamp(7em,32vw,16em)}
.wide td,.wide thead th:not(:first-child){white-space:nowrap}
.sweep .wide td,.sweep .wide thead th:not(:first-child){white-space:normal;min-width:9em;max-width:22em}
@media(max-width:640px){
  body{margin:8px auto}td,th{padding:7px 8px}
}
@media print{
  body{margin:0;padding:0;background:#fff;color:#111;font-size:10pt}
  .scroll-help{display:none}
  [role=region]{overflow:visible}
  .plot{min-width:0}
  figure{print-color-adjust:exact;-webkit-print-color-adjust:exact;break-inside:avoid}
  tr,.failed,.cases li{break-inside:avoid}
  .cases{display:block}
  td,th{padding:4px 6px}
  /* Repeat column labels within each row so a wide export fits on portrait paper. */
  .wide,.wide tbody{display:block}
  .wide thead{display:none}
  .wide tr{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));margin-bottom:8px}
  .wide th:first-child{position:static;grid-column:1/-1;font-weight:700;min-width:0;max-width:none}
  .wide td,.sweep .wide td{min-width:0;max-width:none;white-space:normal;text-align:left}
  .wide td::before{content:attr(data-label);display:block;font-size:9pt;color:#385368}
}
"""


def report_start(title, *, sweep=False):
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)} · Simulform</title><style>{REPORT_STYLE}</style></head>"
        + ('<body class="sweep">' if sweep else "<body>")
    )


SCROLL_HELP = (
    '<p class="scroll-help" id="scroll-help">图表较宽时，可在图表内左右滑动，'
    "或按 Tab 选中后用 ← → 键横向滚动。</p>"
)


def scroll_region(label, contents):
    return (
        f'<div role="region" tabindex="0" aria-label="{escape(label)}" aria-describedby="scroll-help">'
        f"{contents}</div>"
    )


def scroll_plot(svg, label, *, wave=False):
    # Keep the actual SVG intact for comparisons with the standalone file.
    css = "plot wave" if wave else "plot"
    image = f'<div class="{css}" role="img" aria-label="{escape(label)}">{svg}</div>'
    return scroll_region(label, image)


def wide_table(title, headers, rows):
    """Use the same labels for screen readers, printed values and the table header."""
    head = "".join(f'<th scope="col">{escape(str(k))}</th>' for k in headers)
    parts = [f'<table class="wide"><thead><tr>{head}</tr></thead><tbody>']
    for row in rows:
        parts.append(f'<tr><th scope="row">{escape(str(row[0]))}</th>')
        for label, value in zip(headers[1:], row[1:], strict=True):
            parts.append(f'<td data-label="{escape(str(label))}">{escape(str(value))}</td>')
        parts.append("</tr>")
    parts.append("</tbody></table>")
    return scroll_region(title, "".join(parts))


def svg_plot(capture, curves):
    x = capture.x
    ux = capture.x_unit
    t = np.log10(x) if capture.axis == "frequency" else x
    low, high = limits([v[0] for k, v in curves])
    dx = max(1e-22, t[-1] - t[0])
    unit = curves[0][1][1]
    svg = ['<svg class="graph" viewBox="0 0 980 274" role="img" xmlns="http://www.w3.org/2000/svg">']
    for k in range(6):
        y = 18 + k * 42
        reading = engineering(high - (high - low) * k / 5, unit, 4)
        svg.append(
            f'<path d="M103 {y}H951"/><text x="93" y="{y + 5}" text-anchor="end">{escape(reading)}</text>'
        )
    for k in range(9 if len(t) > 1 else 1):
        px = 103 + 106 * k
        val = t[0] + k * dx / 8
        reading = engineering(10**val if capture.axis == "frequency" else val, ux, 4)
        svg.append(
            f'<path d="M{px} 18V228"/><text x="{px}" y="253" text-anchor="middle">{escape(reading)}</text>'
        )
    legend = []
    for i, (name, (data, unit)) in enumerate(curves):
        col = PALETTE[i % len(PALETTE)]
        idx = thin(t, data, 950)
        pts = " ".join(
            f"{px:.2f},{py:.2f}"
            for px, py in zip(
                103 + 848 * (t[idx] - t[0]) / dx, 18 + 210 * (high - data[idx]) / (high - low)
            )
        )
        svg.append(f'<polyline points="{pts}" stroke="{col}" stroke-width="1.8" fill="none"/>')
        if len(t) == 1:
            svg.append(
                f'<circle cx="103" cy="{18 + 210 * (high - data[0]) / (high - low):.2f}" r="3" fill="{col}"/>'
            )
        legend.append(f'<span style="color:{col}">━　{escape(name)}</span>')
    label = "波形图 · " + "、".join(name for name, _ in curves)
    plot = scroll_plot("".join(svg) + "</svg>", label, wave=True)
    return "<figure><figcaption>" + "　 ".join(legend) + "</figcaption>" + plot + "</figure>"


def render(c, supplements=""):
    meta = c.info
    title = str(meta.get("title", "信号分析"))
    kinds = {
        "point": "直流工作点",
        "time": "时域波形",
        "frequency": "频率响应",
        "angle": "方向图",
        "sweep": "参数扫描",
    }
    rows = [
        report_start(title),
        f"<small>SIMULFORM　 /　{escape(kinds[c.axis])}　 /　{escape(str(meta.get('engine', '')))}</small><h1>{escape(title)}</h1>",
        f'<p>{len(c.x):,} 个采样点　<a href="waveforms.csv">波形 CSV</a>　<a href="metrics.csv">统计 CSV</a>　<a href="capture.json">条件和模型</a></p>',
    ]
    failed = failed_checks(meta)
    if failed:
        rows.append(f'<section class="failed"><h2>未通过的检查（{len(failed)} 项）</h2><ul>')
        rows.extend(f"<li>{escape(name)}</li>" for name in failed)
        rows.append("</ul></section>")
    if c.events:
        rows.append('<p><a href="events.csv">事件时间表</a></p>')
    if "spice" in meta:
        rows.append('<p><a href="solver.cir">求解网表</a>　元件电流以首引脚流入为正。</p>')
    for warning in meta.get("warnings", []):
        rows.append("<aside>" + escape(str(warning)) + "</aside>")
    rows.append(SCROLL_HELP)
    rows.append(supplements)
    if c.axis != "point":
        grouped = {}
        series = c.channels()
        if len(series) > 24:
            rows.append("<p>此处绘制主要通道。完整数据请查看波形 CSV 和网络文件。</p>")
            session = [k for k in meta.get("visible", []) if k in series] or list(series)[:12]
            series = {k: series[k] for k in session[:24]}
        for k, v in series.items():
            grouped.setdefault(v[1], []).append((k, v))
        for curves in grouped.values():
            for i in range(0, len(curves), 6):
                rows.append(svg_plot(c, curves[i : i + 6]))
    if c.reference:
        rows.append('<h2>参考波形对照</h2><a href="comparison.csv">对齐后的数值与偏差 CSV</a>')
        rows.append(svg_plot(c.reference, list(c.reference.channels().items())[:2]))
        rows.append(svg_plot(c.reference, list(c.reference.channels().items())[2:]))
    if meta.get("readings"):
        rows.append("<h2>专项检查</h2>")
        readings = "".join(
            f'<tr><th scope="row">{escape(str(k))}</th><td>{escape(str(v))}</td></tr>'
            for k, v in meta["readings"].items()
        )
        rows.append(scroll_region("专项检查", f'<table class="readings"><tbody>{readings}</tbody></table>'))
    stats = c.stats()
    keys = list(dict.fromkeys(k for entry in stats.values() for k in entry))
    if c.axis == "point":
        keys = ["value"]
    elif c.axis == "angle":
        # The first angular sample is not a DC operating point.
        keys = ["min", "max"]
    rows.append("<h2>测点统计</h2>")
    headers = ["测点", "单位", *(LABELS.get(k, k) for k in keys)]
    measurements = (
        [k, c.units[k], *(f"{v[key]:.7g}" if v.get(key) is not None else "—" for key in keys)]
        for k, v in stats.items()
    )
    rows.append(wide_table("测点统计", headers, measurements))
    if c.axis == "frequency":
        rows.append(
            "<p>幅值为 20 log₁₀ |x|，以对应通道的 1 个单位为基准。"
            "图中相位已连续展开。波形 CSV 的 deg 列保留原始相角，范围为 −180° 至 180°。</p>"
        )
        if "rf" not in meta:
            rows.append("<p>截止点以起始幅值的 1/√2 为参考，取首次下穿。</p>")
    if c.axis == "time":
        rows.append(
            "<p>峰值取绝对值的最大值。频率按同向过门限的中位周期计算。门限为观测范围中点，边沿采用 10% 到 90%。非周期信号的高电平占比按当前时间窗统计。</p>"
        )
    if "board" in meta:
        rows.append("<p>板图映射　" + escape(str(meta["board"])) + "</p>")
    return "".join(rows) + "</body></html>"
