"""Shared parameter checks for the model gallery, JSON and interactive editors."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from ..board import DesignError
from ..scenario import bounded
from .waves import quantity


@dataclass(frozen=True)
class Field:
    label: str
    default: float | int | str
    unit: str = ""
    lo: float = -1e15
    hi: float = 1e15
    choices: dict | None = None
    tip: str = ""
    integer: bool = False

    def check(self, value):
        if self.choices:
            if not isinstance(value, str) or value not in self.choices:
                raise DesignError(self.label + " 选项无效")
            return value
        if isinstance(self.default, str):
            if not isinstance(value, str) or len(value) > 4096:
                raise DesignError(self.label + " 需要长度不超过 4096 的文本")
            return value.strip()
        if isinstance(value, str):
            value = quantity(value, self.unit)
        n = bounded(value, self.label, self.lo, self.hi)
        if self.integer:
            if int(n) != n:
                raise DesignError(self.label + " 需要整数")
            return int(n)
        return n


def choice(label, value, options, tip=""):
    return Field(label, value, choices=options, tip=tip)


def integer(label, value, lo, hi, unit="", tip=""):
    return Field(label, value, unit=unit, lo=lo, hi=hi, integer=True, tip=tip)


@dataclass(frozen=True)
class Model:
    group: str
    name: str
    about: str
    groups: dict[str, dict[str, Field]]
    run: Callable

    @property
    def fields(self):
        return {key: field for row in self.groups.values() for key, field in row.items()}

    def values(self, params=None):
        params = {} if params is None else params
        if not isinstance(params, dict):
            raise DesignError("实验参数需要使用对象")
        fields = self.fields
        extra = set(params) - set(fields)
        if extra:
            raise DesignError("未知实验参数 " + ", ".join(map(str, extra))[:120])
        return {k: field.check(params.get(k, field.default)) for k, field in fields.items()}

    def config(self, overrides=None):
        return {"name": self.name, "params": self.values(overrides)}


def byte_data(text, limit=16, empty=False):
    text = re.sub(r"[\s,]+", "", text)
    if not text and empty:
        return b""
    if not re.fullmatch(r"[0-9a-fA-F]+", text) or len(text) % 2 or not 1 <= len(text) // 2 <= limit:
        raise DesignError(f"请输入 1 到 {limit} 个十六进制字节，例如 A5 3C")
    return bytes.fromhex(text)


def check_abort(cancel):
    if cancel and cancel():
        raise DesignError("已取消本次计算")
