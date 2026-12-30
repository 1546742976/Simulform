"""Original distributable examples with known electrical boundary conditions."""

from shapely import Point, box

from .board import Board, Component, Layer, Pad, Region, Trace, Via
from .scenario import Heat, Load, Scenario, Settings, Source


def reference_board():
    # Each 1 mm wide strip is exactly 10 mΩ at 20°C. The terminal faces
    # stop at x=x0 and x=x1, so no contact or fixture resistance is counted.
    length = 0.01 * 0.035 / (1.724e-8 * 1000)
    x0 = 4.0
    x1 = x0 + length
    b = Board(
        "双线压降基准板",
        "Simulform",
        [Layer("Top", 35.0), Layer("Bottom", 35.0)],
        box(1, 1, x1 + 3, 11).buffer(1),
        key="reference",
        fingerprint="simulform:reference:1",
    )
    for ref, x in [("J1", x0 - 1), ("J2", x1 + 1)]:
        b.components.append(
            Component(ref, (x, 6), 0, footprint="2P", value="5V" if ref == "J1" else "Load")
        )
        for i, (net, y) in enumerate([("+5V", 8.0), ("GND", 4.0)], 1):
            b.pads.append(Pad(f"{ref}.{i}", ref, str(i), net, (x, y), (0,), 2.0, 2.0))
    for net, y in [("+5V", 8.0), ("GND", 4.0)]:
        b.regions.append(Region(net, net, 0, box(x0 - 0.1, y - 0.5, x1 + 0.1, y + 0.5)))
    return b.finish()


def reference_case(amps=2.0, mesh=0.4):
    return Scenario(
        "双线基准 " + f"{amps:g} A",
        Source(("J1.1",), ("J1.2",), 5.0),
        [Load("J2", ("J2.1",), ("J2.2",), amps)],
        settings=Settings(precise=True, rho20=1.724e-8, tcr=0.00393, mesh_mm=mesh, board_mm=1.6),
    )


