"""Portable Touchstone attachment and real-reference power-wave transformations.

Indices in a Network are zero based: s[f, out, in]. The GUI and a Touchstone
file use 1-based ports. No external data is executed or re-read on reopening.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from ..board import DesignError
from ..project import atomic_write
from .schema import check_abort

LIMIT = 10_000_000
MAX_PORTS = 16
MAX_POINTS = 100_000
MAX_COEFFICIENTS = 500_000


def _ref(z, n):
    try:
        raw = np.asarray(z)
        if np.iscomplexobj(raw):
            if np.any(raw.imag != 0):
                raise ValueError
            raw = raw.real
        a = np.broadcast_to(raw.astype(float), (n,)).copy()
    except (TypeError, ValueError, OverflowError) as exc:
        raise DesignError("每个端口需要一个实数参考阻抗") from exc
    if not np.all(np.isfinite(a) & (a >= 1e-6) & (a <= 1e9)):
        raise DesignError("需要 1 µΩ 至 1 GΩ 之间的实数参考阻抗")
    return a


def _basis(order, n):
    """Rows map normalized single-ended waves to ordered D, C and S waves."""
    if len(order) != n:
        raise DesignError("混模顺序与端口数不符")
    u = np.zeros((n, n))
    for row, token in enumerate(order):
        if re.fullmatch(r"S[1-9]\d?", token):
            p = int(token[1:]) - 1
            if not 0 <= p < n:
                raise DesignError("混模中的独立单端端口越界")
            u[row, p] = 1
        elif re.fullmatch(r"[DC][1-9]\d?,[1-9]\d?", token):
            p, q = (int(j) - 1 for j in token[1:].split(","))
            if not 0 <= p < n or not 0 <= q < n or p == q:
                raise DesignError("混模端口对越界或重复")
            u[row, p] = np.sqrt(0.5)
            u[row, q] = -u[row, p] if token.startswith("D") else u[row, p]
        else:
            raise DesignError("混模顺序请用 D1,2 C1,2 S3 一类的编号")
    if not np.allclose(u @ u.T, np.eye(n), atol=1e-12):
        raise DesignError("每对混模端口都需要一个差模和一个共模，端口不能重用")
    return u


def modal_refs(order, single):
    """Touchstone [Reference] is always in physical single-ended port order."""
    if not order:
        return single
    u = _basis(order, len(single))
    out = []
    for row, token in zip(u, order, strict=True):
        z = single[row != 0]
        if z.size == 2 and not np.isclose(z[0], z[1], rtol=1e-12, atol=0):
            raise DesignError("差分对的两根线需要相同的参考阻抗。请先对单端端口重归一化。")
        out.append(z[0] * {"D": 2, "C": 0.5, "S": 1}[token[0]])
    return np.array(out)


def physical_refs(order, modal):
    if not order:
        return modal
    u = _basis(order, len(modal))
    out = np.zeros(len(order))
    for i, token in enumerate(order):
        out[u[i] != 0] = modal[i] * {"D": 0.5, "C": 2, "S": 1}[token[0]]
    if not np.allclose(modal_refs(order, out), modal, rtol=1e-12, atol=0):
        raise DesignError("差模和共模的参考阻抗需分别是同一单端参考值的两倍和一半")
    return out


@dataclass(frozen=True)
class Network:
    frequency: np.ndarray
    s: np.ndarray
    z0: np.ndarray | float = 50.0
    name: str = ""
    sha256: str = ""
    labels: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    order: tuple[str, ...] = ()
    placeholder: bool = False

    def __post_init__(self):
        f = np.asarray(self.frequency, dtype=float)
        values = np.asarray(self.s, dtype=complex)
        if (
            f.ndim != 1
            or not 0 < len(f) <= MAX_POINTS
            or not np.isfinite(f).all()
            or f[0] < 0
            or f[-1] > 1e16
            or np.any(np.diff(f) <= 0)
        ):
            raise DesignError("频率须从非负值严格递增，最多 100000 个频点且不超过 10 PHz")
        if (
            values.ndim != 3
            or values.shape[0] != len(f)
            or not 1 <= values.shape[1] <= MAX_PORTS
            or values.shape[1] != values.shape[2]
            or values.size > MAX_COEFFICIENTS
            or not np.isfinite(values).all()
            or np.any(np.abs(values) > 1e12)
        ):
            raise DesignError("S 矩阵无效，最多 16 端口、500000 个有限复数，幅值不超过 10¹²")
        n = values.shape[1]
        z = _ref(self.z0, n)
        physical_refs(self.order, z)
        labels = self.labels or self.order or tuple(f"P{i + 1}" for i in range(n))
        if len(labels) != n:
            raise DesignError("端口名称数量错误")
        for key, obj in (("frequency", f), ("s", values), ("z0", z), ("labels", tuple(labels))):
            object.__setattr__(self, key, obj)

    @property
    def nports(self):
        return self.s.shape[1]

    def mixed(self, pairs):
        """Order D1…Dp, C1…Cp, then unpaired single ports in numerical order."""
        if self.order:
            raise DesignError("请先将混模文件还原到单端，再更换端口配对")
        pairs = list(pairs)
        if not pairs:
            return self
        paired = set()
        for pair in pairs:
            if (
                not isinstance(pair, (tuple, list))
                or len(pair) != 2
                or not all(isinstance(i, (int, np.integer)) and 0 <= i < self.nports for i in pair)
            ):
                raise DesignError("混模配对需要两个有效的端口编号")
            paired.update(pair)
        order = tuple(f"{k}{i + 1},{j + 1}" for k in ("D", "C") for i, j in pairs)
        order += tuple(f"S{i + 1}" for i in range(self.nports) if i not in paired)
        return self.to_order(order)

    def to_order(self, order):
        if self.order:
            raise DesignError("仅允许从单端变换到混模")
        u = _basis(order, self.nports)
        return replace(
            self, order=tuple(order), labels=tuple(order), z0=modal_refs(order, self.z0), s=u @ self.s @ u.T
        )

    def single_ended(self):
        if not self.order:
            return self
        u = _basis(self.order, self.nports)
        return replace(self, order=(), labels=(), z0=physical_refs(self.order, self.z0), s=u.T @ self.s @ u)

    def renormalized(self, z0):
        """Change real wave reference directly, including throughs and opens.

        The two diagonal blocks of the wave basis change are P and Q.
        Solve S' (P + Q S) = Q + P S, avoiding conversion via singular Z.
        """
        z = _ref(z0, self.nports)
        if np.array_equal(z, self.z0):
            return self
        if self.placeholder:
            raise DesignError("文件已标注参考阻抗为占位值，不可据此重归一化")
        physical_refs(self.order, z)
        ratio = np.sqrt(self.z0 / z)
        p = (ratio + 1 / ratio) / 2
        q = (ratio - 1 / ratio) / 2
        a = np.diag(p) + q[:, None] * self.s
        b = np.diag(q) + p[:, None] * self.s
        try:
            new = np.linalg.solve(a.transpose(0, 2, 1), b.transpose(0, 2, 1)).transpose(0, 2, 1)
        except np.linalg.LinAlgError as e:
            raise DesignError("参考阻抗变换奇异，检查端口阻抗与网络是否有源") from e
        return replace(self, z0=z, s=new)

    def deembed(self, delays):
        """Remove matched, lossless reference-plane delay from each port in seconds."""
        delay = np.asarray(delays, dtype=float)
        if delay.shape != (self.nports,) or not np.isfinite(delay).all() or np.any(np.abs(delay) > 1):
            raise DesignError("每个端口需要一个有效的单程参考面延时")
        if not delay.any():
            return self
        correction = np.exp((2j * np.pi * self.frequency[:, None]) * delay)
        return replace(self, s=self.s * correction[:, :, None] * correction[:, None, :])


def _basename(name):
    if (
        not isinstance(name, str)
        or not 1 <= len(name) <= 255
        or re.search(r"[\x00-\x1f/\\:]", name)
        or not re.search(r"\.(?:s(?:[1-9]|1[0-6])p|ts)$", name, re.IGNORECASE)
    ):
        raise DesignError("请选择 .s1p 至 .s16p 或 .ts 文件")
    return name


def parse_network(raw, name, cancel=None):
    """Parse in memory. The suffix supplies the port count in a v1 file."""
    from .touchstone_codec import decode

    check_abort(cancel)
    _basename(name)
    if not isinstance(raw, bytes) or not 0 < len(raw) <= LIMIT:
        raise DesignError("Touchstone 文件不能为空或超过 10 MB")
    return decode(raw, name, hashlib.sha256(raw).hexdigest(), cancel)


def attach_network(path):
    """Validate before embedding bytes; retain the original, unedited sweep."""
    file = Path(path)
    _basename(file.name)
    if not file.is_file() or file.stat().st_size > LIMIT:
        raise DesignError("Touchstone 文件不存在或超过 10 MB")
    with file.open("rb") as f:
        raw = f.read(LIMIT + 1)
    net = parse_network(raw, file.name)
    return dict(name=file.name, sha256=net.sha256, data=base64.b64encode(raw).decode("ascii"))


def read_network(packet, cancel=None):
    check_abort(cancel)
    if not isinstance(packet, dict):
        raise DesignError("缺少嵌入的 Touchstone 网络")
    name = _basename(packet.get("name"))
    encoded = packet.get("data")
    if not isinstance(encoded, str) or len(encoded) > 4 * ((LIMIT + 2) // 3):
        raise DesignError("嵌入的 Touchstone 数据无效或超过 10 MB")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise DesignError("Touchstone 附件损坏") from exc
    if hashlib.sha256(raw).hexdigest() != packet.get("sha256"):
        raise DesignError("Touchstone 附件校验值与原文件不符")
    return parse_network(raw, name, cancel)


def from_capture(capture):
    """Reassemble the entire matrix, not just the two traces visible on screen."""
    info = capture.info.get("touchstone")
    if capture.axis != "frequency" or not isinstance(info, dict):
        raise DesignError("当前分析没有可导出的频率网络")
    ports = info["ports"]
    freq = capture.x
    try:
        s = np.array(
            [[capture.values[k] for k in row] for row in info["channels"]], dtype=complex
        ).transpose(2, 0, 1)
        if s.shape != (len(freq), ports, ports):
            raise ValueError
        if info.get("dc") is not None:
            dc = np.array(info["dc"])
            if dc.shape != (ports, ports, 2):
                raise ValueError
            freq = np.r_[0.0, freq]
            s = np.concatenate([(dc[..., 0] + 1j * dc[..., 1])[None], s])
    except (KeyError, TypeError, ValueError) as e:
        raise DesignError("结果缺少完整的 S 参数矩阵") from e
    return Network(
        freq,
        s,
        info["z0"],
        labels=tuple(info.get("labels", ())),
        order=tuple(info.get("order", ())),
        placeholder=bool(info.get("placeholder")),
    )


def write_network(path, capture):
    from .touchstone_codec import encode

    network = capture if isinstance(capture, Network) else from_capture(capture)
    file = Path(path)
    extension = f".s{network.nports}p"
    if not file.suffix:
        file = file.with_suffix(extension)
    if file.suffix.lower() not in (extension, ".ts"):
        raise DesignError(f"该网络请导出为 {extension} 或 .ts 文件")
    raw = encode(network, force_v2=file.suffix.lower() == ".ts")
    atomic_write(file, raw)
    return file
