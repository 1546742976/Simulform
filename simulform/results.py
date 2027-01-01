"""Portable numeric results, click probes and human-readable offline reports."""

from __future__ import annotations

import csv
import html
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

from .dc import Result
from .project import Project, atomic_write, write_json


def display_value(value, places):
    """Keep small signed readings visible without changing exported numeric data."""
    if 0 < abs(value) < 10.0**-places:
        return f"{value:.3g}"
    return f"{value or 0.0:.{places}f}"


def voltage_at(poly, x, y):
    a, b, c = poly
    dx, dy = x - a[0], y - a[1]
    u, v = b - a, c - a
    det = u[0] * v[1] - u[1] * v[0]
    if abs(det) < 1e-20:
        return None
    q = (dx * v[1] - dy * v[0]) / det
    s = (u[0] * dy - u[1] * dx) / det
    return np.array([1.0 - q - s, q, s])


def report_outline(board):
    """Simplified outline for display only. Never use it for the field solution."""
    from shapely import get_parts, union_all

    solid = board.outline.difference(union_all(board.holes)) if board.holes else board.outline
    area = solid.simplify(max(board.size) / 6000, preserve_topology=True)
    rings = []
    count = 0
    for part in get_parts(area):
        if part.geom_type != "Polygon":
            continue
        for ring in [part.exterior, *part.interiors]:
            count += len(ring.coords)
            if count > 24000:
                return []
            rings.append([[round(x, 6), round(y, 6)] for x, y in ring.coords])
    return rings


def hotspots(board, heat, limit=10):
    """Physical local maxima, separated by at least two thermal cells."""
    from scipy.ndimage import maximum_filter

    data = np.nan_to_num(heat.temp_c, nan=-np.inf)
    points = np.argwhere((data == maximum_filter(data, size=3, mode="nearest")) & np.isfinite(data))
    if not len(points):
        return []
    order = np.argsort(-data[tuple(points.T)], kind="stable")
    dx, dy = heat.spacing
    x0, y0 = heat.bounds[:2]
    result = []
    pads = [p for p in board.pads if p.ref]
    search = cKDTree([p.pos for p in pads]) if pads else None
    for i in order:
        row, col = points[i]
        x, y = x0 + (col + 0.5) * dx, y0 + (row + 0.5) * dy
        if any(math.hypot(r["x_mm"] - x, r["y_mm"] - y) < max(1.5, 2 * max(dx, dy)) for r in result):
            continue
        temp = float(data[row, col])
        if temp - heat.ambient_c < 1.0e-6:
            break
        near = pads[search.query((x, y))[1]].name if search else ""
        result.append(
            dict(
                x_mm=float(x),
                y_mm=float(y),
                temperature_c=temp,
                rise_c=temp - heat.ambient_c,
                nearest_pad=near,
            )
        )
        if len(result) >= limit:
            break
    return result


