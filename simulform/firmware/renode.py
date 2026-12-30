"""Run Renode 1.17.1 offline. Only trusted local controls become monitor commands."""

from __future__ import annotations

import math
import os
import shutil
import sys
import tempfile
from pathlib import Path

from ..board import DesignError
from .images import FE, STM, sha
from .runner import run_worker

PLATFORMS = {
    STM: ("stm32f4", "a78bb20f3e594fffa9aec25d2ee85a7b165e8a381c603303ee237e7ce67d1194"),
    FE: ("sifive-fe310", "045403d4025dcf5102fce4aa8ba65b2861402ac88880a364423fbc37b03a57f0"),
}


def root_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(os.getenv("SIMULFORM_ROOT") or Path(__file__).resolve().parents[2])


def find_renode():
    override = os.getenv("SIMULFORM_RENODE")
    exe = "renode.exe" if os.name == "nt" else "renode"
    root = root_dir()
    if override:
        if not Path(override).is_absolute() or not Path(override).is_file():
            raise DesignError("SIMULFORM_RENODE 必须指向已安装的 Renode 可执行文件")
        return Path(override).resolve()
    candidates = [root / "engines" / "renode" / exe, root / "engines" / "renode_1.17.1-portable" / exe]
    if not getattr(sys, "frozen", False) and not os.environ.get("SIMULFORM_ROOT"):
        candidates.append(root / ".work/firmware/renode_1.17.1-portable" / exe)
    path = shutil.which(exe)
    if path and Path(path).parent.resolve() != Path.cwd().resolve():
        candidates.append(Path(path))
    for p in candidates:
        if p.is_file():
            return p.resolve()
    raise DesignError(
        "请将 Renode 1.17.1 便携版解压至 engines，或配置 SIMULFORM_RENODE。也可选内置演示内核。"
    )


def description(exe, chip):
    name, expected = PLATFORMS[chip]
    path = exe.parent / "platforms/cpus" / (name + ".repl")
    if not path.is_file():
        raise DesignError("请使用带 platforms 目录的 Renode 1.17.1 便携版")
    source = path.read_text("utf8")
    if sha(source.encode()) != expected:
        raise DesignError("Renode 平台定义与验证版本不一致，请使用 1.17.1 便携版")
    # Discard the optional online register-name annotations. Keep all hardware.
    cleaned = "".join(l for l in source.splitlines(True) if "ApplySVD @https" not in l)
    if cleaned.rstrip().endswith("init:"):
        cleaned = cleaned[: cleaned.rfind("sysbus:")]
    return cleaned


def read_timeline(path, until, tail):
    if not path.is_file() or path.stat().st_size > 2_000_000:
        raise DesignError("外部模拟器未完成时间同步。\n" + tail[-500:])
    lines = path.read_text("ascii").splitlines()
    try:
        done, now, count, writes = lines.pop().split()
        if done != "done" or int(now) != until:
            raise ValueError
        log = []
        for line in lines:
            when, kind, value = line.split()
            t = float(when)
            if (
                not math.isfinite(t)
                or t < 0
                or t > until
                or (log and t < log[-1][0])
                or kind not in ("reset", "out", "in", "cross", "mark", "miss")
                or value not in ("0", "1")
            ):
                raise ValueError
            log.append((t, kind, int(value)))
        if not log or log[0] != (0, "reset", 0) or int(count) != sum(c == "in" for t, c, v in log):
            raise ValueError
        return log, dict(delivered=int(count), writes=int(writes))
    except (ValueError, IndexError) as e:
        raise DesignError("外部模拟器返回的事件或虚拟时钟不完整") from e


def simulate(chip, code, entry, node, until, step, cancel=None):
    exe = find_renode()
    repl = description(exe, chip)
    with tempfile.TemporaryDirectory(prefix="simulform-elf-") as work:
        wd = Path(work)
        (wd / "model.repl").write_text(repl, encoding="utf8")
        (wd / "app.bin").write_bytes(code)
        here = Path(__file__).parent
        params = (
            chip == STM,
            float(node.tau),
            float(node.low),
            float(node.high),
            bool(node.connected),
            int(until),
            int(step),
        )
        monitor = (
            (here / "plant.py").read_text("utf8")
            + "\nparameters = "
            + repr(params)
            + "\n"
            + (here / "monitor.ipy").read_text("utf8")
        )
        (wd / "sf.py").write_text(monitor, encoding="utf8")
        init = (
            f"sysbus.cpu VectorTableOffset {chip.flash:#x}" if chip == STM else f"sysbus.cpu PC {entry:#x}"
        )
        commands = f"""mach create "sform"
machine LoadPlatformDescription $ORIGIN/model.repl
sysbus LoadBinary $ORIGIN/app.bin {chip.flash:#x}
{init}
logLevel 3
include $ORIGIN/sf.py
simulform
quit
"""
        (wd / "case.resc").write_text(commands, encoding="ascii")
        # Renode resolves relative history paths inside its installation.
        # Keep the monitor's history private to this run, even on read-only hosts.
        config = wd / "offline.config"
        history = wd.resolve() / "monitor.history"
        config.write_text(f"[general]\nhistory-path = {history}\n", encoding="utf8")
        # Passing a positional script causes Renode to expand $CWD before
        # tokenization. Resolve the fixed filename in the worker's directory
        # instead, so spaces in the temporary path stay out of monitor syntax.
        tail = run_worker(
            [
                exe,
                "--config",
                config,
                "--disable-gui",
                "--plain",
                "--console",
                "--execute",
                "include @case.resc",
            ],
            wd,
            cancel,
            # A short check exceeded 160 s on a loaded Debian VM. Allow for
            # Renode's cold start within one deadline for the entire process.
            timeout=300,
            extra_env={"SIMULFORM_TRACE_PATH": str(wd / "timeline.txt")},
        )
        return read_timeline(wd / "timeline.txt", until, tail)
