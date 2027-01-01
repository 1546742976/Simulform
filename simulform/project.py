"""Versioned workspaces referencing a read-only design and reproducible scenarios."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .board import Board, DesignError
from .demo import demo_board, demo_cases, reference_board, reference_case
from .importer import open_design
from .scenario import Load, Scenario, Source

SCHEMA = 1


def protect_inputs(sources, destinations):
    """Reject an export that would clobber one of its inputs, including aliases."""
    existing = [Path(p) for p in sources if p is not None and Path(p).is_file()]
    if not existing:
        return
    for target in destinations:
        if target.is_file():
            for source in existing:
                if source.samefile(target):
                    raise DesignError(f"导出会覆盖输入文件 {source.name}，请用 -o 选择其他目录")


def atomic_write(path, data):
    """Never truncate a good file on a failed or interrupted save."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    f = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".simulform-", delete=False)  # noqa: SIM115
    try:
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def write_json(path, obj):
    content = json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2)
    payload = (content + "\n").encode("utf8")
    if Path(path).suffix.lower() == ".sform" and len(payload) > 16 * 1024 * 1024:
        raise DesignError("工程配置超过 16 MB，请单独导出部分实验再保存。原工程已保留。")
    atomic_write(path, payload)


def is_return(net):
    return bool(re.fullmatch(r"(?:A|D|P|V|S|USB_)?GND\d*|GND[_-].*|VSS\d*|0V|0", net.upper()))


def rail_voltage(net):
    name = net.upper().strip().lstrip("+")
    if name in ("VBUS", "USB_5V", "5V_IN"):
        return 5.0
    m = re.fullmatch(r"(?:V)?(\d{1,2})(?:V|[.])(\d*)V?(?:_.*)?|V(\d{1,2})", name)
    if m:
        return float(m[3] or (m[1] + "." + (m[2] or "0")))
    return None


def suggest(board: Board):
    """Rank only candidates. Do not infer a current rating or silently add links."""
    if board.source is None and board.key == "demo":
        return demo_cases()
    if board.source is None and board.key == "reference":
        return [reference_case(q) for q in (0.0, 1.0, 2.0)]
    byref = defaultdict(lambda: defaultdict(list))
    refs = defaultdict(list)
    for p in board.pads:
        if p.ref and p.net and p.plated:
            if not byref[p.ref][p.net]:
                refs[p.net].append(p.ref)
            byref[p.ref][p.net].append(p)

    def role(ref):
        s = ref.upper()
        if s.startswith(("J", "P", "CN", "BT", "USB", "VIN", "X")):
            return 3
        if s.startswith(("U", "IC", "MCU", "Q")):
            return 2
        return 1

    best = None
    for ref, pads in byref.items():
        if role(ref) < 2:
            continue
        returns = [n for n in pads if is_return(n)]
        rails = {
            n
            for n in pads
            if rail_voltage(n) or re.match(r"^(VIN|VCC|VDD|VBAT|BAT\+|VOUT)", n, re.IGNORECASE)
        }
        for net in sorted(rails):
            for neg in returns:
                for target in refs[net]:
                    if target == ref or neg not in byref[target]:
                        continue
                    score = (
                        role(ref) * 20
                        + role(target) * 4
                        + int(bool(rail_voltage(net)))
                        + int(net == "VBUS") * 3
                    )
                    if best is None or score > best[0]:
                        best = (
                            score,
                            target,
                            net,
                            pads[net],
                            pads[neg],
                            byref[target][net],
                            byref[target][neg],
                        )
    if best is None:
        return [Scenario("工况 1", Source((), (), 5.0), [Load("负载 1", (), (), 0.0)])]
    _, target, net, pos, neg, other, grounds = best
    source = Source(tuple(p.ident for p in pos), tuple(p.ident for p in neg), rail_voltage(net) or 5.0)
    return [
        Scenario(
            "候选 · " + net,
            source,
            [Load(target, tuple(p.ident for p in other), tuple(p.ident for p in grounds), 0.0, "equal")],
        )
    ]


def read_cases(rows, board=None):
    """Shared JSON validation. Defer electrical checks to each independent solve."""
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise DesignError("请提供含 1 到 100 个工况的 JSON 列表")
    cases = []
    names = set()
    for index, row in enumerate(rows, 1):
        try:
            case = Scenario.from_dict(row)
            if case.name in names:
                raise DesignError(f"工况名称重复（{case.name}）")
            if board is not None:
                case.check_editor(board)
        except DesignError as exc:
            raise DesignError(f"第 {index} 个工况，{exc}") from exc
        names.add(case.name)
        cases.append(case)
    return cases


@dataclass
class Project:
    board: Board
    cases: list[Scenario]
    index: int = 0
    path: Path | None = None
    analysis: dict = field(default_factory=dict)

    @property
    def case(self):
        return self.cases[self.index]

    def data(self, base=None):
        path = self.board.source
        if path is not None and base:
            try:
                path = os.path.relpath(path, base)
            except ValueError:
                pass  # a project on a different Windows drive
        return dict(
            schema=SCHEMA,
            design=Path(path).as_posix() if path else None,
            board=self.board.key,
            fingerprint=self.board.fingerprint,
            selected=self.index,
            cases=[c.data() for c in self.cases],
            analysis=self.analysis,
        )

    def signature(self, idx):
        data = (self.board.fingerprint, self.board.key, self.cases[idx].data())
        return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode("utf8")).hexdigest()

    def save(self, path):
        dest = Path(path).resolve()
        if dest.suffix.lower() != ".sform" or dest == self.board.source:
            raise DesignError("请另存为独立的 .sform 工程")
        write_json(dest, self.data(dest.parent))
        self.path = dest

    @classmethod
    def create(cls, board=None):
        b = board or demo_board()
        return cls(b, suggest(b), 1 if b.source is None and b.key in ("demo", "reference") else 0)

    @classmethod
    def from_data(cls, d, base=None):
        try:
            if type(d["schema"]) is not int or d["schema"] != SCHEMA:
                raise DesignError("不支持此工程版本")
            if d.get("design"):
                src = Path(d["design"])
                if base and not src.is_absolute():
                    src = Path(base) / src
                board = open_design(src).read(d["board"])
            else:
                board = {"demo": demo_board, "reference": reference_board}[d["board"]]()
            if d["fingerprint"] != board.fingerprint:
                raise DesignError("原板图已变更，为防止测点错位，请重新打开设计并核对端子")
            cases = read_cases(d["cases"], board)
            if not isinstance(d.get("analysis", {}), dict):
                raise DesignError("分析工具配置应为对象")
            idx = d.get("selected", 0)
            if type(idx) is not int or not 0 <= idx < len(cases):
                raise DesignError("工程内工况编号无效")
            project = cls(board, cases, idx, analysis=d.get("analysis", {}))
            if "pad_signals" in project.analysis:
                from .signals.pad_setup import circuits

                circuits(project)
            return project
        except (KeyError, TypeError, IndexError, AttributeError, OverflowError) as e:
            raise DesignError(f"工程结构无效 ({e})") from e

    @classmethod
    def load(cls, path):
        path = Path(path).resolve()
        if path.stat().st_size > 16 * 1024 * 1024:
            raise DesignError("工程配置超过 16 MB")
        d = json.loads(path.read_text("utf-8-sig"))
        obj = cls.from_data(d, path.parent)
        obj.path = path
        return obj
