"""Shared numerical plots for the Qt workbench and standalone reports.

All coordinates and readouts are derived from a Capture. No dependency on a
display server, a browser or precomputed example data.
"""

from __future__ import annotations

import base64
import math
import struct
import zlib
from dataclasses import dataclass
from html import escape

import numpy as np

from .report import PALETTE, limits, thin
from .report import engineering as eng
from .rf_view import OPEN_TOLERANCE, return_loss_text, vswr_text

INK = "#d1e2ef"
MUTED = "#a8c1d3"
GRID = "#31485b"
STRONG = "#5e8195"
GOLD = "#ffbd5c"
BG = "#101e2c"
TICK_SIZE = 11


def _tick_width(text):
    # SVG reports can be generated without a GUI and viewed in a different
    # system font. Budget two thirds of an em per numeric or SI-label glyph.
    return math.ceil(len(text) * TICK_SIZE * 2 / 3)


def _vertical_axis(values, unit, digits):
    ticks = [(v, eng(v, unit, digits)) for v in values]
    # Leave space for the full signed label, the grid gap and an outer inset.
    return max(68, 17 + max(_tick_width(label) for _, label in ticks)), ticks


def modes(c):
    views = {}
    if "eye" in c.info:
        views["eye"] = "眼图"
    if "polar" in c.info:
        views["polar"] = "极坐标"
    if "smith" in c.info:
        views["smith"] = "史密斯图"
    if c.info.get("channel_response"):
        views["response"] = "通道频响"
    if c.info.get("port"):
        views["port"] = "端口反射"
        views["impedance"] = "端口史密斯图"
    return views


def db(value):
    return 20 * np.log10(np.maximum(np.abs(value), 1e-18))


def impedance(gamma, reference):
    if abs(1.0 - gamma) <= OPEN_TOLERANCE:
        return None
    return reference * (1 + gamma) / (1 - gamma)


def read_impedance(gamma, z0):
    z = impedance(gamma, z0)
    return {
        "端口阻抗": "开路"
        if z is None
        else f"{z.real:.5g} {('−' if z.imag < 0 else '+')} j{abs(z.imag):.5g} Ω",
        "反射系数": f"{abs(gamma):.5g}  ∠ {np.angle(gamma, deg=True):.4g}°",
        "回波损耗": return_loss_text(gamma),
        "驻波比": vswr_text(gamma),
        "参考阻抗": eng(z0, "Ω"),
    }


def png_rgb(im):
    """Encode an opaque density map for both SVG 1.1 and QSvgRenderer."""

    def chunk(kind, payload):
        return (
            struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))
        )

    h, w, bands = im.shape
    assert bands == 3
    scanlines = np.column_stack((np.zeros(h, dtype=np.uint8), im.reshape(h, w * 3)))
    image = b"\x89PNG\r\n\x1a\n"
    image += chunk(b"IHDR", struct.pack(">2I5B", w, h, 8, 2, 0, 0, 0))
    image += chunk(b"IDAT", zlib.compress(scanlines.tobytes(), 5)) + chunk(b"IEND", b"")
    return base64.b64encode(image).decode("ascii")


def density(y, lo, hi, w=1060, h=432, *, phases=None):
    """Count every segment passing through each column, without aliasing verticals."""
    if phases is None:
        phases = np.arange(y.shape[1])
    t = np.interp(np.linspace(phases[0], phases[-1], w + 1), phases, np.arange(len(phases)))
    columns = np.minimum(w - 1, ((phases - phases[0]) * w / (phases[-1] - phases[0])).astype(int))
    left = np.minimum(t.astype(int), y.shape[1] - 2)
    frac = t - left
    counts = np.zeros((h + 1, w), dtype=np.int32)
    offset = np.arange(w)
    for start in range(0, len(y), 64):
        batch = y[start : start + 64]
        interp = (1 - frac) * batch[:, left] + frac * batch[:, left + 1]
        rows = np.clip(np.rint((hi - interp) / (hi - lo) * (h - 1)), 0, h - 1).astype(np.int32)
        top = np.minimum(rows[:, :-1], rows[:, 1:])
        bottom = np.maximum(rows[:, :-1], rows[:, 1:]) + 1
        # A narrow peak may turn around inside a pixel. Include those
        # internal vertices without giving that trace extra density.
        peaks = np.clip(np.rint((hi - batch) / (hi - lo) * (h - 1)), 0, h - 1).astype(np.int32)
        cells = (np.arange(len(batch))[:, None], columns)
        np.minimum.at(top, cells, peaks)
        np.maximum.at(bottom, cells, peaks + 1)
        for sign, r in ((1, top), (-1, bottom)):
            np.add.at(counts, (r, offset), sign)
    np.cumsum(counts, axis=0, out=counts)
    hits = counts[:-1]
    # Weight adjacent pixels by 17/50. Index a small lookup table by
    # weighted count instead of holding several full RGB float rasters.
    bright = hits * 50
    bright[1:] += hits[:-1] * 17
    bright[:-1] += hits[1:] * 17
    scale = np.log1p(np.arange(bright.max() + 1) / 50)
    scale /= max(1, scale[-1])
    anchors = [0, 0.045, 0.22, 0.48, 0.78, 1]
    lut = np.array(
        [(16, 30, 44), (27, 76, 125), (42, 154, 209), (54, 230, 203), (239, 230, 101), (255, 165, 64)]
    )
    palette = np.stack([np.interp(scale, anchors, channel) for channel in lut.T], axis=-1).astype(np.uint8)
    return palette[bright]


