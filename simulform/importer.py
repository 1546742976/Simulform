"""Read-only, bounded project loaders and content-based board selection."""

import hashlib
import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from .board import Board, DesignError
from .readers.altium import decode_text, read_altium
from .readers.easyeda import read_pro
from .readers.pro_records import catalog

MAX_BYTES = 512 * 1024 * 1024
PRO_FILES = {".epcb2", ".epru", ".eprj3", ".epcb", ".efoo", ".efp2", ".elibu", ".elib2"}
SUPPORTED = PRO_FILES | {".epro", ".epro2", ".pcbdoc", ".prjpcb", ".zip", ".json"}


@dataclass
class Choice:
    key: str
    title: str
    kind: str
    data: object = field(repr=False)


@dataclass
class Design:
    source: Path
    fingerprint: str
    boards: list[Choice]
    footprints: dict = field(default_factory=dict, repr=False)

    def read(self, key: str | None = None) -> Board:
        if not key and len(self.boards) > 1:
            raise DesignError("请指定板图 " + "、".join(d.title for d in self.boards))
        matched = [d for d in self.boards if not key or d.key == key or d.title == key]
        if len(matched) != 1:
            raise DesignError(f"未找到唯一板图 {key}，请按编号选择")
        pick = matched[0]
        try:
            if pick.kind == "AD":
                board = read_altium(pick.data, pick.title)
            elif pick.kind == "EasyEDA Std":
                from .readers.standard import read_standard

                board = read_standard(pick.data, pick.title)
            else:
                board = read_pro(pick.data, self.footprints, pick.kind)
        except DesignError:
            raise
        except (KeyError, TypeError, ValueError, IndexError, OverflowError) as e:
            raise DesignError(f"{pick.title} 缺少或损坏的板图数据 ({e})") from e
        board.source = self.source
        board.key = pick.key
        board.fingerprint = self.fingerprint
        return board


def _read(path, limit=MAX_BYTES):
    if not path.is_file():
        raise DesignError(f"找不到设计文件 {path.name}")
    if path.stat().st_size > limit:
        raise DesignError("设计文件过大，请拆分工程后打开")
    return path.read_bytes()


def _from_zip(data):
    files = {}
    limit = MAX_BYTES
    with ZipFile(BytesIO(data)) as z:
        for item in z.infolist():
            name = item.filename.replace("\\", "/")
            if (
                item.is_dir()
                or name.startswith("__MACOSX/")
                or PurePosixPath(name).suffix.lower() not in PRO_FILES | {".json"}
            ):
                continue
            if item.flag_bits & 1:
                raise DesignError("该工程已加密，请先在原编辑器中导出未加密副本")
            if item.file_size > limit or len(files) >= 20000:
                raise DesignError("压缩包展开后超过读取上限")
            if name in files:
                raise DesignError("压缩包存在重复文档 " + name)
            files[name] = z.read(item)
            limit -= item.file_size
    return files


def _relative_file(root, name):
    name = name.strip().strip('"').replace("\\", "/")
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or ":" in name:
        raise DesignError(f"工程引用超出目录，请单独打开 {p.name}")
    file = root
    for part in p.parts:
        candidate = file / part
        if not candidate.exists():
            matches = (
                [s for s in file.iterdir() if s.name.casefold() == part.casefold()] if file.is_dir() else []
            )
            if len(matches) != 1:
                raise DesignError("缺少引用文件 " + name)
            candidate = matches[0]
        file = candidate.resolve()
        if not file.is_relative_to(root):
            raise DesignError(f"工程引用超出目录 {name}")
    return file


def _extend_hash(h, path, data):
    h.update(str(path).encode("utf8") + b"\0")
    h.update(len(data).to_bytes(8, "little"))
    h.update(data)


def _scan(path):
    path = Path(path).expanduser().resolve()
    if path.is_dir():
        indexes = [p for p in path.iterdir() if p.suffix.lower() == ".eprj3"]
        if len(indexes) != 1:
            raise DesignError("请在文件夹里选择唯一的 .eprj3 工程索引")
        path = indexes[0].resolve()
    data = _read(path)
    ext = path.suffix.lower()
    h = hashlib.sha256(data)
    if ext == ".pcbdoc":
        return Design(path, h.hexdigest(), [Choice("pcb", path.stem, "AD", data)])
    if ext == ".prjpcb":
        matches = re.findall(r"(?im)^\s*DocumentPath\s*=\s*([^\r\n]+)", decode_text(data))
        choices = []
        limit = MAX_BYTES
        for name in dict.fromkeys(matches):
            if not name.strip().strip('"').lower().endswith(".pcbdoc"):
                continue
            target = _relative_file(path.parent, name)
            raw = _read(target, limit)
            key = target.relative_to(path.parent).as_posix()
            _extend_hash(h, key, raw)
            choices.append(Choice(key, target.stem, "AD", raw))
            limit -= len(raw)
        if not choices:
            raise DesignError("AD 工程没有 PcbDoc 引用")
        return Design(path, h.hexdigest(), choices)
    if data.startswith(b"PK\x03\x04"):
        files = _from_zip(data)
    elif ext == ".eprj3":
        files = {path.name: data}
        limit = MAX_BYTES
        for p in sorted(path.parent.rglob("*")):
            if p.suffix.lower() not in PRO_FILES - {".eprj3"} or not p.is_file():
                continue
            if not p.resolve().is_relative_to(path.parent):
                raise DesignError("工程文档链接指向外部目录 " + p.name)
            name = p.relative_to(path.parent).as_posix()
            files[name] = _read(p, limit)
            _extend_hash(h, name, files[name])
            limit -= len(files[name])
    else:
        files = {path.name: data}
    if any(PurePosixPath(k).suffix.lower() in PRO_FILES for k in files):
        boards, fps = catalog(files)
        if any(k.lower().endswith(".eprj3") for k in files):
            kind = "EasyEDA Pro 3"
        else:
            kind = "EasyEDA Pro 1" if any(k.lower().endswith(".epcb") for k in files) else "EasyEDA Pro 2"
        return Design(path, h.hexdigest(), [Choice(d.uid, d.title, kind, d) for d in boards], fps)
    if ext in (".json", ".zip"):
        from .readers.standard import standard_files

        choices = [Choice(name, title, "EasyEDA Std", obj) for name, title, obj in standard_files(files)]
        if choices:
            return Design(path, h.hexdigest(), choices)
    raise DesignError("无法识别板图，请选择立创 EDA 或 Altium Designer 的 PCB 文件")


def open_design(path):
    try:
        return _scan(path)
    except DesignError:
        raise
    except (OSError, KeyError, TypeError, ValueError, BadZipFile, IndexError) as e:
        raise DesignError(f"无法读取设计文件 ({e})") from e


def read_board(path, key=None):
    return open_design(path).read(key)