def demo_board():
    """A two-branch 5 V distributor and signal header with a ground return plane."""
    b = Board(
        "SF-01 · 双路供电板",
        "Simulform",
        [
            Layer("顶层", 35.0, 0.18, 4.2),
            Layer("地平面", 18.0, 1.134, 4.3),
            Layer("内层供电", 18.0, 0.18, 4.2),
            Layer("底层", 35.0),
        ],
        box(3, 3, 65, 41).buffer(3, quad_segs=20),
        key="demo",
        fingerprint="simulform:demo:1",
    )

    def component(ref, pos, value, footprint="0603"):
        b.components.append(Component(ref, pos, 0, 0, footprint, value))

    def pad(ref, n, net, x, y, w=1.65, h=1.2, kind="rect"):
        b.pads.append(Pad(f"{ref}.{n}", ref, str(n), net, (x, y), (0,), w, h, kind=kind, rounding=0.18))

    def trace(net, width, *points, k=0):
        b.traces.append(Trace(f"T{len(b.traces) + 1}", net, k, points, width))

    def via(name, net, x, y, end=3):
        b.vias.append(Via(name, net, (x, y), 0.85, 0.4, 0, end))

    def silk(x, y, w, h):
        points = (
            (x - w / 2, y - h / 2),
            (x + w / 2, y - h / 2),
            (x + w / 2, y + h / 2),
            (x - w / 2, y + h / 2),
            (x - w / 2, y - h / 2),
        )
        b.silk.append(Trace("s", "", 0, points, 0.14))

    for x in (4, 64):
        for y in (4, 40):
            b.holes.append(Point(x, y).buffer(1.6, quad_segs=20))
            b.silk.append(Trace("s", "", 0, tuple(Point(x, y).buffer(2.4).exterior.coords), 0.16))
    clear = []
    for ref, x, y in [("J1", 6.0, 24.0), ("J2", 62.0, 32.0), ("J3", 62.0, 14.0)]:
        component(ref, (x, y - 2.5), "5V IN" if ref == "J1" else "OUT " + str(int(ref[1]) - 1), "2P 5.0")
        pad(ref, 1, "+5V", x, y, 4.0, 3.2)
        pad(ref, 2, "GND", x, y - 5, 4.0, 3.2)
        silk(x, y - 2.5, 6.0, 10.0)
        sign = 1 if x < 20 else -1
        for i in (-1, 0, 1):
            via(f"{ref}G{i + 2}", "GND", x + 3.8 * sign, y - 5 + i)
        trace("GND", 2.9, (x, y - 5), (x + 3.8 * sign, y - 5))
    trace("+5V", 1.6, (6, 24), (14, 24), (22, 32), (42, 32))
    trace("+5V", 0.9, (42, 32), (62, 32))
    for n, x, y in [(1, 42, 32), (2, 55, 14)]:
        for i in (-1, 1):
            via(f"V{2 * n + (i - 1) // 2}", "+5V", x + i * 0.68, y)
            clear.append(Point(x + i * 0.68, y).buffer(0.8))
    trace("+5V", 1.2, (40.7, 32), (43.2, 32), k=2)
    trace("+5V", 1.2, (42, 32), (48, 26), (48, 21), (55, 14), k=2)
    trace("+5V", 1.2, (53.8, 14), (56.3, 14), k=2)
    trace("+5V", 0.58, (54, 14), (62, 14))
    for ref, x, y in [("C1", 12.0, 24.0), ("C2", 54.0, 32.0), ("C3", 57.0, 14.0)]:
        component(ref, (x, y - 1.5), "10 µF", "1206")
        for i, net in enumerate(["+5V", "GND"]):
            pad(ref, i + 1, net, x, y - i * 3.0, 1.8, 1.55)
        via(ref + "G", "GND", x + 1.6, y - 3.0)
        trace("GND", 0.6, (x, y - 3.0), (x + 1.6, y - 3.0))
        silk(x, y - 1.5, 2.6, 5.3)
    component("U1", (30.0, 21.0), "SF-CTRL", "QFN-16")
    silk(30.0, 21.0, 8.6, 8.6)
    pins = [
        (26.0, 23.25),
        (26.0, 21.75),
        (26.0, 20.25),
        (26.0, 18.75),
        (27.75, 17.0),
        (29.25, 17.0),
        (30.75, 17.0),
        (32.25, 17.0),
        (34.0, 18.75),
        (34.0, 20.25),
        (34.0, 21.75),
        (34.0, 23.25),
        (32.25, 25.0),
        (30.75, 25.0),
        (29.25, 25.0),
        (27.75, 25.0),
    ]
    signals = [
        "ADC",
        "SENSE",
        "LED",
        "GND",
        "UART_TX",
        "UART_RX",
        "SCL",
        "SDA",
        "PWM_A",
        "PWM_B",
        "PWM_C",
        "EN",
        "GND",
        "SWCLK",
        "SWDIO",
        "+5V",
    ]
    for i, ((x, y), net) in enumerate(zip(pins, signals), 1):
        w, h = (1.6, 0.75) if x in (26.0, 34.0) else (0.75, 1.6)
        pad("U1", i, net, x, y, w, h)
    pad("U1", 17, "GND", 30, 21, 4.0, 4.0)
    for j, (x, y) in enumerate([(29, 20), (29, 22), (31, 20), (31, 22), (24.25, 18.75), (32.25, 26.75)]):
        via(f"U1G{j + 1}", "GND", x, y)
    trace("GND", 0.52, (26, 18.75), (24.25, 18.75))
    trace("GND", 0.52, (32.25, 25), (32.25, 26.75))
    trace("+5V", 0.42, (27.75, 25), (27.75, 32))
    component("J4", (30.0, 5.5), "SERIAL", "4P 2.54")
    silk(30.0, 5.5, 11, 4.2)
    for i, name in enumerate(signals[4:8]):
        x = 30 + (i - 1.5) * 2.54
        u = pins[i + 4][0]
        pad("J4", i + 1, name, x, 5.5, 1.7, 2.6)
        trace(name, 0.23, (u, 17.0), (u, 12.5), (x, 12.5 - abs(x - u)), (x, 5.5))
    component("J5", (46.0, 20.5), "PWM", "4P 2.54")
    silk(46.0, 20.5, 4.0, 11.0)
    for i, name in enumerate(signals[8:12]):
        y = 20.5 + (i - 1.5) * 2.54
        u = pins[i + 8][1]
        pad("J5", i + 1, name, 46.0, y, 2.5, 1.7)
        trace(name, 0.25, (34.0, u), (39.0, u), (39.0 + abs(y - u), y), (46.0, y))
    for n, net in enumerate(("ADC", "SENSE", "LED")):
        x = 18.0 + 2 * n
        y = 23.25 - 1.5 * n
        component(f"R{n + 1}", (x, 13.0), "1 kΩ")
        pad(f"R{n + 1}", 1, net, x, 14.0, 1.0, 1.0)
        pad(f"R{n + 1}", 2, "GND", x, 12.0, 1.0, 1.0)
        trace(net, 0.22, (26.0, y), (x + 2, y), (x, y - 2), (x, 14))
        via(f"R{n + 1}G", "GND", x, 10.8)
        trace("GND", 0.35, (x, 12), (x, 10.8))
        silk(x, 13, 1.6, 3.4)
    plane = b.outline.buffer(-0.6)
    for shape in b.holes:
        plane = plane.difference(shape.buffer(0.6))
    for shape in clear:
        plane = plane.difference(shape)
    b.regions.append(Region("PLANE", "GND", 1, plane))
    return b.finish()


def demo_cases():
    return [
        Scenario(
            name,
            Source(("J1.1",), ("J1.2",), 5.0),
            [
                Load("J2 · 主路", ("J2.1",), ("J2.2",), 0.6 * amps),
                Load("J3 · 支路", ("J3.1",), ("J3.2",), 0.4 * amps),
            ],
            settings=Settings(
                mesh_mm=0.55,
                plating_um=20.0,
                rho20=1.724e-8,
                tcr=0.00393,
                thermal=True,
                h_top=12.0,
                h_bottom=8.0,
                k_board=0.3,
                k_copper=390.0,
            ),
            heat=[Heat("U1", 0.15 * amps)],
            probes=["J2.1", "J3.1", "J3.2"],
        )
        for name, amps in [("空载", 0.0), ("额定", 1.0), ("满载", 2.0)]
    ]