@dataclass
class Canvas:
    width: int
    height: int

    def __post_init__(self):
        self.parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{self.width}" height="{self.height}" viewBox="0 0 {self.width} {self.height}" role="img">',
            f'<rect width="{self.width}" height="{self.height}" fill="{BG}"/>',
        ]

    def text(self, x, y, txt, color=INK, anchor="start", size=12):
        self.parts.append(
            f'<text x="{x:.3f}" y="{y:.3f}" font-size="{size}" text-anchor="{anchor}" fill="{color}">{escape(str(txt))}</text>'
        )

    def line(self, x, y, x1, y1, color=GRID, width=1, dash=False):
        attr = ' stroke-dasharray="5 5"' if dash else ""
        self.parts.append(
            f'<line x1="{x:.3f}" y1="{y:.3f}" x2="{x1:.3f}" y2="{y1:.3f}" stroke="{color}" stroke-width="{width}"{attr}/>'
        )

    def circle(self, x, y, r, col=GRID, width=1, fill="none"):
        self.parts.append(
            f'<circle cx="{x:.3f}" cy="{y:.3f}" r="{r:.3f}" stroke="{col}" stroke-width="{width}" fill="{fill}"/>'
        )

    def trace(self, x, y, color=PALETTE[0], width=1.9):
        if len(x) == 1:
            self.circle(x[0], y[0], 3, color, 2)
            return
        pts = " ".join(f"{a:.3f},{b:.3f}" for a, b in zip(x, y, strict=True))
        self.parts.append(
            f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linejoin="round"/>'
        )

    def image(self, x, y, w, h, data):
        self.parts.append(
            f'<image x="{x}" y="{y}" width="{w}" height="{h}" preserveAspectRatio="none" xlink:href="data:image/png;base64,{data}"/>'
        )

    def finish(self):
        return "".join(self.parts) + "</svg>"