@dataclass
class Run:
    meta: dict
    fields: dict[str, np.ndarray]

    @classmethod
    def from_result(cls, project: Project, index: int, result: Result):
        nw, e = result.network, result.electrical
        b = project.board
        layers = nw.layers
        temp = result.heat
        fields = dict(
            xy=nw.xy,
            layers=layers,
            net=nw.net_ids,
            volts=e.volts[nw.nodes],
            drop=np.abs(e.delta[nw.nodes]) * 1000,
            density=np.linalg.norm(e.current_density, axis=1),
            jxy=e.current_density,
            loss=e.losses / nw.area * 1000,
            watts=e.losses,
        )
        if temp is not None:
            fields["temp"] = temp.temp_c
            # The last electrical solve precedes the thermal convergence check.
            # Preserve the actual copper temperatures used for its resistances.
            if e.sheet_temperature is not None:
                fields["sheet_temperature"] = e.sheet_temperature
                fields["barrel_temperature"] = e.barrel_temperature
        case = result.case
        import platform

        from . import __version__

        meta = dict(
            schema=1,
            version=__version__,
            platform=platform.platform(),
            engine="Simulform P1",
            reference=list(case.source.negative),
            signature=project.signature(index),
            board=b.title,
            bounds_mm=list(b.outline.bounds),
            outline_mm=report_outline(b),
            source=b.source_format,
            fingerprint=b.fingerprint,
            condition=case.name,
            scenario=case.data(),
            nets=nw.nets,
            layers=[l.name for l in b.layers],
            assumptions=result.assumptions,
            notes=result.notes,
            terminal_v={
                pid: float(e.volts[n]) for pid, n in nw.terminals.items() if np.isfinite(e.volts[n])
            },
            copper_um=nw.materials.copper_um.tolist(),
            z_mm=nw.materials.z.tolist(),
            rho20=nw.materials.rho20,
            plating_um=nw.materials.plating_um,
            loads=[asdict(l) for l in result.loads],
            branches=list(result.branches()),
            source_a=e.source_a,
            port_resistance_ohm=e.port_resistance,
            copper_w=result.copper_w,
            total_loss_w=e.loss_w,
            kcl_error_a=e.kcl_error_a,
            power_error=e.power_error,
            mesh_change=result.mesh_change,
            triangles=len(nw.area),
            iterations=result.iterations,
            max_density=float(np.max(fields["density"], initial=0.0)),
            heat=None,
            probes=[],
        )
        # One driven load spans a single current mode. Preserve its rail
        # origins and off-mesh voltages so a point query need not refactor G.
        if sum(q.amps > 0 for q in case.loads) == 1:
            high = nw.components == nw.components[nw.plus]
            fields["supply"] = high[nw.nodes[:, 0]]
            meta["electrodes"] = {
                pid: (bool(high[n]), float(e.delta[n]))
                for pid, n in nw.terminals.items()
                if np.isfinite(e.volts[n])
            }
            fields["wall_delta"] = np.array(
                [
                    (high[b.a], e.delta[b.a], e.delta[b.b])
                    for b in nw.branches
                    if b.kind in ("via", "pth") and np.isfinite(e.volts[b.a])
                ],
                dtype=float,
            ).reshape(-1, 3)
        if temp is not None:
            meta["heat"] = dict(
                bounds=temp.bounds,
                spacing=temp.spacing,
                peak=temp.peak,
                ambient_c=temp.ambient_c,
                power_w=temp.power_w,
                balance_w=temp.balance_w,
                dissipated_w=temp.dissipated_w,
                residual_c=temp.residual_c,
            )
        meta["hotspots"] = hotspots(b, temp) if temp else []
        run = cls(meta, fields)
        # A plated hole has no triangle at its centre. Use the barrel node on
        # the mounting face, not the voltage at the far end of the plating.
        walls = {}
        for br in nw.branches:
            if br.kind == "pth":
                for layer, node in [(br.start, br.a), (br.end, br.b)]:
                    if np.isfinite(e.volts[node]):
                        walls[br.ident, layer] = float(e.volts[node])
        probe_ids = dict.fromkeys(b.pad(name).ident for name in [*case.pins(), *case.probes])
        for ident in probe_ids:
            pad = b.by_id[ident]
            v = meta["terminal_v"].get(pad.ident)
            side = b.terminal_layer(pad)
            if v is None:
                v = walls.get((pad.ident, side))
            if v is None:
                hit = run.probe(*pad.pos, side)
                if hit and hit.get("net") == pad.net:
                    v = hit["volts"]
            if v is None:
                import shapely as sh

                for (net, k), g, n in nw.flat:
                    if (
                        net == pad.net
                        and k == side
                        and np.isfinite(e.volts[n])
                        and g.covers(sh.Point(pad.pos))
                    ):
                        v = float(e.volts[n])
                        break
            meta["probes"].append(
                dict(
                    pin=pad.name,
                    id=pad.ident,
                    net=pad.net,
                    layer=side + 1,
                    x_mm=pad.pos[0],
                    y_mm=pad.pos[1],
                    volts=v,
                    temperature_c=run.temperature(*pad.pos),
                )
            )
            if v is None:
                meta["notes"].append(f"{pad.name} 没有可用电位，未插入猜测值")
        return run

    def save(self, folder):
        d = Path(folder)
        d.mkdir(parents=True, exist_ok=True)
        np.savez(d / "fields.npz", **self.fields)
        write_json(d / "run.json", self.meta)

    @classmethod
    def load(cls, folder):
        d = Path(folder)
        meta = json.loads((d / "run.json").read_text("utf8"))
        with np.load(d / "fields.npz", allow_pickle=False) as f:
            fields = dict(f)
        return cls(meta, fields)

    def matches(self, project, index):
        return self.meta["signature"] == project.signature(index)

    def temperature(self, x, y):
        h = self.meta.get("heat")
        if not h:
            return None
        x0, y0, _, _ = h["bounds"]
        j = math.floor((x - x0) / h["spacing"][0])
        i = math.floor((y - y0) / h["spacing"][1])
        t = self.fields["temp"]
        if 0 <= i < t.shape[0] and 0 <= j < t.shape[1] and np.isfinite(t[i, j]):
            return float(t[i, j])
        return None

    def locate(self, x, y, layer):
        """Return the physical triangle and interpolation weights, if covered."""
        f = self.fields
        if not hasattr(self, "_trees"):
            self._trees = {}
        if layer not in self._trees:
            indices = np.flatnonzero(f["layers"] == layer)
            triangles = f["xy"][indices]
            centers = triangles.mean(axis=1)
            # A long triangle can contain the probe while many smaller
            # triangles have closer centroids. Bound each by its furthest
            # vertex, then use the exact barycentric test below.
            radii = np.zeros(len(indices))
            for vertex in range(3):
                delta = triangles[:, vertex] - centers
                np.maximum(radii, np.hypot(delta[:, 0], delta[:, 1]), out=radii)
            radii = np.nextafter(radii, np.inf)
            self._trees[layer] = (indices, cKDTree(centers), radii, radii.max(initial=0.0))
        indices, tree, radii, limit = self._trees[layer]
        nearby = tree.query_ball_point((x, y), r=limit)
        if not nearby:
            return None
        candidates = np.asarray(nearby)
        delta = tree.data[candidates] - (x, y)
        distances = np.hypot(delta[:, 0], delta[:, 1])
        keep = distances <= radii[candidates]
        candidates = candidates[keep]
        # Distance, then triangle order, resolves a point on a shared edge.
        for idx in candidates[np.lexsort((candidates, distances[keep]))]:
            i = indices[idx]
            weights = voltage_at(f["xy"][i], x, y)
            if weights is None or min(weights) < -1.0e-7:
                continue
            return i, weights
        return None

    def probe(self, x, y, layer):
        hit = self.locate(x, y, layer)
        if hit is None:
            return None
        f = self.fields
        i, weights = hit
        return dict(
            net=self.meta["nets"][f["net"][i]],
            volts=float(weights @ f["volts"][i]),
            drop_mv=float(weights @ f["drop"][i]),
            density=float(f["density"][i]),
            loss_mw_mm2=float(f["loss"][i]),
            temp_c=self.temperature(x, y),
        )


