"""Decode Pro v1 array records and v2 document streams to a common record set."""

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from ..board import DesignError


@dataclass
class Document:
    kind: str
    uid: str
    title: str = ""
    rows: dict = field(default_factory=lambda: defaultdict(list))
    deleted: bool = False
    attributes: dict = field(default_factory=dict)

    def add(self, tag, key, body):
        if tag == "META":
            self.title = body.get("title") or self.title
            self.attributes.update(body.get("attributes") or {})
        elif tag == "DELETE_DOC":
            self.deleted = bool(body.get("isDelete"))
        elif tag in {
            "CANVAS",
            "NET",
            "LAYER",
            "LAYER_PHYS",
            "PAD_NET",
            "POURED",
            "RULE",
            "VIA",
            "POUR",
            "POLY",
            "LINE",
            "PAD",
            "COMPONENT",
            "ATTR",
            "FILL",
            "ARC",
            "TEARDROP",
            "REGION",
            "SOLIDREGION",
            "HOLE",
            "BLIND_VIA",
        }:
            self.rows[tag].append((key, body))


def read_stream(name, data):
    """A single file can contain multiple complete boards, pages and local libraries."""
    doc = None
    for no, line in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            h, b = line.strip().split("||", 1)
            b = b.removesuffix("|")
            header = json.loads(h)
            tag = header["type"]
            if tag == "DOCHEAD":
                body = json.loads(b)
                key = body.get("uuid") or f"{name}:{no}"
                if doc is not None and doc.uid == key and not doc.rows:
                    doc.kind = body.get("docType") or doc.kind
                    continue
                if doc is not None:
                    yield doc
                doc = Document(body.get("docType", ""), key)
                continue
            if doc is None:
                doc = Document("PCB" if name.lower().endswith(".epcb2") else "", PurePosixPath(name).stem)
            if doc.kind not in ("PCB", "FOOTPRINT", "DEVICE"):
                continue
            if not b:
                continue
            body = json.loads(b)
            key = header.get("id", f"row{no}")
            if isinstance(key, str) and key.startswith("["):
                key = json.loads(key)
            if isinstance(key, list):
                key = tuple(key[1:]) if tag == "PAD_NET" else key[1] if len(key) > 1 else tag
            if body is not None:
                doc.add(tag, key, body)
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise DesignError(f"{name} 第 {no} 行数据损坏 ({e})") from e
    if doc:
        yield doc


def old_record(r):
    t, k = r[:2]
    if t == "CANVAS":
        return "canvas", dict(originX=k, originY=r[2])
    if t == "ATTR":
        return k, dict(parentId=r[3], layerId=r[4], key=r[7], value=r[8])
    if t == "COMPONENT":
        return k, dict(layerId=r[3], x=r[4], y=r[5], angle=r[6], attrs=r[7])
    if t == "LAYER":
        return k, dict(layerType=r[2], layerName=r[3], use=bool(r[4]))
    if t == "LAYER_PHYS":
        return k, dict(thickness=r[3], permittivity=r[4])
    if t == "PAD_NET":
        return (k, str(r[2]), r[4] if len(r) > 4 else ""), dict(padNet=r[3])
    if t == "NET":
        return k, {}
    if t == "VIA":
        return k, dict(
            netName=r[3],
            ruleName=r[4],
            centerX=r[5],
            centerY=r[6],
            holeDiameter=r[7],
            viaDiameter=r[8],
            viaType="BLIND" if r[9] else "NORMAL",
            unusedInnerLayers=r[13] if len(r) > 13 else [],
        )
    if t == "PAD":
        p, h = r[10], r[9]
        shape = (
            dict(padType=p[0], path=p[1])
            if p[0] == "POLY"
            else dict(padType=p[0], width=p[1], height=p[2], radius=p[3] if len(p) > 3 else 0)
        )
        hole = dict(holeType=h[0], width=h[1], height=h[2]) if h else {}
        return k, dict(
            netName=r[3],
            layerId=r[4],
            num=str(r[5]),
            centerX=r[6],
            centerY=r[7],
            padAngle=r[8],
            hole=hole,
            defaultPad=shape,
            specialPad=r[11],
            padOffsetX=r[12],
            padOffsetY=r[13],
            relativeAngle=r[14],
            plated=bool(r[15]),
        )
    if t == "POURED":
        return r[2], dict(pourFill=[dict(strokeWidth=r[3], fill=r[4], path=r[5])])
    if t in ("LINE", "ARC"):
        return k, dict(
            netName=r[3],
            layerId=r[4],
            startX=r[5],
            startY=r[6],
            endX=r[7],
            endY=r[8],
            angle=r[9] if t == "ARC" else 0,
            width=r[10] if t == "ARC" else r[9],
        )
    if t in ("POLY", "FILL", "POUR"):
        return k, dict(netName=r[3], layerId=r[4], width=r[5], path=r[{"POLY": 6, "FILL": 7, "POUR": 8}[t]])
    if t == "TEARDROP":
        return k, dict(netName=r[2], layerId=r[3], path=r[4])
    if t == "RULE" and "blind" in str(r[2]).lower():
        return k, dict(ruleContext=r[4])
    return None


