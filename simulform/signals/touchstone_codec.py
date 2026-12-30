"""Reader/writer for Touchstone 1.x/2.x power-wave S files.

The 2-port column convention in v1 is the exception. Multiport and triangular
arrays are row-major; symmetry of triangular data is transpose, not adjoint.
"""

from __future__ import annotations

import io
import re
from array import array

import numpy as np

from ..board import DesignError
from .schema import check_abort
from .touchstone import (
    MAX_COEFFICIENTS,
    MAX_POINTS,
    MAX_PORTS,
    Network,
    _ref,
    modal_refs,
    physical_refs,
)

SCALES = {"HZ": 1.0, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}
NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?", re.ASCII)
PORT = re.compile(r"port\s*\[\s*(\d{1,2})\s*\]\s*=\s*(.*)", re.IGNORECASE)
KEYS = {
    "number of ports",
    "number of frequencies",
    "two-port data order",
    "reference",
    "mixed-mode order",
    "matrix format",
    "number of noise frequencies",
}


def _number(s):
    if len(s) > 80 or not NUMBER.fullmatch(s):
        raise DesignError(f"非法数值 {s[:32]}")
    x = float(s.replace("D", "e").replace("d", "e"))
    if not np.isfinite(x):
        raise DesignError("S 参数和频率需要有限数值")
    return x


def _index(text):
    if not re.fullmatch(r"[0-9]{1,8}", text):
        raise DesignError("端口数与频点数需要非负整数")
    return int(text)


def _options(line):
    tokens = line.upper().split()
    found = {}
    choices = {"unit": SCALES, "format": ("MA", "DB", "RI"), "type": ("S", "Z", "Y", "H", "G")}
    i = 0
    while i < len(tokens):
        word = tokens[i]
        i += 1
        if word == "R":
            key = "ref"
            value = []
            while i < len(tokens) and NUMBER.fullmatch(tokens[i]):
                value.append(_number(tokens[i]))
                i += 1
            # A trailing bare R in scikit-rf's write_z0 export announces
            # one Port Impedance comment after every frequency. Defer the
            # check until all rows have been read. Never assume 50 Ω here.
            if not value and i != len(tokens):
                raise DesignError("选项 R 后缺少参考阻抗")
        else:
            key = next((k for k, group in choices.items() if word in group), None)
            if key is None:
                raise DesignError("未知 Touchstone 选项 " + word[:30])
            value = word
        if key in found:
            raise DesignError("重复 Touchstone 选项 " + word[:30])
        found[key] = value
    if found.get("type", "S") != "S":
        raise DesignError("当前只读 S 参数，请在原软件将 Z/Y/G/H 转换成 S 后导出")
    return SCALES[found.get("unit", "GHZ")], found.get("format", "MA"), found.get("ref", [50.0])


def _pairs(n, kind, two):
    pairs = [
        (i, j)
        for i in range(n)
        for j in range(n)
        if kind == "full" or (kind == "lower" and j <= i) or (kind == "upper" and j >= i)
    ]
    if not pairs:
        raise DesignError("矩阵格式应为 Full、Lower 或 Upper")
    if n == 2 and kind == "full" and two == "21_12":
        pairs[1], pairs[2] = pairs[2], pairs[1]
    return pairs


