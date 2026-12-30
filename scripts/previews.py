"""Render compact traces for the gallery from checked-in default experiments."""

import json
from pathlib import Path

import numpy as np
from shapely import LineString

from simulform.project import atomic_write
from simulform.signals.lab import TITLES, recipe, run_lab
from simulform.signals.report import engineering

EXAMPLES = {
    "pwm": ("I(LA)",),
    "threephase": ("I(LA)", "I(LB)", "I(LC)"),
    "spi": ("V(MOSI)",),
    "i2c": ("V(SDA)",),
    "uart": ("V(RX)",),
    "can": ("V(FAR)",),
    "rs485": ("V(FAR)",),
    "mos": ("V(D)",),
    "adc": ("V(AMP)", "V(HOLD)"),
    "pair": ("V(C_AB)", "V(C_BA)"),
    "opamp": ("V(SENSOR)", "V(OUT)"),
    "diode": ("V(IN)", "V(OUT)"),
    "lowpass": ("V(OUT) 幅值",),
    "xtalk": ("V(NEXT)", "V(FEXT)"),
    "skew": ("V(P)", "V(N)"),
    "tdr": ("V(TX)", "V(RX)"),
    "touchstone": ("S21 幅值", "S11 幅值"),
    "rfline": ("S21 幅值",),
    "rfmatch": ("S11 幅值",),
    "dipole": ("E", "H"),
    "array": ("E", "H"),
    "patch": ("E", "H"),
}


def preview(key):
    c = run_lab(recipe(key))
    channels = c.channels()
    names = EXAMPLES.get(key)
    if c.info.get("eye"):
        names = ("V(RX)",)
    if not names:
        names = (next((k for k in ("V(C)", "V(OUT)", "V(IN)") if k in channels), next(iter(channels))),)
    unit = channels[names[0]][1]
    assert all(channels[k][1] == unit for k in names)
    y = np.array([channels[k][0] for k in names])
    x = np.log10(c.x) if c.axis == "frequency" else c.x
    if c.info.get("eye"):
        eye = c.info["eye"]
        mask = (x >= eye["origin_s"]) & (x <= eye["origin_s"] + 18 * eye["ui_s"])
        x = x[mask] - eye["origin_s"]
        y = y[:, mask]
    lo, hi = float(y.min()), float(y.max())
    if len(x) > 1:
        x = (x - x.min()) / np.ptp(x) * 800
        span = engineering(float(c.x[-1]), c.x_unit, 3)
        if c.info.get("eye"):
            span = "前 18 UI"
        if c.axis == "frequency":
            span = engineering(float(c.x[0]), c.x_unit, 3) + " – " + span
    else:
        x = np.array([0, 800])
        y = np.repeat(y, 2, axis=1)
        span = "工作点"
    points = []
    for trace in y:
        ordinate = 200 * (hi - trace) / (hi - lo) if hi > lo else np.full(len(x), 100)
        pts = LineString(np.column_stack([x, ordinate])).simplify(0.65, preserve_topology=False)
        points.append(np.rint(np.asarray(pts.coords)).astype(int).tolist())
    return dict(
        names=names, span=span, peak=engineering(hi, unit, 3), low=engineering(lo, unit, 3), points=points
    )


if __name__ == "__main__":
    result = {key: preview(key) for key in TITLES}
    f = Path(__file__).resolve().parents[1] / "simulform/ui/previews.json"
    text = (
        "{\n"
        + ",\n".join(
            '  "' + k + '": ' + json.dumps(v, ensure_ascii=False, separators=(",", ":"))
            for k, v in result.items()
        )
        + "\n}\n"
    )
    atomic_write(f, text.encode("utf-8"))
    print(len(result), "previews from simulation", len(text), "characters")
