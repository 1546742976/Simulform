"""Start the optional PICSimLab QEMU backend as a short-lived child."""

from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
from pathlib import Path

from ..board import DesignError
from .images import C3
from .pic_worker import library_name
from .renode import read_timeline, root_dir
from .runner import run_worker


def locate(c3):
    base = root_dir()
    explicit = os.environ.get("SIMULFORM_PICSIMLAB")
    if explicit and not Path(explicit).is_absolute():
        raise DesignError("SIMULFORM_PICSIMLAB 需要完整路径")
    roots = (
        [Path(explicit)]
        if explicit
        else [base / "engines/picsimlab_win64", base / "engines/picsimlab", Path("/usr/lib/picsimlab")]
    )
    if not explicit and not getattr(sys, "frozen", False) and not os.environ.get("SIMULFORM_ROOT"):
        roots.append(base / ".work/firmware/picsimlab_win64")
    for root in roots:
        for p in (root / "lib/qemu", root / "usr/lib/picsimlab/qemu", root / "qemu", root):
            if (p / library_name(c3)).is_file() and (p / "fw").is_dir():
                return p.resolve()
    raise DesignError("请配置 PICSimLab 0.9.3 安装位置 SIMULFORM_PICSIMLAB，或使用内置内核")


def clean_elf(chip, code, entry):
    # Pass only checked, executable IRAM data. The source filename and ELF
    # metadata are not given to the host library.
    header = struct.pack(
        "<16sHHIIIIIHHHHHH",
        b"\x7fELF\x01\x01\x01",
        2,
        chip.isa,
        1,
        entry,
        52,
        0,
        1 if chip == C3 else 0x300,
        52,
        32,
        1,
        0,
        0,
        0,
    )
    program = struct.pack("<8I", 1, 4096, chip.flash, chip.flash, len(code), len(code), 5, 4096)
    return (header + program).ljust(4096, b"\0") + code


def simulate(chip, code, entry, node, until, step, cancel=None):
    path = locate(chip == C3)
    with tempfile.TemporaryDirectory(prefix="simulform-esp-") as folder:
        wd = Path(folder)
        (wd / "program.elf").write_bytes(clean_elf(chip, code, entry))
        args = dict(
            part=chip.part,
            tau=node.tau,
            low=node.low,
            high=node.high,
            connected=node.connected,
            end=until,
            step=step,
        )
        (wd / "pins.json").write_text(json.dumps(args), encoding="ascii")
        env = {
            "SIMULFORM_QEMU_DIR": str(path),
            "SDL_VIDEODRIVER": "dummy",
            "SDL_AUDIODRIVER": "dummy",
            "QEMU_AUDIO_DRV": "none",
        }
        if getattr(sys, "frozen", False):
            runtime = Path(sys.executable).parent / "_internal" / "python.exe"
            if not runtime.is_file() or not (runtime.parent / "pic-runtime.zip").is_file():
                raise DesignError("缺少 ESP32 模拟器的独立运行环境，请重新解压完整的 Simulform 便携包")
            cmd = [runtime, "-I", "-S", "-B", "-X", "utf8", "-m", "sf_pic"]
        elif os.environ.get("SIMULFORM_ROOT") and (root_dir() / "simulform").is_file():
            cmd = [root_dir() / "simulform", "--pic-worker"]
        else:
            cmd = [sys.executable, "-X", "utf8", "-m", "simulform", "--pic-worker"]
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
        tail = run_worker(cmd, wd, cancel, timeout=100, extra_env=env)
        log, meta = read_timeline(wd / "timeline.txt", until, tail)
        meta.update(json.loads((wd / "clock.json").read_text("ascii")))
        return log, meta
