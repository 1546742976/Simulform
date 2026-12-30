"""Small desktops must keep the signs, exponents and units of table readings visible."""

from types import SimpleNamespace

from simulform.ui.measure import Measurements
from simulform.ui.style import fill_table, table


def assert_readable(t):
    for j in range(t.columnCount()):
        assert t.columnWidth(j) >= t.sizeHintForColumn(j), t.horizontalHeaderItem(j).text()


def test_measurement_tables_preserve_exponents_on_both_tabs(app, tmp_path):
    run = SimpleNamespace(
        meta=dict(condition="额定", source_a=0.9, copper_w=0, heat=None, loads=[], probes=[])
    )
    source = tmp_path / "small.csv"
    source.write_text(
        "case,metric,point,value,unit,split\n额定,current,source,0.9000000000146,A,test\n", "utf-8"
    )
    dialog = Measurements(None, [run])
    dialog.resize(628, 425)
    dialog.show_file(source)
    dialog.show()
    try:
        for grid in (dialog.raw, dialog.score):
            dialog.tabs.setCurrentWidget(grid)
            app.processEvents()
            assert any("e-" in grid.item(0, j).text() for j in range(grid.columnCount()))
            assert_readable(grid)
            grid.scrollToItem(grid.item(0, grid.columnCount() - 1))
            app.processEvents()
            assert (
                grid.visualItemRect(grid.item(0, grid.columnCount() - 1)).right() < grid.viewport().width()
            )
    finally:
        dialog.close()


def test_result_grid_fits_late_rows_and_gives_space_back_after_reload(app):
    grid = table(["电源", "压降 mV", "电流 mA", "损耗 mW"])
    grid.resize(296, 210)
    grid.show()
    try:
        rows = [["J1", "32.6", "11", "0.7"]] * 1010 + [
            ["J2", "-1.09999e-123", "-2.31956e-111", "1.678965e+101"]
        ]
        fill_table(grid, rows)
        app.processEvents()
        assert grid.horizontalScrollBar().maximum() > 0
        for j in (1, 2, 3):
            assert grid.columnWidth(j) >= grid.fontMetrics().horizontalAdvance(rows[-1][j]) + 12
        grid.resize(1040, 240)
        app.processEvents()
        assert grid.horizontalScrollBar().maximum() == 0
        assert sum(grid.columnWidth(j) for j in range(grid.columnCount())) == grid.viewport().width()
        grid.resize(370, 215)
        fill_table(grid, rows[:1])
        app.processEvents()
        assert grid.horizontalScrollBar().maximum() == 0
        assert_readable(grid)
    finally:
        grid.close()


def test_sweep_wraps_limits_when_window_is_resized(app):
    from PySide6.QtWidgets import QTabWidget

    from simulform.signals.lab import recipe, run_lab
    from simulform.ui.sweep import SweepDialog

    data = recipe("tdr")
    dialog = SweepDialog(None, data)
    dialog.resize(1190, 560)
    dialog.show()
    try:
        app.processEvents()
        dialog.cases = dialog.variable.vary(data, "50, 100, 150")
        capture = run_lab(data, None)
        pair = "20.93 mV / 697.67 µA    通过"
        capture.info["readings"] = {
            "检查": "未通过    SCL 高 537.89 ns（下限 600 ns）",
            "低电平": pair,
        }
        for case in dialog.cases:
            case.capture = capture
        dialog.display()
        if isinstance(dialog.split, QTabWidget):
            dialog.split.setCurrentIndex(1)
        grid = dialog.results
        row = next(i for i in range(grid.rowCount()) if grid.item(i, 0).text() == "检查")
        low = next(i for i in range(grid.rowCount()) if grid.item(i, 0).text() == "低电平")
        assert grid.item(low, 1).text().splitlines()[-1] == "通过"
        assert grid.item(low, 1).toolTip() == pair
        assert capture.info["readings"]["低电平"] == pair
        heights = []
        for width in (1190, 730, 1190):
            dialog.resize(width, 560)
            for _ in range(4):
                app.processEvents()
            heights.append(grid.rowHeight(row))
            assert grid.rowHeight(row) >= min(96, grid.sizeHintForRow(row))
        assert heights[0] == heights[2] < heights[1]
    finally:
        dialog.close()
