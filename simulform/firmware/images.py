"""Build targets, pin assignments and checked little-endian flash images."""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

from ..board import DesignError


@dataclass(frozen=True)
class Target:
    name: str
    part: str
    pins: tuple[str, str, str]
    flash: int
    isa: int
    size: int
    digest: str

    def example(self):
        if getattr(sys, "frozen", False):
            root = Path(sys.executable).resolve().parent
        elif os.environ.get("SIMULFORM_ROOT"):
            root = Path(os.environ["SIMULFORM_ROOT"])
        else:
            root = Path(__file__).resolve().parents[2]
        f = root / "examples" / "firmware" / (self.part + ".elf")
        if not f.is_file() or f.stat().st_size > LIMIT:
            raise DesignError(f"缺少示例固件 {f.name}。请保留 examples/firmware 目录。")
        data = f.read_bytes()
        if sha(data) != self.digest:
            raise DesignError(f"内置固件 {f.name} 已被修改，需恢复原始文件")
        return data


LIMIT = 2_000_000
STM = Target(
    "STM32F407 · Discovery",
    "stm32f407",
    ("PA6", "PA0", "PA7"),
    0x08000000,
    40,
    1024 * 1024,
    "8d02e72eec0b31cb018d3da74425223dbd6cebceb54835c78f11fadf8ac22076",
)
FE = Target(
    "FE310 · HiFive1",
    "fe310",
    ("GPIO16", "GPIO18", "GPIO17"),
    0x20400000,
    243,
    4 * 1024 * 1024,
    "012f15b7f575123bf6ebfac71d8d1e69c239d4c30fa62fca226d9f2ce643fed6",
)
C3 = Target(
    "ESP32-C3 · RISC-V",
    "esp32c3",
    ("GPIO18", "GPIO4", "GPIO19"),
    0x40380000,
    243,
    384 * 1024,
    "8fa38f044901651c8f05a784b904571b9c05b29edf02393c0761bb1480b05931",
)
XT = Target(
    "ESP32 · Xtensa LX6",
    "esp32",
    ("GPIO2", "GPIO4", "GPIO18"),
    0x40080000,
    94,
    128 * 1024,
    "406c45b424c5e1cdd537cf4fbec808a376f0e730d2533e65e897930977bf4ed1",
)
TARGETS = {c.part: c for c in (STM, FE, C3, XT)}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_elf(data, target):
    """Only simple flash-only images. Discard section tables, symbols and file paths."""
    if len(data) > LIMIT or len(data) < 52 or data[:7] != b"\x7fELF\x01\x01\x01":
        raise DesignError("仅支持 2 MB 以内的 32 位小端 ELF 固件")
    _, kind, isa, ver, entry, ph, _, _, hs, ps, num, _, _, _ = struct.unpack_from("<16sHHIIIIIHHHHHH", data)
    if (
        kind != 2
        or isa != target.isa
        or ver != 1
        or ps != 32
        or hs != 52
        or not 1 <= num <= 64
        or ph + ps * num > len(data)
    ):
        raise DesignError("ELF 类型、目标架构或程序头与所选芯片不匹配")
    flash = bytearray()
    filled = []
    can_start = False
    for i in range(num):
        typ, offset, addr, phy, size, mem, flags, _ = struct.unpack_from("<8I", data, ph + i * ps)
        if typ != 1 or not mem:
            continue
        start = phy - target.flash
        end = start + mem
        if (
            start < 0
            or end > target.size
            or size > mem
            or offset + size > len(data)
            or phy != addr
            or flags & 2
        ):
            raise DesignError("此适配器只加载放在目标代码区的只读程序段，请核对链接地址和段权限")
        if any(start < b and end > a for a, b in filled):
            raise DesignError("ELF 中的程序段重叠")
        if flags & 1 and addr <= (entry & ~1 if target.isa == 40 else entry) < addr + size:
            can_start = True
        filled.append((start, end))
        if end > len(flash):
            flash.extend(bytes(end - len(flash)))
        flash[start : start + size] = data[offset : offset + size]
    if not can_start or not filled or min(a for a, _ in filled) != 0:
        raise DesignError("缺少有效的代码基址或程序入口")
    if target.isa == 40:
        if len(flash) < 8:
            raise DesignError("缺少 Cortex-M 向量表")
        stack, reset = struct.unpack_from("<II", flash)
        if not (0x20000000 < stack <= 0x20020000 and stack % 4 == 0 and reset & 1 and reset == entry):
            raise DesignError("请在闪存起点提供有效的 STM32 栈指针与复位向量")
    elif target.isa == 243 and entry % 2:
        raise DesignError("程序入口未对齐")
    return bytes(flash), entry


def attach_elf(path, target):
    f = Path(path)
    if f.suffix.lower() != ".elf" or f.stat().st_size > LIMIT:
        raise DesignError("需要一个不超过 2 MB 的 .elf 文件")
    data = f.read_bytes()
    read_elf(data, target)
    return {"name": f.name, "sha256": sha(data), "data": base64.b64encode(data).decode("ascii")}


def firmware(target, image=None):
    if image is None:
        data = target.example()
        name = target.part + ".elf"
    else:
        if not isinstance(image, dict):
            raise DesignError("固件记录无效")
        source = image.get("data")
        name = image.get("name")
        if (
            not isinstance(source, str)
            or len(source) > 3_000_000
            or not isinstance(name, str)
            or not 1 <= len(name) <= 200
        ):
            raise DesignError("固件名称或文件大小无效")
        try:
            data = base64.b64decode(source, validate=True)
        except (binascii.Error, ValueError) as e:
            raise DesignError("工程内嵌的固件数据损坏") from e
        if sha(data) != image.get("sha256"):
            raise DesignError("工程固件与保存时的校验值不一致")
    code, entry = read_elf(data, target)
    return (
        code,
        entry,
        dict(name=name, sha256=sha(data), entry=hex(entry), base=hex(target.flash), bytes=len(code)),
    )