def write_rows(path, rows, columns=()):
    import io

    f = io.StringIO(newline="")
    out = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else columns)
    out.writeheader()
    for d in rows:
        out.writerow(
            {
                k: ("'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v)
                for k, v in d.items()
            }
        )
    atomic_write(path, f.getvalue().encode("utf-8-sig"))


def summary_row(run):
    m = run.meta
    worst = max(m["loads"], key=lambda q: q["drop_v"])
    return dict(
        case=m["condition"],
        volts=m["scenario"]["source"]["volts"],
        amps=m["source_a"],
        worst_load=worst["name"],
        min_v=worst["voltage_v"],
        drop_mv=worst["drop_v"] * 1.0e3,
        copper_mw=m["copper_w"] * 1.0e3,
        loss_mw=m["total_loss_w"] * 1.0e3,
        max_a_mm2=m["max_density"] if m["triangles"] else None,
        max_barrel_a_mm2=max(
            (b["density_a_mm2"] for b in m["branches"] if b.get("density_a_mm2") is not None), default=None
        ),
        peak_c=m["heat"]["peak"][2] if m["heat"] else None,
    )


def export_reports(folder, runs, board=None):
    """Write only new output artefacts. Source file names are never used as paths."""
    dest = Path(folder)
    dest.mkdir(parents=True, exist_ok=True)
    rows = [summary_row(r) for r in runs]
    if not rows:
        raise ValueError("没有可导出的有效工况")
    write_rows(dest / "comparison.csv", rows)
    from .board_report import render

    body = [
        '<h2 id="details">工况对比</h2>',
        "<p>以下结果来自直流有限元计算，温度为板面等效稳态温度。芯片结温和实物测试需另行核验。</p>",
        "<table><tr><th>工况</th><th>电流 A</th><th>最低电压 V</th><th>回路压降 mV</th><th>铜损 mW</th><th>最高温度 °C</th></tr>",
    ]
    esc = html.escape
    for scene, r in enumerate(rows):
        peak = "—" if r["peak_c"] is None else display_value(r["peak_c"], 3)
        body.append(
            f"""<tr data-scene="{scene}"><td><button type="button" class="pick">{esc(r["case"])}</button></td>"""
            f"<td>{r['amps']:.5g}</td><td>{display_value(r['min_v'], 6)}</td>"
            f"<td>{display_value(r['drop_mv'], 5)}</td><td>{display_value(r['copper_mw'], 5)}</td>"
            f"<td>{peak}</td></tr>"
        )
    body.append("</table>")
    for i, run in enumerate(runs, 1):
        name = f"case-{i:02d}"
        d = dest / name
        m = run.meta
        run.save(d)
        for key in ["loads", "branches", "probes"]:
            write_rows(d / (key + ".csv"), m[key], ("id", "kind", "net", "current_a", "loss_w"))
        if m.get("port_resistance_ohm"):
            incremental = []
            for load, port in zip(m["loads"], m["port_resistance_ohm"], strict=True):
                incremental.append(
                    dict(
                        load=load["name"],
                        amps=load["amps"],
                        feed_ohm=port[0] if port else None,
                        return_ohm=port[1] if port else None,
                        shared_drop_v=load["drop_v"] - sum(port) * load["amps"] if port else None,
                    )
                )
            write_rows(d / "load-steps.csv", incremental)
        if m["heat"]:
            write_rows(
                d / "hotspots.csv",
                m.get("hotspots", []),
                ("x_mm", "y_mm", "temperature_c", "rise_c", "nearest_pad"),
            )
            temp = run.fields["temp"]
            np.savetxt(d / "temperature-c.csv", temp, delimiter=",", fmt="%.6f")
        body.append(
            f"""<section id="{name}"><h2>{esc(m["board"])} · {esc(m["condition"])}</h2>"""
            f"<p>{esc(m['source'])}　{m['triangles']:,} 个单元　电流残差 {m['kcl_error_a']:.3g} A"
            f"　功率相对残差 {m['power_error']:.3g}</p><small>板图 SHA-256 / 内置编号　{esc(m['fingerprint'])}</small>"
            f"<p>来源电压 {m['scenario']['source']['volts']:g} V　"
            f"铜厚 µm　{esc(str(m['copper_um']))}　孔铜厚 {m['plating_um']:g} µm</p>"
            "<table><tr><th>负载</th><th>电流 A</th><th>供电压降 mV</th><th>回流压降 mV</th><th>负载电压 V</th></tr>"
        )
        for load in m["loads"]:
            body.append(
                f"<tr><td>{esc(load['name'])}</td><td>{load['amps']:.6g}</td>"
                f"<td>{display_value(load['supply_drop_v'] * 1e3, 5)}</td>"
                f"<td>{display_value(load['return_drop_v'] * 1e3, 5)}</td>"
                f"<td>{display_value(load['voltage_v'], 6)}</td></tr>"
            )
        body.append("</table>")
        for key, title in [("max_a_mm2", "铜面"), ("max_barrel_a_mm2", "孔壁")]:
            if (peak := rows[i - 1][key]) is not None:
                body.append(f"<p>{title}最大电流密度 {peak:.6g} A/mm²</p>")
        if m.get("port_resistance_ohm") and any(m["port_resistance_ohm"]):
            body.append(
                f'<p><a href="{name}/load-steps.csv">负载阶跃等效电阻</a>　固定其他支路电流和铜温。零电流支路留空。</p>'
            )
        if m["heat"]:
            h = m["heat"]
            body.append(
                f"<p>环境 {h['ambient_c']:g} °C　最高温度 {display_value(h['peak'][2], 3)} °C　"
                f"热点坐标 ({h['peak'][0]:.3f}, {h['peak'][1]:.3f}) mm　热平衡偏差 {h['balance_w']:.2g} W</p>"
            )
        if m.get("mesh_change") is not None:
            body.append(f"<p>网格加密前后回路压降最大相对变化 {m['mesh_change']:.3%}</p>")
        for item in m["assumptions"] + m["notes"]:
            body.append(f"<p>{esc(str(item))}</p>")
        body.append(
            f'<p><a href="{name}/loads.csv">负载</a>　<a href="{name}/probes.csv">测点</a>　<a href="{name}/branches.csv">过孔和支路</a>　'
            f'<a href="{name}/run.json">条件和结果</a></p></section>'
        )
    atomic_write(dest / "report.html", render(runs, rows, body, board))
    return dest / "report.html"
