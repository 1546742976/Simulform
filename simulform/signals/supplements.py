"""Additional engineering files shared by the report writer and the desktop."""

from __future__ import annotations

import csv
from html import escape

import numpy as np

from ..project import atomic_write
from .charts import Chart, modes
from .report import scroll_plot


def network_suffix(c):
    return ".s" + str(c.info.get("touchstone", {}).get("ports", 1)) + "p"


def output_network(path, c):
    from .touchstone import Network, write_network

    if c.info.get("port"):
        raw = c.info["port"]
        gamma = np.asarray(raw["s11_re"]) + 1j * np.asarray(raw["s11_im"])
        return write_network(path, Network(raw["frequency_hz"], gamma[:, None, None], raw["z0_ohm"]))
    return write_network(path, c)


def columns(path, data):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(list(data))
        for row in zip(*data.values(), strict=True):
            out.writerow([v if np.isfinite(v) else "" for v in row])


def additional(c, root):
    links = {}
    for name, attr, desc in (("channel", "channel_response", "通道频响"), ("port", "port", "天线端口")):
        if attr not in c.info:
            continue
        data = {k: v for k, v in c.info[attr].items() if isinstance(v, (list, np.ndarray))}
        file = name + ".csv"
        columns(root / file, data)
        links[file] = desc + " CSV"
    if c.info.get("touchstone") or c.info.get("port"):
        net = output_network(root / ("network" + network_suffix(c)), c)
        links[net.name] = "Touchstone 网络"
    if c.info.get("rf_points"):
        from .rf import rf_points

        columns(root / "rf.csv", rf_points(c))
        links["rf.csv"] = "射频测量 CSV"

    plots = []
    for key, txt in modes(c).items():
        chart = Chart(c, key)
        if key == "eye":
            with (root / "eye.csv").open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(
                    ["phase_ui", "relative_time_s"] + [f"window_{i + 1}_v" for i in range(len(chart.volts))]
                )
                w.writerows(zip(chart.axis, chart.axis * chart.eye["ui_s"], *chart.volts, strict=True))
            links["eye.csv"] = "折叠波形 CSV"
        filename = key + ".svg"
        svg = chart.render(956, 420, True)
        atomic_write(root / filename, svg.encode("utf8"))
        picked = "　".join(escape(k + "  " + v) for k, v in chart.read(chart.sample).items())
        plots.append(
            f'<figure><figcaption><a href="{filename}">{escape(txt)}　SVG</a></figcaption>'
            f"{scroll_plot(svg, txt)}<p>{picked}</p></figure>"
        )

    if links:
        plots.insert(
            0,
            "<p>"
            + "　".join(f'<a href="{escape(name)}">{label}</a>' for name, label in links.items())
            + "</p>",
        )
    return "".join(plots)
