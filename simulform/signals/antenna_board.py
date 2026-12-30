"""Limit board extraction to geometries the single-feed patch model represents."""

from __future__ import annotations

from shapely import Point

from ..board import DesignError
from ..copper import physical_copper
from .schema import check_abort


def _rectangle(g, name):
    if g.is_empty or not g.is_valid or g.geom_type != "Polygon" or g.interiors:
        raise DesignError(name + "必须是没有缺口或孤岛的实心矩形")
    if g.symmetric_difference(g.envelope).area > 1e-6:
        raise DesignError(name + "需要与 X、Y 轴对齐的实心矩形，不能用外包框替代")
    x, y, r, t = g.bounds
    return (x + r) / 2, (y + t) / 2, r - x, t - y


def board_patch(v, project, notes, cancel):
    if project is None:
        raise DesignError("从 PCB 提取贴片需要先打开对应的板图工程")
    b = project.board
    if len(b.layers) != 2:
        raise DesignError("贴片提取需要双层板，顶层为贴片，底层为完整参考地")
    if b.vias or b.holes or any(p.drill for p in b.pads):
        raise DesignError("当前贴片模型不包含过孔、孔洞或穿板焊盘")
    errors = [issue for issue in b.issues if issue.blocking or "板框" in issue.message]
    if errors:
        raise DesignError("板框或铜层不完整，请检查导入记录。" + str(errors[0]))
    x, y, bx, by = _rectangle(b.outline, "基板")
    if v["pad"]:
        feed = b.pad(v["pad"])
    else:
        options = [p for p in b.pads if p.layers == (0,) and p.net and p.net != v["reference"]]
        if len(options) != 1:
            raise DesignError("未找到唯一的贴片馈点，请填写顶层焊盘编号")
        feed = options[0]
    if feed.layers != (0,) or not feed.net or not v["reference"] or feed.net == v["reference"]:
        raise DesignError("馈点需为顶层贴片焊盘，且与底层参考地分属不同网络")
    check_abort(cancel)
    planes = physical_copper(b)
    check_abort(cancel)
    if set(planes) != {(feed.net, 0), (v["reference"], 1)}:
        raise DesignError("只支持顶层贴片和底层参考地两片铜，请核对地网络、馈点和其他铜面")
    patch = planes[feed.net, 0]
    gx, gy, gw, gh = _rectangle(planes[v["reference"], 1], "底层地平面")
    if max(abs(gx - x), abs(gy - y), abs(gw - bx), abs(gh - by)) > 1e-5:
        raise DesignError("底层地平面必须覆盖整个矩形板框")
    cx, cy, length, width = _rectangle(patch, "顶层贴片")
    if max(abs(x - cx), abs(y - cy)) > 1e-5:
        raise DesignError("贴片中心需与基板中心重合")
    if not patch.contains(Point(feed.pos)) or abs(feed.pos[1] - cy) > 1e-5:
        raise DesignError("馈点应落在贴片内部、Y 坐标等于贴片中心的线上")
    v.update(board_x=bx, board_y=by, length=length, width=width, feed=feed.pos[0] - cx)
    if v["geometry"] == "board":
        gaps = project.case.settings.gaps_mm
        override = gaps and gaps[0] is not None
        gap = gaps[0] if override else b.layers[0].dielectric_mm
        er = b.layers[0].er
        if not gap or not er:
            raise DesignError("PCB 缺少介质厚度或介电常数，请选 PCB 铜面＋手填介质，并核对层叠")
        v.update(height=gap, er=er)
        source = "工况介质厚度和板图介电常数" if override else "板图层叠"
    else:
        source = "手动填写"
    notes.append(
        f"贴片、地、外形和馈点取自 {b.title}，覆盖相应手填尺寸。介质厚度和介电常数来源为{source}。"
        "损耗正切和参考频率按实验输入。端口从底层地垂直连到顶层焊盘中心，焊盘以外的器件本体未建模。"
    )
    return dict(
        board=b.title,
        condition=project.case.name,
        format=b.source_format,
        board_key=b.key,
        fingerprint=b.fingerprint,
        pad=feed.name,
        reference=v["reference"],
        material_source=source,
        feed_xy_mm=list(feed.pos),
        center_mm=[cx, cy],
        mapping={
            "馈点": dict(net=feed.net, pads=[feed.name]),
            "地": dict(net=v["reference"], pads=["底面投影"]),
        },
    )