class _Reader:
    def __init__(self, name):
        self.name = name
        self.version = None
        self.suffix = (
            None if name.lower().endswith(".ts") else int(re.search(r"(\d+)p$", name, re.IGNORECASE)[1])
        )
        self.option = None
        self.meta = {}
        self.pending = ""
        self.section = "header"
        self.labels = {}
        self.placeholder = False
        self.impedance = None
        self.impedance_rows = 0
        self.samples = array("d")
        self.row = []
        self.rows = 0
        self.noise = 0
        self.last_noise = -1
        self.notes = []

    def prepare(self):
        if self.option is None:
            raise DesignError("Touchstone 缺少以 # 开头的选项行")
        h = self.meta
        scale, fmt, ref = self.option
        if self.version:
            if "number of ports" not in h or "number of frequencies" not in h:
                raise DesignError("2.x 文件缺少端口数或频点数")
            n = _index(h["number of ports"])
            if self.suffix is not None and self.suffix != n:
                raise DesignError("文件扩展名与端口数不符")
            if len(ref) != 1:
                raise DesignError("2.x 文件的各端口参考阻抗需写入 [Reference]")
            if "reference" in h:
                ref = [_number(v) for v in h["reference"].split()]
                if len(ref) != n:
                    raise DesignError("[Reference] 数量应与端口数相同")
            if ("two-port data order" in h) != (n == 2):
                raise DesignError("2.x 文件只有双端口需要且必须给出 [Two-Port Data Order]")
            cnt = _index(h["number of frequencies"])
            if not 0 < cnt <= MAX_POINTS or cnt * n * n > MAX_COEFFICIENTS:
                raise DesignError("文件声明的频点数量超出可用范围")
            if "number of noise frequencies" in h and n != 2:
                raise DesignError("仅双端口可声明噪声数据")
        else:
            n = self.suffix
        if n is None or not 1 <= n <= MAX_PORTS:
            raise DesignError("Touchstone 仅支持 1 至 16 端口。无版本号的文件请使用 .sNp 后缀")
        if any(i >= n or i < 0 for i in self.labels):
            raise DesignError("注释中的端口编号越界")
        if "mixed-mode order" in h:
            raw = re.sub(r"\s*,\s*", ",", h["mixed-mode order"])
            self.order = tuple(raw.upper().split())
            if len(self.order) != n:
                raise DesignError("混模顺序数量与端口数不符")
        else:
            self.order = ()
        self.z0 = modal_refs(self.order, _ref(ref, n)) if ref else None
        two = h.get("two-port data order", "21_12")
        if two not in ("12_21", "21_12"):
            raise DesignError("双端口数据顺序须为 21_12 或 12_21")
        self.n = n
        self.pairs = _pairs(n, h.get("matrix format", "full").lower(), two)
        self.width = 1 + 2 * len(self.pairs)
        self.scale = scale
        self.fmt = fmt
        self.section = "network"

    def comment(self, txt):
        if label := PORT.match(txt):
            self.labels[int(label[1]) - 1] = label[2].strip()[:96]
        elif re.match(r"port impedance\s", txt, re.IGNORECASE):
            words = txt.split()[2:]
            values = np.array([_number(w) for w in words])
            if self.impedance is not None and (
                len(values) != len(self.impedance)
                or not np.allclose(values, self.impedance, rtol=1e-8, atol=1e-8)
            ):
                raise DesignError("不支持随频率变化的端口参考阻抗，请先用原工具转换到固定实数阻抗")
            if self.impedance is None:
                self.impedance = values
            if self.option is not None and not self.option[2]:
                if self.row or self.rows != self.impedance_rows + 1:
                    raise DesignError("选项 R 留空时，每个频点后需要一行 Port Impedance")
                self.impedance_rows += 1
        elif any(
            s in txt.lower() for s in ("placeholder", "do not renormali", "feed line's own impedance")
        ):
            self.placeholder = True

    def keyword(self, k, v):
        self.pending = ""
        if k == "version":
            if self.option is not None or self.version is not None or v not in ("2.0", "2.1"):
                raise DesignError("文件首行仅接受 [Version] 2.0 或 2.1，1.x 文件不写版本号")
            self.version = v
            return
        if not self.version or self.option is None:
            raise DesignError("2.x 文件需要先写 [Version] 和 # 选项行")
        if k in self.meta:
            raise DesignError(f"重复的关键字 [{k}]")
        if k in ("begin information", "network data", "noise data", "end") and v:
            raise DesignError(f"[{k}] 后需另起一行")
        if k == "end" and self.section in ("network", "noise"):
            self.section = "done"
        elif k == "noise data" and self.section == "network":
            if self.row or "number of noise frequencies" not in self.meta:
                raise DesignError("缺少噪声频点数或网络数据不完整")
            self.section = "noise"
        elif self.section != "header":
            raise DesignError(f"网络数据中出现意外关键字 [{k}]")
        elif k == "network data":
            self.prepare()
        elif k == "begin information":
            self.section = "information"
            self.notes.append("文件含辅助信息块。已保留原文件，计算只使用网络数据。")
        elif k in KEYS:
            self.meta[k] = v
            if k in ("reference", "mixed-mode order"):
                self.pending = k
        else:
            raise DesignError("不支持的 Touchstone 关键字 " + k[:64])

    def noise_row(self, terms):
        if len(terms) != 5:
            raise DesignError("噪声段数据不完整")
        f, _, m, _, r = map(_number, terms)
        if f <= self.last_noise or f < 0 or m < 0 or r < 0:
            raise DesignError("无效的噪声数据")
        self.last_noise = f
        self.noise += 1

    def consume(self, s):
        content, _, comment = s.partition("!")
        line = content.strip()
        if self.section == "information":
            if line.lower() == "[end information]":
                self.section = "header"
            return
        self.comment(comment.strip())
        if not line:
            return
        if self.section == "done":
            raise DesignError("[End] 后仍有数据")
        if line.startswith("#"):
            if self.option is not None:
                raise DesignError("文件中存在多条选项行")
            self.option = _options(line[1:])
            return
        if line.startswith("["):
            keyword, sep, v = line[1:].partition("]")
            if not sep:
                raise DesignError("Touchstone 关键字未闭合")
            self.keyword(keyword.strip().lower(), v.strip())
            return
        if self.section == "header":
            if self.pending:
                self.meta[self.pending] += " " + line
                if len(self.meta[self.pending]) > 4096:
                    raise DesignError("头部参数过长")
                return
            if self.version:
                raise DesignError("2.x 文件缺少 [Network Data]")
            self.prepare()
        terms = line.split()
        if (
            not self.version
            and self.n == 2
            and len(terms) == 5
            and self.rows
            and not self.row
            and _number(terms[0]) < self.samples[-self.width]
        ):
            self.section = "noise"
        if self.section == "noise":
            self.noise_row(terms)
            return
        if len(self.row) + len(terms) > self.width:
            raise DesignError("每个频点须另起一行，单个频点的参数个数过多")
        for token in terms:
            if self.fmt == "DB" and len(self.row) % 2 == 1 and token.lower() in ("-inf", "-infinity"):
                self.row.append(-np.inf)
            else:
                self.row.append(_number(token))
        if len(self.row) == self.width:
            self.rows += 1
            if self.rows > MAX_POINTS or self.rows * self.n**2 > MAX_COEFFICIENTS:
                raise DesignError("最多 100000 个频点或 500000 个 S 参数复数")
            if (
                self.row[0] < 0
                or self.row[0] * self.scale > 1e16
                or (self.rows > 1 and self.row[0] <= self.samples[-self.width])
            ):
                raise DesignError("频率需要非负并严格递增，不得超过 10 PHz")
            self.samples.extend(self.row)
            self.row.clear()

    def finish(self, digest):
        if self.version and self.section != "done":
            raise DesignError("2.x 网络文件缺少 [End]")
        if not self.rows or self.row:
            raise DesignError("Touchstone 无有效频点或最后一个频点数据不完整")
        if self.version:
            if self.rows != _index(self.meta["number of frequencies"]):
                raise DesignError("实际频点数不等于声明值")
            if self.noise != _index(self.meta.get("number of noise frequencies", "0")):
                raise DesignError("噪声频点数与声明值不同")
        if self.noise:
            self.notes.append(f"已校验 {self.noise} 行噪声数据，仅分析并导出 S 参数。")
        if self.placeholder:
            self.notes.append("文件标注参考阻抗为占位值。只保留原端口归一化，无法由此换算可靠的物理阻抗。")
        if self.z0 is None:
            if self.impedance is None or self.impedance_rows != self.rows:
                raise DesignError("选项 R 后缺少参考阻抗，或部分频点缺少 Port Impedance")
            self.z0 = _ref(self.impedance[::2], self.n)
            self.notes.append("选项 R 留空。已逐频核对 Port Impedance 注释，采用其中的固定实数端口参考。")
        if self.impedance is not None:
            z = self.impedance
            if (
                z.size != self.n * 2
                or np.any(np.abs(z[1::2]) > 1e-8)
                or not np.allclose(z[::2], self.z0, rtol=1e-8, atol=1e-8)
            ):
                raise DesignError("文件中的端口阻抗注释与固定实数参考值不一致，请先转换到固定实数端口")
        arr = np.frombuffer(self.samples, dtype=float).reshape(-1, self.width)
        f = arr[:, 0] * self.scale
        a, b = arr[:, 1::2], arr[:, 2::2]
        if self.fmt == "RI":
            values = a + 1j * b
        else:
            if self.fmt == "DB":
                if np.any(a > 240):
                    raise DesignError("S 参数幅度超出允许范围")
                a = 10 ** (a / 20)
            if np.any(a < 0):
                raise DesignError("MA 格式的幅度不能为负")
            values = a * np.exp(1j * np.deg2rad(b))
        m = np.empty((self.rows, self.n, self.n), dtype=complex)
        for col, (i, j) in enumerate(self.pairs):
            m[:, i, j] = values[:, col]
            if len(self.pairs) < self.n**2:
                m[:, j, i] = values[:, col]
        labels = self.order or tuple(self.labels.get(i) or f"P{i + 1}" for i in range(self.n))
        return Network(
            f, m, self.z0, self.name, digest, labels, tuple(self.notes), self.order, self.placeholder
        )


