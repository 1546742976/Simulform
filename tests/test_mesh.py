"""Resolution and topology of copper sheets with sub-grid features."""

from math import sqrt

import numpy as np
import pytest
import shapely as sh
from shapely.affinity import translate

from simulform import mesh
from simulform.board import DesignError


def _check(sheet, result, step):
    xy = result.xy
    areas, grad = mesh.gradients(xy)
    assert np.isfinite(grad).all()
    assert len(np.unique(result.triangles)) == len(result.points)
    assert np.max(np.linalg.norm(xy - np.roll(xy, 1, axis=1), axis=2)) <= 1.5 * step
    merged = sh.union_all(sh.polygons(xy))
    assert merged.symmetric_difference(sheet).area < 1e-8
    assert areas.sum() == pytest.approx(merged.area, abs=1e-9)
    # Coincident but disconnected edges or hanging nodes would count twice.
    edges = np.sort(result.triangles[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
    pairs, counts = np.unique(edges, axis=0, return_counts=True)
    assert counts.max() == 2
    v, w = result.points[pairs[counts == 1]].transpose(1, 0, 2)
    assert np.linalg.norm(v - w, axis=1).sum() == pytest.approx(sheet.length, abs=1e-8)


def _slit():
    # Misaligned vertices along the 2 nm wide cut prevent simple bisection.
    return sh.Polygon(
        sh.box(0, 0, 1, 1).exterior,
        holes=[[(0.35, 0.2), (0.350002, 0.2), (0.350002, 0.68), (0.350002, 0.8), (0.35, 0.8)]],
    )


@pytest.mark.parametrize("offset", [(0, 0), (113.5, -72.25), (-505.125, 900)])
def test_narrow_slot_preserves_the_interior_lattice(offset):
    sheet = translate(_slit(), *offset)
    result = mesh.triangulate(sheet, 0.1)
    _check(sheet, result, 0.1)


def test_repair_retains_an_island_enclosed_by_a_ring_of_crossed_faces():
    # Both sides of a thin U-shaped cut share vertices with intact faces.
    cut = sh.LineString([(0.31, 0.33), (1.73, 0.33), (1.73, 1.36), (0.31, 1.36), (0.31, 0.57)])
    sheet = sh.box(0, 0, 2, 1.7).difference(cut.buffer(0.000037, cap_style="flat", join_style="mitre"))
    pts, edges = mesh._points(sheet, 0.15)
    before = mesh.Delaunay(pts).simplices
    existing = mesh._edge_id(mesh._sides(before), len(pts))
    missing = edges[~np.isin(mesh._edge_id(edges, len(pts)), existing)]
    assert len(missing) > 0
    repaired = mesh._restore_edges(pts, before, missing)
    assert repaired is not None
    _check(sheet, mesh._interior(sheet, pts, repaired), 0.15)


@pytest.mark.parametrize(
    "sheet",
    [
        _slit(),
        sh.box(0, 0, 1, 1).difference(sh.box(0.35, 0.21, 0.65, 0.74)),
        sh.box(0, 0, 2.1, 1.6).difference(
            sh.Point(0.75, 0.75).buffer(0.25).union(sh.Point(1.25, 0.75).buffer(0.25))
        ),
        sh.box(0, 0, 5, 4).difference(sh.box(2, 1.5, 2.001, 4.1)),
    ],
)
def test_fallback_keeps_holes_and_resolves_the_requested_step(monkeypatch, sheet):
    def unavailable(*args):
        raise mesh.QhullError("use alternate triangulation")

    monkeypatch.setattr(mesh, "Delaunay", unavailable)
    _check(sheet, mesh.triangulate(sheet, 0.1), 0.1)


def test_equal_area_alone_does_not_pass_resolution_check(monkeypatch):
    sheet = sh.box(0, 0, 2, 2)
    coarse = mesh.Triangles(sh.get_coordinates(sheet)[:-1], np.array([[0, 1, 2], [2, 3, 0]]))
    assert coarse.area.sum() == sheet.area
    assert mesh._resolved(coarse, sheet, 2)
    assert not mesh._resolved(coarse, sheet, 0.1)
    monkeypatch.setattr(mesh, "_delaunay", lambda *_: coarse)
    monkeypatch.setattr(mesh, "_band_mesh", lambda *_: coarse)
    with pytest.raises(DesignError, match="给定步长"):
        mesh.triangulate(sheet, 0.1)


def test_second_cut_direction_is_checked(monkeypatch):
    sheet = sh.box(0, 0, 4, 1)
    real = mesh._band_mesh
    axes = []

    def attempt(poly, h, axis):
        axes.append(axis)
        if axis == 0:
            return None
        return real(poly, h, axis)

    monkeypatch.setattr(mesh, "_band_mesh", attempt)
    out = mesh._cdt_fallback(sheet, 0.125)
    assert axes == [0, 1]
    _check(sheet, out, 0.125)
    assert np.max(np.linalg.norm(out.xy - np.roll(out.xy, 1, axis=1), axis=2)) <= sqrt(2) * 0.125 + 1e-10


@pytest.mark.parametrize("h", [0.0, -1.0, float("inf"), float("nan")])
def test_invalid_grid_steps_fail_before_densifying(h):
    with pytest.raises(DesignError, match="步长"):
        mesh.triangulate(sh.box(0, 0, 1, 1), h)


def test_large_perimeter_rejected_before_allocating_boundary(monkeypatch):
    monkeypatch.setattr(mesh.sh, "segmentize", lambda *_: pytest.fail("unbounded allocation"))
    with pytest.raises(DesignError, match="边界节点"):
        mesh.triangulate(sh.box(0, 0, 1e5, 1e-3), 0.01)
