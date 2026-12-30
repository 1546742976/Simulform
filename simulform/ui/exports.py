"""Desktop export destinations. The save dialog checks only the name it returns."""

import hashlib
from itertools import count
from pathlib import Path

from ..board import DesignError


def output_file(name, suffix, *, sources=(), alternatives=(), append_unknown=False):
    """Validate the final path before writing. Keep Qt's normal overwrite confirmation."""
    selected = target = Path(name)
    if target.suffix.lower() not in (suffix, *alternatives):
        if target.suffix and not append_unknown:
            raise DesignError("请选择 " + " 或 ".join((suffix, *alternatives)) + " 文件")
        target = Path(str(target) + suffix)

    resolved = target.resolve()
    exists = target.exists()
    for source in sources:
        if source is None:
            continue
        source = Path(source)
        if resolved == source.resolve() or (exists and source.is_file() and target.samefile(source)):
            raise DesignError(f"为保留原文件 {source.name}，请换一个文件名或目录。")
    if exists and target != selected:
        raise DesignError(f"{target.name} 已存在。请更名，或输入完整文件名并确认替换。")
    return target


def protect_network(path, packet):
    """After a project is reopened, only the original name and digest are available."""
    from ..signals.touchstone import LIMIT

    if not packet or path.name.casefold() != packet["name"].casefold():
        return
    if path.is_file() and path.stat().st_size <= LIMIT:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == packet["sha256"]:
                raise DesignError(f"为保留原始网络 {path.name}，请换一个文件名或目录。")


def write_png(path, pixmap):
    """Keep an existing image intact if encoding or writing fails."""
    from PySide6.QtCore import QIODevice, QSaveFile

    target = QSaveFile(str(path))
    if not target.open(QIODevice.WriteOnly):
        raise DesignError(f"无法写入 {path.name}。{target.errorString()}")
    if not pixmap.save(target, "PNG"):
        target.cancelWriting()
        raise DesignError("未能生成 PNG 图像")
    if not target.commit():
        raise DesignError(f"无法保存 {path.name}。{target.errorString()}")


def new_folder(parent, name):
    """Reserve an unused report directory before any files are exported."""
    for i in count(1):
        path = Path(parent) / (name if i == 1 else f"{name}-{i}")
        try:
            path.mkdir()
        except FileExistsError:
            continue
        return path