class Chart:
    """One numerical coordinate system. Selection remains stable on resize."""

    def __init__(self, c, mode):
        self.c = c
        self.mode = mode
        self.title = modes(c)[mode]
        self.sample = 0
        self.axis = np.asarray(c.x)
        self.point_sets = []
        self.image = ""
        if mode == "eye":
            from .si import fold

            self.eye = c.info["eye"]
            self.axis, self.volts = fold(c, probes=True)
            self.sample = int(np.searchsorted(self.axis, self.eye["sample_ui"]))
            # Group by transmitted data, even when the receiver gets a bit
            # wrong. Sorting by voltage would hide all such crossings.
            logic = [row.get("logic") for row in c.events]
            self.bits = None
            if len(logic) == len(self.volts) and all(bit in (0, 1) for bit in logic):
                self.bits = np.asarray(logic, dtype=bool)
            self.bounds = limits([self.volts, self.eye["threshold_v"]])
            lower, upper = self.bounds
            if lower < 0 < upper and abs(lower + upper) < 0.1 * (upper - lower):
                half = max(abs(lower), upper)
                self.bounds = (-half, half)
            self.image = png_rgb(density(self.volts, *self.bounds, phases=self.axis))
        elif mode == "polar":
            self.polar = c.info["polar"]
            self.names = self.polar["channels"]
            self.sample = self.polar.get("cut_peak_index")
            if self.sample is None:
                self.sample = int(np.argmax(np.maximum.reduce([c.values[k] for k in self.names])))
            self.cut_peak = c.info.get("readings", {}).get("切面采样峰值")
            self.target = c.info.get("measurements", {}).get("steering_deg")
        elif mode == "smith":
            s = c.info["smith"]
            self.name = s["channel"]
            self.transfer = c.info.get("rf", {}).get("transfer")
            if self.transfer:
                from .rf import rf_points

                self.rf = rf_points(c)
            self.z0 = float(s["z0"])
            self.gamma = c.values[self.name].astype(complex, copy=False)
            self.sample = int(np.clip(s.get("index", 0), 0, len(self.axis) - 1))
        elif mode in ("port", "impedance"):
            port = c.info["port"]
            self.axis = np.asarray(port["frequency_hz"])
            self.z0 = port["z0_ohm"]
            self.name = "S11"
            self.gamma = np.asarray(port["s11_re"]) + 1j * np.asarray(port["s11_im"])
            self.response = {"S11": self.gamma}
            self.sample = int(np.argmin(abs(self.gamma)))
            self.port_labels = {"最低 S11 频点": eng(self.axis[self.sample], "Hz", 7)}
            observe = c.info.get("measurements", {}).get("frequency_hz")
            if observe is not None:
                self.port_labels["方向图观察频率"] = eng(observe, "Hz", 7)
        elif mode == "response":
            ch = c.info["channel_response"]
            self.axis = np.array(ch["frequency_hz"])
            first, second = c.info.get("channel_labels", ["RX / VS", "Γ"])
            self.response = {
                first: np.asarray(ch["gain_real"]) + 1j * np.asarray(ch["gain_imag"]),
                second: np.asarray(ch["reflection_real"]) + 1j * np.asarray(ch["reflection_imag"]),
            }
            self.sample = (
                int(np.argmin(abs(self.axis - c.info["eye"]["ui_s"] ** -1 / 2)))
                if "eye" in c.info
                else len(self.axis) // 2
            )
        else:
            raise ValueError("没有该分析图")

    def read(self, i):
        if self.mode == "eye":
            a = self.eye
            y = self.volts[:, i]
            bad = "—"
            top = bottom = None
            if self.bits is not None:
                # At 1 UI each row advances one bit, at 2 UI two bits.
                bits = np.roll(self.bits, -int(self.axis[i]))
                hi, lo = y[bits], y[~bits]
                top = hi.min() if len(hi) else None
                bottom = lo.max() if len(lo) else None
                errors = np.count_nonzero(hi <= a["threshold_v"]) + np.count_nonzero(lo >= a["threshold_v"])
                bad = f"{errors} / {len(y)}"
            return {
                "相位": f"{self.axis[i]:.4g} UI",
                "相对时间": eng(self.axis[i] * a["ui_s"], "s"),
                "采样错误 / 总位数": bad,
                "低电平上界": eng(bottom, "V"),
                "高电平下界": eng(top, "V"),
                "判决门限": eng(a["threshold_v"], "V"),
                "叠加窗口": str(len(self.volts)),
            }
        if self.mode == "polar":
            values = {
                "切面角": eng(self.axis[i], "°"),
                **{str(k): eng(self.c.values[k][i], self.c.units[k]) for k in self.names},
            }
            if self.target is not None:
                values["目标扫描角"] = eng(self.target, "°")
            if self.cut_peak:
                values["切面采样峰值"] = self.cut_peak
            return values
        values = {"频率": eng(self.axis[i], "Hz", 7)}
        if self.mode in ("smith", "impedance", "port"):
            magnitude = abs(self.gamma[i])
            values[self.name] = eng(20 * np.log10(magnitude), "dB") if magnitude else "−∞ dB"
            values.update(read_impedance(self.gamma[i], self.z0))
            if self.mode in ("port", "impedance"):
                values.update(self.port_labels)
            if self.mode == "smith" and self.transfer:
                loss = self.rf["insertion_loss_db"][i]
                label = "模式转换衰减" if self.c.info["rf"].get("mode_conversion") else "插损"
                values[f"{self.transfer} {label}"] = eng(loss, "dB") if np.isfinite(loss) else "∞ dB"
                values[f"{self.transfer} 群延时"] = eng(self.rf["group_delay_s"][i], "s")
        else:
            for k, v in self.response.items():
                values[k] = eng(db(v[i]), "dB")
                values[k + " 相位"] = eng(np.angle(v[i], deg=True), "°")
        return values

    def select(self, x, y):
        if self.mode in ("eye", "response", "port"):
            return int(np.argmin(abs(self.point_sets[0][0] - x)))
        if self.mode == "polar":
            theta = math.degrees(math.atan2(x - self.cx, self.cy - y)) % 360
            return int(np.argmin(abs(self.axis - theta)))
        xp, yp = self.point_sets[0]
        return int(np.argmin((xp - x) ** 2 + (yp - y) ** 2))

    def polar_pointer(self, i):
        """Connect the centre to the outermost displayed cut at this angle."""
        points = ((float(x[i]), float(y[i])) for x, y in self.point_sets)
        return max(points, key=lambda p: math.hypot(p[0] - self.cx, p[1] - self.cy))

    def render(self, width=890, height=440, marker=False):
        w, h = max(260, int(width)), max(145, int(height))
        canvas = Canvas(w, h)
        self.point_sets = []
        if self.mode == "eye":
            self._eye(canvas, w, h)
        elif self.mode in ("response", "port"):
            self._response(canvas, w, h)
        elif self.mode == "polar":
            self._polar(canvas, w, h)
        else:
            self._smith(canvas, w, h)
        if marker:
            if self.mode == "polar":
                canvas.line(self.cx, self.cy, *self.polar_pointer(self.sample), "#dbf4ff", 1.1, True)
            for x, y in self.point_sets:
                canvas.circle(x[self.sample], y[self.sample], 4.5, "#fff", 1.8, "#126660")
        return canvas.finish()

    def _eye(self, canvas, w, h):
        eye = self.eye
        y0, y1 = 36, h - 36
        lo, hi = self.bounds
        n = max(2, min(8, ((y1 - y0) // 70) * 2))
        x0, ticks = _vertical_axis(np.linspace(lo, hi, n + 1), "V", 3)
        x1 = w - 19

        def sx(ui):
            return x0 + (x1 - x0) * ui / 2

        def sy(v):
            return y1 - (v - lo) / (hi - lo) * (y1 - y0)

        canvas.image(x0, y0, x1 - x0, y1 - y0, self.image)
        for i in range(9):
            at = i / 4
            canvas.line(sx(at), y0, sx(at), y1, STRONG if i % 4 == 0 else GRID, 0.7, True)
            if w >= 560 or i % 2 == 0:
                canvas.text(sx(at), y1 + 22, f"{at:g}", MUTED, "middle")
        for v, label in ticks:
            canvas.line(x0, sy(v), x1, sy(v), GRID, 0.7, True)
            canvas.text(x0 - 9, sy(v) + 4, label, MUTED, "end", TICK_SIZE)
        canvas.text(12, 21, eye["channel"], PALETTE[0])
        canvas.text(12, y1 + 22, "UI", MUTED)
        note = "1 UI = " + eng(eye["ui_s"], "s", 5 if w >= 420 else 3)
        if w >= 420:
            note = f"{len(self.volts)} × 2 UI     " + note
        canvas.text(x1, 21, note, INK, "end")
        if eye["top_v"] is None:
            subtitle = "眼图闭合"
            if w > 615:
                subtitle += (
                    f"   {eye['sample_ui']:.4g} UI  采样错误 " + self.read(self.sample)["采样错误 / 总位数"]
                )
            canvas.text(x0 + 4, 21, subtitle, GOLD)
        elif w > 615:
            subtitle = "眼高 " + eng(eye["height_v"], "V") + "      眼宽 " + eng(eye["width_ui"], "UI", 4)
            canvas.text(x0 + 4, 21, subtitle, GOLD)
        thresh = sy(eye["threshold_v"])
        canvas.line(x0, thresh, x1, thresh, "#af946d", 1, True)
        if eye["top_v"] is not None:
            # The first eye is used for voltage opening and the second for
            # timing opening. They share the same set of received symbols.
            x = sx(eye["sample_ui"])
            top, bottom = sy(eye["top_v"]), sy(eye["bottom_v"])
            canvas.line(x, top, x, bottom, GOLD, 1.8)
            for y in (top, bottom):
                canvas.line(x - 5, y, x + 5, y, GOLD, 1.8)
            left, right = sx(1 + eye["left_ui"]), sx(1 + eye["right_ui"])
            canvas.line(left, thresh, right, thresh, GOLD, 1.8)
            for x in (left, right):
                canvas.line(x, thresh - 5, x, thresh + 5, GOLD, 1.8)
        self.point_sets = [(sx(self.axis), np.full(len(self.axis), thresh))]

    def _response(self, canvas, w, h):
        y0, y1 = 38, h - 36
        hz = self.axis
        a, b = float(hz[0]), float(hz[-1])
        traces = {k: db(v) for k, v in self.response.items()}
        lo, hi = limits(list(traces.values()))
        lo = max(lo, -120.0) if hi > -85 else lo
        levels = np.linspace(lo, hi, max(3, min(9, (y1 - y0) // 46 + 1)))
        x0, levels = _vertical_axis(levels, "dB", 4)
        x1 = w - max(38, 8 + _tick_width(eng(b, "Hz", 4)) // 2)
        # Preserve DC and use a linear frequency axis for this inset.
        count = max(2, min(10, (x1 - x0) // 86 + 1)) if b > a else 1
        while True:
            ticks = [(t, eng(t, "Hz", 4)) for t in np.linspace(a, b, count)]
            spacing = max(_tick_width(label) for _, label in ticks) + 8
            if count <= 2 or spacing * (count - 1) <= x1 - x0:
                break
            count -= 1

        def sx(t):
            return x0 + (x1 - x0) * ((t - a) / (b - a) if b > a else 0.5 + np.zeros_like(t))

        def sy(v):
            return y1 - (np.maximum(lo, v) - lo) / (hi - lo) * (y1 - y0)

        for t, label in ticks:
            x = sx(t)
            canvas.line(x, y0, x, y1)
            # On the narrowest plot let the first label use the left margin.
            if count == 2 and t == a:
                x = min(x, x1 - spacing)
            canvas.text(x, y1 + 23, label, MUTED, "middle", TICK_SIZE)
        for v, label in levels:
            canvas.line(x0, sy(v), x1, sy(v))
            canvas.text(x0 - 8, sy(v) + 4, label, MUTED, "end", TICK_SIZE)
        if lo < -10 < hi:
            canvas.line(x0, sy(-10), x1, sy(-10), STRONG, 1, True)
        for j, (key, mag) in enumerate(traces.items()):
            col = PALETTE[j]
            px, py = sx(hz), sy(mag)
            self.point_sets.append((px, py))
            idx = thin(hz, mag, w)
            canvas.trace(px[idx], py[idx], col)
            spacing = min(200, w / 2)
            canvas.line(16 + spacing * j, 19, 33 + spacing * j, 19, col, 2.4)
            canvas.text(39 + spacing * j, 23, key, INK)
        if w >= 530 and any(np.min(q) < lo for q in traces.values()):
            canvas.text(w - 13, 23, "图示下限 −120 dB", MUTED, "end")
        elif self.mode == "port" and w >= 530:
            canvas.text(w - 13, 23, self._port_note(), MUTED, "end")

    def _port_note(self):
        return "    ".join(k + " " + v for k, v in self.port_labels.items())

    def _polar(self, canvas, w, h):
        p = self.polar
        radius = max(31, min(w / 2 - 51, h / 2 - 29))
        self.cx = cx = w * 0.5
        self.cy = cy = h * 0.5
        peak = p["peak_dbi"]
        low = p["floor_db"]
        since = peak - low
        if since <= 0:
            low = peak - 40
            since = 40

        def polar(theta, r):
            angle = np.deg2rad(theta)
            return cx + np.sin(angle) * r, cy - np.cos(angle) * r

        for j in range(0, 360, 30):
            canvas.line(cx, cy, *polar(j, radius), STRONG if j % 90 == 0 else GRID)
            if j % 90 == 0 or radius > 90:
                x, y = polar(j, radius + 16)
                canvas.text(
                    x, y + 4, str(j) + "°" if j else "0°  " + p.get("zero", "+Z"), INK, "middle", 11
                )
        n = 4 if radius > 130 else 2
        for level in range(1, n + 1):
            r = radius * level / n
            canvas.circle(cx, cy, r, STRONG if level == n else GRID)
            if level < n and radius >= 80:
                canvas.text(cx + 4, cy - r - 3, f"{low + since * level / n:.2g}", MUTED, "start", 10)
        for j, k in enumerate(self.names):
            r = np.clip((self.c.values[k] - low) / since, 0.0, 1.0) * radius
            x, y = polar(self.axis, r)
            self.point_sets.append((x, y))
            color = PALETTE[j % len(PALETTE)]
            canvas.trace(x, y, color, 2.1)
            canvas.line(14, 19 + j * 24, 27, 19 + j * 24, color, 2.5)
            canvas.text(33, 23 + j * 24, k, color)
        if w > 460:
            canvas.text(w - 14, 22, p.get("metric", "") + "标尺上限  " + eng(peak, "dBi", 5), INK, "end")
            canvas.text(w - 14, 43, "中心  " + eng(low, "dBi", 4), MUTED, "end")

        if self.cut_peak and w >= 700 and h >= 210:
            canvas.text(14, h - 14, "切面采样峰值  " + self.cut_peak, INK)
            if self.target is not None:
                canvas.text(14, h - 34, "目标扫描角  " + eng(self.target, "°"), MUTED)

    def _smith(self, canvas, w, h):
        self.cx = cx = w * 0.5
        self.cy = cy = h * 0.5
        radius = max(24, min(w * 0.5 - 44, h * 0.5 - 24))
        scale = max(1.0, float(np.max(abs(self.gamma))))
        radius /= scale

        def coord(gamma):
            return cx + radius * gamma.real, cy - radius * gamma.imag

        canvas.line(cx - radius, cy, cx + radius, cy, STRONG, 1.2)
        for r in (0.2, 0.5, 1.0, 2.0, 5.0):
            canvas.circle(cx + radius * r / (1 + r), cy, radius / (1 + r), STRONG if r == 1 else GRID)
            if radius > 95:
                x, _ = coord((r - 1) / (r + 1))
                canvas.text(x + 3, cy - 5, f"{r:g}", MUTED, "start", 10)
        # Parametric reactance arcs only within |Gamma|<=1. This also works
        # in Qt's SVG subset without clip paths.
        rr = np.r_[0.0, np.logspace(-3, 4, 144)]
        for reactance in (0.2, 0.5, 1.0, 2.0, 5.0):
            for sign in (-1, 1):
                z = rr + 1j * sign * reactance
                gamma = (z - 1) / (z + 1)
                canvas.trace(*coord(gamma), color=STRONG if reactance == 1 else GRID, width=1)
                if radius > 70 and (reactance != 0.2 or radius > 135):
                    x, y = coord(gamma[0] * (1 + 14 / radius))
                    canvas.text(
                        x, y + 4, ("+" if sign > 0 else "−") + f"j{reactance:g}", MUTED, "middle", 10
                    )
        canvas.circle(cx, cy, radius, "#7997ac", 1.25)
        if radius > 80:
            canvas.text(cx - radius - 7, cy + 4, "0", INK, "end")
            canvas.text(cx + radius + 7, cy + 5, "∞", INK, "start", 15)
        canvas.text(13, 22, self.name, PALETTE[0])
        if w > 430:
            canvas.text(13, 44, "Z₀  " + eng(self.z0, "Ω"), MUTED)
            canvas.text(w - 13, 22, "归一化阻抗", MUTED, "end")
            if scale > 1 + 1e-6:
                canvas.text(w - 13, h - 15, "存在 |Γ| > 1", GOLD, "end")
        x, y = coord(self.gamma)
        self.point_sets.append((x, y))
        # Reduce the locus in its original frequency order, retaining loops.
        keep = np.r_[True, (np.diff(np.rint(x * 3)) != 0) | (np.diff(np.rint(y * 3)) != 0)]
        canvas.trace(x[keep], y[keep])
        canvas.circle(x[0], y[0], 3.1, PALETTE[2], 1.3, BG)
        canvas.circle(x[-1], y[-1], 3.1, PALETTE[1], 1.3, PALETTE[1])
        if self.mode == "impedance" and w >= 680:
            for j, (key, value) in enumerate(self.port_labels.items()):
                canvas.text(w - 13, 44 + 20 * j, key + "  " + value, MUTED, "end")
        if w > 530:
            canvas.text(13, h - 30, "起点  " + eng(self.axis[0], "Hz", 4), PALETTE[2])
            canvas.text(13, h - 11, "终点  " + eng(self.axis[-1], "Hz", 4), PALETTE[1])