def decode(raw, name, digest, cancel):
    try:
        txt = raw.decode("utf-8-sig")
    except UnicodeError:
        txt = raw.decode("latin1")
    doc = _Reader(name)
    for idx, line in enumerate(io.StringIO(txt, newline=None), 1):
        if idx % 256 == 0:
            check_abort(cancel)
        if len(line) > 65536 or "\0" in line:
            raise DesignError(f"Touchstone 第 {idx} 行过长或含二进制数据")
        try:
            doc.consume(line)
        except DesignError as e:
            raise DesignError(f"Touchstone 第 {idx} 行：{e}") from e
    check_abort(cancel)
    return doc.finish(digest)


def encode(network, force_v2=False):
    """Serialize lossless numeric RI values, keeping physical references and mode order."""
    n = network.nports
    reference = physical_refs(network.order, network.z0)
    v2 = bool(force_v2 or network.order or not np.all(reference == reference[0]))
    lines = ["! Simulform | S parameters | frequency Hz"]
    if network.placeholder:
        lines.append("! Reference impedance is a placeholder. Do not renormalize.")
    if not network.order:
        for i, name in enumerate(network.labels):
            safe = re.sub(r"[\x00-\x1F\x7f!]", " ", name).strip()
            lines.append(f"! Port[{i + 1}] = {safe[:96]}")
    if v2:
        lines.append("[Version] 2.0")
    lines.append(f"# Hz S RI R {reference[0]:.17g}")
    if v2:
        lines.append(f"[Number of Ports] {n}")
        if n == 2:
            lines.append("[Two-Port Data Order] 21_12")
        lines.append(f"[Number of Frequencies] {len(network.frequency)}")
        lines.append("[Reference] " + " ".join(f"{r:.17g}" for r in reference))
        lines.append("[Matrix Format] Full")
        if network.order:
            lines.append("[Mixed-Mode Order] " + " ".join(network.order))
        lines.append("[Network Data]")
    for f, m in zip(network.frequency, network.s, strict=True):
        prefix = f"{f:.17g} "
        rows = m if n != 2 else [m.T.ravel()]
        for row in rows:
            for i in range(0, len(row), 4):
                lines.append(prefix + " ".join(f"{v.real:.17g} {v.imag:.17g}" for v in row[i : i + 4]))
                prefix = "  "
    if v2:
        lines.append("[End]")
    return ("\n".join(lines) + "\n").encode("utf-8")