def read_legacy(name, data):
    base = PurePosixPath(name).stem
    doc = None
    for no, line in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
            if not r:
                continue
            if r[0] == "DOCTYPE":
                if doc:
                    yield doc
                doc = Document(r[1], base)
            elif doc and r[0] == "HEAD":
                doc.uid = r[1].get("uuid") or doc.uid
            elif doc and len(r) > 1 and (record := old_record(r)):
                doc.add(r[0], *record)
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise DesignError(f"{name} 第 {no} 行数据损坏 ({e})") from e
    if doc:
        yield doc


def catalog(files):
    docs = {}
    names = {}
    expected = set()
    for name, data in files.items():
        suffix = PurePosixPath(name).suffix.lower()
        if suffix == ".eprj3" or PurePosixPath(name).name.lower() == "project.json":
            idx = json.loads(data.decode("utf-8-sig"))
            for key, item in idx.get("profile", idx).get("pcbs", {}).items():
                uid = item.get("uuid", key) if isinstance(item, dict) else key
                names[uid] = item.get("title") if isinstance(item, dict) else item
                if suffix == ".eprj3":
                    expected.add(uid)
            continue
        if suffix in {".epru", ".epcb2", ".efp2", ".elibu", ".elib2"}:
            records = read_stream(name, data)
        elif suffix in {".epcb", ".efoo"}:
            records = read_legacy(name, data)
        else:
            continue
        for doc in records:
            if doc.kind in ("PCB", "FOOTPRINT", "DEVICE"):
                docs[doc.uid] = doc
    pcbs = {
        k: d
        for k, d in docs.items()
        if d.kind == "PCB" and not d.deleted and (not expected or k in expected)
    }
    for key, doc in pcbs.items():
        doc.title = doc.title or names.get(key) or key
    missing = expected - set(pcbs)
    if missing:
        raise DesignError("工程缺少 PCB 文档 " + "、".join(str(names.get(k) or k) for k in sorted(missing)))
    if not pcbs:
        raise DesignError("未找到立创专业版 PCB 文档，请检查板图和工程引用")
    footprints = {k: d for k, d in docs.items() if d.kind == "FOOTPRINT" and not d.deleted}
    for doc in docs.values():
        if doc.kind == "DEVICE" and not doc.deleted:
            footprints[("device", doc.uid)] = doc
    for name, data in files.items():
        if PurePosixPath(name).name.lower() == "project.json":
            for uid, d in json.loads(data.decode("utf-8-sig")).get("devices", {}).items():
                if isinstance(d, dict):
                    footprints["device", uid] = Document(
                        "DEVICE", uid, attributes=d.get("attributes") or {}
                    )
    return sorted(pcbs.values(), key=lambda p: p.title), footprints
