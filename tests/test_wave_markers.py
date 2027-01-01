"""Exact PCB waveform picks and multi-probe marker placement."""

from itertools import combinations

import pytest
import shapely as sh
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QTransform
from PySide6.QtTest import QTest

from simulform.board import Board, Layer, Pad, Region, Trace, Via
from simulform.project import Project
from simulform.ui.canvas import Canvas
from simulform.ui.wave_markers import layout_markers


@pytest.fixture
def canvas(app):
    view = Canvas()
    view.resize(790, 386)
    view.set_board(Project.create().board)
    view.show()
    app.processEvents()
    yield view
    view.close()


def click(canvas, x, y):
    pt = canvas.transform().map(QPointF(x, y)).toPoint()
    QTest.mouseClick(canvas, Qt.LeftButton, pos=pt)
    canvas.grab()
    return pt


def capture(canvas):
    hits = []
    canvas.wavePicked.connect(lambda obj, layer, xy: hits.append((obj, layer, xy)))
    return hits


def test_wave_pick_auto_opens_after_normal_selection(canvas):
    hits = capture(canvas)
    selected = []
    canvas.picked.connect(selected.append)
    pt = click(canvas, 62, 32)
    pad = canvas.board.pad("J2.1")
    assert selected == [pad] and hits == [(pad, 0, canvas.xy(QPointF(pt)).toTuple())]
    assert canvas.probe_visible
    canvas.set_wave_mode(True)
    assert not canvas.probe_visible
    click(canvas, 30, 32)
    assert isinstance(hits[-1][0], Trace) and not canvas.probe_visible
    click(canvas, 41.32, 32)
    assert isinstance(hits[-1][0], Via) and not canvas.probe_visible
    click(canvas, 32.5, 21)
    assert len(hits) == 3 and canvas.probe_visible and "元件" in canvas.probe.title
    canvas.set_layer(1)
    click(canvas, 14, 36)
    assert isinstance(hits[-1][0], Region) and hits[-1][1] == 1
    assert not canvas.probe_visible and canvas.reopen_probe()
    canvas.set_wave_mode(False)
    click(canvas, 41.32, 32)
    assert isinstance(hits[-1][0], Via) and hits[-1][1] == 1 and canvas.probe_visible


def test_pick_mode_pan_zoom_blank_and_near_miss_do_not_emit(canvas):
    canvas.set_wave_mode(True)
    hits = capture(canvas)
    canvas.probe_enabled = False
    selected = []

    def finish_pick(obj):
        selected.append(obj)
        canvas.probe_enabled = True

    canvas.picked.connect(finish_pick)
    pt = click(canvas, 62, 32)
    assert selected == [canvas.board.pad("J2.1")]
    click(canvas, 30, 33)
    assert isinstance(selected[-1], Trace)  # Just inside the selection tolerance.
    click(canvas, 20, 36)
    click(canvas, 4, 4)
    QTest.mousePress(canvas, Qt.LeftButton, pos=pt)
    QTest.mouseMove(canvas, pt + QPoint(19, 0))
    QTest.mouseRelease(canvas, Qt.LeftButton, pos=pt + QPoint(19, 0))
    canvas.fit()
    QTest.mousePress(canvas, Qt.LeftButton, pos=pt)
    canvas.zoom(1.2, QPointF(pt))
    QTest.mouseRelease(canvas, Qt.LeftButton, pos=pt)
    assert not hits


def test_short_blank_net_and_unplated_bore_do_not_choose_a_wave(canvas):
    board = Board("crossing", "test", [Layer("Top"), Layer("Bottom")], sh.box(0, 0, 20, 20))
    top = Trace("A", "A", 0, ((2, 10), (18, 10)), 1)
    bottom = Trace("B", "B", 1, ((10, 3), (10, 16)), 1)
    board.traces = [top, bottom, Trace("C", "C", 0, ((5, 3), (5, 16)), 1)]
    board.pads = [
        Pad("H1", "", "", "A", (4, 4), (0,), 3, 3, drill=1, plated=False),
        Pad("NC", "", "", "", (15, 4), (0,), 3, 3),
    ]
    board.holes.append(sh.Point(15, 10).buffer(0.6))
    canvas.set_board(board)
    canvas.set_wave_mode(True)
    hits = capture(canvas)
    for xy in ((5, 10), (4, 4), (15, 4), (15, 10)):
        click(canvas, *xy)
    assert not hits
    canvas.set_layer(1, False)
    click(canvas, 10, 10)
    assert hits[-1][:2] == (bottom, 1)
    click(canvas, 8, 10)
    assert hits[-1][:2] == (top, 0)
    canvas.set_layer(0, False)
    click(canvas, 10, 10)
    assert hits[-1][:2] == (top, 0)


@pytest.mark.parametrize("xy", [(160, 56), (1, 1), (319, 119)])
def test_dense_labels_clear_each_other_and_screen_edges(xy):
    bounds = QRectF(0, 0, 320, 120)
    caption = QRectF(8, 4, 152, 26)
    markers = [(n, xy, 0, "#6ab8ff", n == 3) for n in range(1, 9)]
    labels = layout_markers(bounds, QTransform(), {0}, markers, caption)
    assert len(labels) == len(markers)
    for mark in labels:
        assert bounds.contains(mark.badge) and not mark.badge.intersects(caption)
        assert not mark.badge.contains(mark.anchor)
        assert mark.badge.bottom() <= bounds.bottom() - 35
    assert all(not a.badge.intersects(b.badge) for a, b in combinations(labels, 2))


def test_markers_follow_zoom_flip_visibility_and_reset(canvas):
    canvas.set_wave_mode(True)
    markers = [(1, (25, 24), 0, "#60dbc4", True), (2, (25, 24), 3, "#ffb454", False)]
    canvas.set_wave_markers(markers)
    markers.clear()

    def visible_mark():
        canvas.grab()
        labels = layout_markers(
            canvas.rect(), canvas.transform(), canvas.visible, canvas.wave_markers, QRectF()
        )
        assert len(labels) == 1
        return labels[0]

    first = visible_mark()
    assert first.number == 1 and first.active and first.color.name() == "#60dbc4"
    canvas.zoom(1.25)
    second = visible_mark()
    assert first.anchor != second.anchor
    assert second.anchor == canvas.transform().map(QPointF(25, 24))
    canvas.flip()
    third = visible_mark()
    assert third.number == 2 and not third.active
    assert third.anchor.x() + second.anchor.x() == pytest.approx(canvas.width())
    canvas.set_wave_mode(False)
    assert not canvas.wave_markers
    canvas.set_wave_markers([(1, (25, 24), 0, "#60dbc4", True)])
    canvas.set_board(Project.create().board)
    assert not canvas.wave_markers
