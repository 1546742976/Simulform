"""Keep board controls usable when a side panel takes most of the width."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMenu, QToolButton

from simulform.project import Project
from simulform.ui.panels import Navigator, ResultsPane
from simulform.ui.style import btn


def test_result_tabs_and_export_fit_without_scrolling(app):
    pane = ResultsPane()
    export = btn("导出", "export", style="flat")
    export.setMenu(QMenu(export))
    pane.set_export_button(export)
    pane.show()
    for width in (332, 432, 818, 332):
        pane.resize(width, 139)
        pane.recolor()
        app.processEvents()
        bar = pane.tabs.tabBar()
        assert not any(x.isVisible() for x in bar.findChildren(QToolButton))
        assert all(bar.rect().contains(bar.tabRect(i)) for i in range(6))
        if export.isVisible():
            assert not bar.geometry().intersects(export.geometry())
            assert pane.tabs.rect().contains(export.geometry())
        if width == 818:
            assert export.isVisible() and not bar.tabIcon(0).isNull()
        if width == 332:
            assert export.isHidden()
    pane.close()


def test_reading_units_alignment_and_empty_network_list(app):
    project = Project.create()
    project.case.loads[0].amps = 0.12345678912345
    pane = ResultsPane()
    pane.refresh(project, {}, {})
    current = pane.compare.item(project.index, 1)
    total = sum(load.amps for load in project.case.loads)
    assert current.text() == f"{total:.4g}"
    assert current.toolTip() == f"{total} A"
    assert current.textAlignment() & Qt.AlignRight
    assert pane.compare.item(0, 0).textAlignment() & Qt.AlignLeft
    nav = Navigator()
    nav.set_board(project.board)
    nav.resize(200, 315)
    nav.show()
    app.processEvents()
    assert nav.nets.viewport().height() >= nav.nets.sizeHintForRow(0)
    nav.search.setText("nothing-matches-this")
    assert nav.nets.count() == 0 and nav.empty.isVisible()
    nav.search.setText("U1.17")
    assert nav.nets.count() == 1 and nav.empty.isHidden()
    nav.close()
    pane.close()
