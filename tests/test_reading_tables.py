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
