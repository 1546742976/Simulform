"""Self-contained board comparison. No external requests or web server required."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import zlib
from pathlib import Path

import numpy as np

# Keep standalone previews small enough to open on a laptop. The NPZ files
# always retain the unabridged, double-precision solution.
MAX_ENCODED = 48 * 1024 * 1024


class Blocks:
    """Deduplicate identical meshes across operating points."""

    def __init__(self):
        self.keys = {}
        self.data = []
        self.size = 0

    def add(self, values):
        raw = np.ascontiguousarray(values, dtype="<f4").tobytes()
        key = hashlib.sha256(raw).digest()
        if key in self.keys:
            return self.keys[key]
        if self.size >= MAX_ENCODED:
            return None
        compressed = zlib.compress(raw, 1)
        if self.size + (4 * ((len(compressed) + 2) // 3)) > MAX_ENCODED:
            return None
        ref = len(self.data)
        block = base64.b64encode(compressed).decode("ascii")
        self.keys[key] = ref
        self.data.append(block)
        self.size += len(block)
        return ref


def _scene(run, row, blocks):
    m, f = run.meta, run.fields
    if "bounds_mm" in m:
        bounds = m["bounds_mm"]
    elif m["heat"]:
        bounds = m["heat"]["bounds"]
    else:
        points = f["xy"].reshape(-1, 2)
        bounds = [*points.min(axis=0), *points.max(axis=0)]
    s = dict(
        name=m["condition"],
        board=m["board"],
        bounds=bounds,
        outlines=m.get("outline_mm", []),
        nets=m["nets"],
        row=row,
        layers=[],
        heat=None,
        limits={},
        warnings=m["notes"],
        mode="精确仿真" if m["scenario"]["settings"]["precise"] else "快速估算",
        mesh=m["scenario"]["settings"]["mesh_mm"],
        assumptions=m["assumptions"],
        pins=m["probes"][:250],
    )
    for metric in ("drop", "density", "loss"):
        a = f[metric]
        if metric == "drop":
            hi = float(np.nanmax(a, initial=0))
        else:
            hi = float(np.percentile(a, 99.7)) if a.size else 0.0
            if hi <= 0:
                hi = float(np.nanmax(a, initial=0))
        s["limits"][metric] = [0.0, hi, float(np.nanmax(a, initial=0))]
    if m["heat"]:
        temp = f["temp"]
        baseline = m["heat"]["ambient_c"]
        peak = float(np.nanmax(temp))
        s["limits"]["temp"] = [min(float(np.nanmin(temp)), baseline), peak, peak]
        s["limits"]["rise"] = [0.0, peak - baseline, peak - baseline]
        # Subtract at solver precision. A float32 temperature of 20.1 °C would
        # otherwise create a spurious rise on a board at exactly ambient.
        s["heat"] = dict(
            block=blocks.add(temp - baseline), shape=temp.shape, ambient=baseline, peak=m["heat"]["peak"]
        )
    for k in np.unique(f["layers"]):
        ids = np.flatnonzero(f["layers"] == k)
        # Local coordinates minimize precision loss on layouts far from (0,0).
        points = (f["xy"][ids] - bounds[:2]).reshape(-1, 6)
        mesh = blocks.add(np.column_stack((points, f["net"][ids])))
        values = None
        if mesh is not None:
            values = blocks.add(np.column_stack((f["drop"][ids], f["density"][ids], f["loss"][ids])))
        s["layers"].append(dict(number=int(k) + 1, title=m["layers"][k], mesh=mesh, values=values))
    return s


def report_data(runs, rows):
    pool = Blocks()
    scenes = [_scene(run, row, pool) for run, row in zip(runs, rows, strict=True)]
    return dict(scenes=scenes, blocks=pool.data)


def layout(board):
    """Faint physical landmarks behind the fields. Never used for probing or solving."""
    from shapely import get_parts

    if len(board.pads) + len(board.traces) + len(board.vias) > 20000:
        return None
    total = 0

    def path(points):
        nonlocal total
        total += len(points)
        return [[round(x, 5), round(y, 5)] for x, y in points]

    pads = []
    traces = []
    vias = []
    for obj in board.pads:
        for layers, shape in obj.land_groups():
            if not layers or shape.is_empty:
                continue
            if obj.drill > 0 and obj.lands:
                shape = shape.difference(obj.hole())
            for poly in get_parts(shape.simplify(0.005, preserve_topology=True)):
                if poly.geom_type != "Polygon" or poly.is_empty:
                    continue
                rings = [path(poly.exterior.coords), *(path(q.coords) for q in poly.interiors)]
                if obj.drill > 0 and not obj.lands:
                    rings.append(path(obj.hole().simplify(0.005).exterior.coords))
                pads.append(([k + 1 for k in layers], rings))
        if total > 90000:
            return None
    for t in board.traces:
        if total + len(t.points) > 90000:
            return None
        if t.width > 0 and len(t.points) > 1:
            traces.append((t.layer + 1, t.width, path(t.points)))
    for v in board.vias:
        if v.layers and v.diameter > v.drill > 0:
            vias.append(([k + 1 for k in v.layers], *v.pos, v.diameter, v.drill))
    return dict(pads=pads, traces=traces, vias=vias)


def render(runs, rows, body, board=None):
    data = report_data(runs, rows)
    if board is not None and all(r.meta["fingerprint"] == board.fingerprint for r in runs):
        data["layout"] = layout(board)
    source = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    source = source.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    template = Path(__file__).with_name("board_report.html").read_text("utf8")
    before, rest = template.split("<!--DETAILS-->")
    middle, end = rest.split("<!--DATA-->")
    title = html.escape(runs[0].meta["board"])
    return (before.replace("{{TITLE}}", title) + "\n".join(body) + middle + source + end).encode("utf8")
