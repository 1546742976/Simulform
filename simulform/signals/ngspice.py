"""Batch-only ngspice bridge. Commands come solely from the validated circuit compiler."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from ..board import DesignError

MAX_RAW = 160 * 1024 * 1024


def find_engine():
    """Use an administrator/user-configured executable or a fixed distribution location."""
    override = os.environ.get("SIMULFORM_NGSPICE")
    if override:
        p = Path(override)
        if not p.is_absolute() or not p.is_file():
            raise DesignError("请把 SIMULFORM_NGSPICE 设为 ngspice 可执行文件的完整路径")
        return p
    if getattr(sys, "frozen", False):
        root = Path(sys.executable).resolve().parent
    elif os.environ.get("SIMULFORM_ROOT"):
        root = Path(os.environ["SIMULFORM_ROOT"])
    else:
        root = Path(__file__).resolve().parents[2]
    exe = "ngspice_con.exe" if os.name == "nt" else "ngspice"
    candidates = [root / "engines" / "ngspice" / "bin" / exe]
    if not getattr(sys, "frozen", False):
        candidates.append(root / ".work/upstream/ngspice/Spice64/bin" / exe)
    for file in candidates:
        if file.is_file():
            return file.resolve()
    system = shutil.which(exe)
    if system and Path(system).parent.resolve() != Path.cwd().resolve():
        return Path(system).resolve()
    raise DesignError(
        "未找到 ngspice。安装后在环境变量 SIMULFORM_NGSPICE 中设置完整路径，或使用含求解器的便携包。"
    )


def read_raw(file):
    file = Path(file)
    if not file.exists() or file.stat().st_size > MAX_RAW:
        raise DesignError("求解器没有生成结果，或波形超出 160 MB")
    with file.open("rb") as stream:
        header = {}
        while stream.tell() < 65536:
            line = stream.readline(4096).decode("ascii", "replace").strip()
            if line == "Variables:":
                break
            if ":" not in line:
                raise DesignError("原始结果缺少变量表")
            name, val = line.split(":", 1)
            header[name] = val.strip()
        try:
            count = int(header["No. Variables"])
            size = int(header["No. Points"])
        except (KeyError, ValueError) as ex:
            raise DesignError("原始结果采样数无效") from ex
        # A 64-port fixture can record V+, V- and I per port plus 8 local
        # voltage/current pairs. The total RAW byte budget still applies.
        if not 1 <= count <= 224 or not 1 <= size <= 2000000 or header["Flags"] not in ("real", "complex"):
            raise DesignError("仿真数据规模或类型无效")
        variables = []
        for i in range(count):
            entry = stream.readline(8192).decode("ascii", "replace").split()
            if len(entry) < 3 or entry[0] != str(i):
                raise DesignError("无法读取变量表")
            variables.append(entry[1].lower())
        if stream.readline(100).strip() != b"Binary:":
            raise DesignError("需要 ngspice 二进制 RAW 格式")
        dtype = "<c16" if header["Flags"] == "complex" else "<f8"
        payload = stream.read()
    if len(payload) != np.dtype(dtype).itemsize * size * count:
        raise DesignError("求解器只写出了部分结果，请检查收敛记录")
    values = np.frombuffer(payload, dtype=dtype).reshape(size, count)
    vectors = {label: values[:, i] for i, label in enumerate(variables)}
    version = header.get("Command", "ngspice").split(",")[0]
    return vectors, version


def solve_encoded(encoded, *, cancel=None, timeout=45):
    engine = find_engine()
    with tempfile.TemporaryDirectory(prefix="simulform-spice-") as temp:
        folder = Path(temp)
        raw = folder / "result.raw"
        log = folder / "log.txt"
        (folder / "case.cir").write_text(encoded, encoding="ascii", newline="\n")
        (folder / "spinit").write_text(
            "* Simulform\nset num_threads=1\nset filetype=binary\n", encoding="ascii"
        )
        env = os.environ.copy()
        env.update(SPICE_SCRIPTS=temp, SPICE_USERINIT_DIR=temp, OMP_NUM_THREADS="1", LC_ALL="C")
        if os.name != "nt":
            # The desktop carries its own Qt and Python libraries. An external engine
            # must use its own ABI-compatible runtime.
            env.pop("LD_LIBRARY_PATH", None)
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            with (
                log.open("wb") as stream,
                subprocess.Popen(
                    [str(engine), "-n", "-b", "-r", "result.raw", "case.cir"],
                    cwd=folder,
                    stdin=subprocess.DEVNULL,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    env=env,
                    creationflags=flags,
                ) as proc,
            ):
                until = time.monotonic() + timeout
                while True:
                    try:
                        code = proc.wait(0.04)
                        break
                    except subprocess.TimeoutExpired:
                        reason = None
                        if cancel and cancel():
                            reason = "已取消波形计算"
                        elif time.monotonic() > until:
                            reason = "电路仿真超时，请缩短分析区间或简化模型"
                        elif (
                            raw.exists() and raw.stat().st_size > MAX_RAW
                        ) or log.stat().st_size > 8_000_000:
                            reason = "采样数据过多，请缩短仿真时长"
                        if reason:
                            proc.kill()
                            proc.wait()
                            raise DesignError(reason)
        except OSError as e:
            raise DesignError(f"无法启动 ngspice，检查程序和动态库 ({e})") from e
        text = log.read_text(encoding="utf8", errors="replace")
        failures = re.findall(
            r"^.*(?:error:|singular matrix|fatal|simulation.*aborted|time.?step too small|no such vector|doAnalyses:).*$",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        if code or not raw.exists() or failures:
            detail = "\n".join(failures[:4]) or text[-650:]
            raise DesignError("ngspice 求解失败，请检查参考地、浮空节点与器件模型\n" + detail)
        warnings = [s.strip() for s in text.splitlines() if "warning" in s.lower()]
        values, version = read_raw(raw)
        return values, version, warnings[:12]
