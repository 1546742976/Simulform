import numpy as np
import pytest
from shapely import box

from simulform.board import Board, DesignError, Layer
from simulform.dc import simulate
from simulform.demo import reference_board, reference_case
from simulform.scenario import Heat, Settings, resolve
from simulform.thermal import Sheet


def test_uniform_heat_balance():
    b = Board("coupon", "demo", [Layer("top", 35)], box(0, 0, 10, 20))
    c = Settings(thermal=True, h_top=17.6, h_bottom=17.6, thermal_mm=0.5)
    m = resolve(b, c, [])
    sheet = Sheet(b, c, m, {})
    result = sheet.temperature(np.full(sheet.count, 100 * sheet.cell_area))
    assert result.peak[2] - 20 == pytest.approx(100 / 35.2)
    assert result.temp_c.min() == pytest.approx(result.temp_c.max())
    assert result.balance_w < 1e-11
    assert result.power_w == pytest.approx(0.02)
    assert np.isnan(result.at(-1, 0))


def thermal_case():
    c = reference_case()
    c.settings.thermal = True
    c.settings.h_top = c.settings.h_bottom = 17.6
    c.settings.k_board = 0.3
    c.settings.k_copper = 390
    c.heat.append(Heat("J2", 0.05))
    return c


def test_coupled_resistance_and_hotspot():
    b = reference_board()
    c = thermal_case()
    r = simulate(b, c)
    assert r.iterations > 1 and r.heat.residual_c <= c.settings.tolerance_c
    assert r.copper_w > 0.08
    assert r.heat.power_w == pytest.approx(r.copper_w + 0.05)
    assert r.heat.peak[0] > b.size[0] / 2
    assert r.heat.at(4, 5) < r.heat.at(24, 5)
    assert r.heat.balance_w < 1e-9
    c.settings.h_top = 80
    cool = simulate(b, c)
    assert cool.heat.peak[2] < r.heat.peak[2]
    assert cool.loads[0].voltage_v > r.loads[0].voltage_v


def test_invalid_thermal_settings():
    c = thermal_case()
    c.settings.max_iterations = 1
    with pytest.raises(DesignError, match="未收敛"):
        simulate(reference_board(), c)
    c.settings.h_top = 0
    c.settings.h_bottom = 0
    with pytest.raises(DesignError, match="散热"):
        simulate(reference_board(), c)
