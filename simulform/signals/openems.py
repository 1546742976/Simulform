"""Bridge to an opt-in, separate openEMS 0.37 Python installation."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np

from ..board import DesignError
from .schema import check_abort

PARAMS = (
    "length",
    "width",
    "height",
    "board_x",
    "board_y",
    "er",
    "tan_delta",
    "ref_freq",
    "z0",
    "feed",
    "start",
    "stop",
    "points",
    "observe",
    "hz",
    "angles",
    "mesh",
    "layers",
    "boundary",
    "decay",
)


def interpreter():
    binary = os.environ.get("SIMULFORM_OPENEMS_PYTHON", "")
    exe = Path(binary)
    # Do not resolve symlinks. A venv executable on Linux is normally a link.
    if not binary or not exe.is_absolute() or not exe.is_file():
        raise DesignError(
            "请将 SIMULFORM_OPENEMS_PYTHON 设置为安装了 openEMS 0.37.0 的 Python 完整路径，"
            "重启程序后再试。也可改选内置双缝估算。详见 docs/antenna.md。"
        )
    if exe.suffix.lower() in {".bat", ".cmd"}:
        raise DesignError("请直接指定 Python 解释器，不要选择批处理文件")
    return exe


def _run(exe, cwd, cancel):
    driver = Path(__file__).with_name("openems_worker.py").resolve()
    if not driver.is_file():
        raise DesignError("缺少 openEMS 接口脚本，请检查安装目录")
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        not in {
            "PYTHONPATH",
            "PYTHONHOME",
            "PYTHONSTARTUP",
            "VIRTUAL_ENV",
            "QT_PLUGIN_PATH",
            "QT_QPA_PLATFORM_PLUGIN_PATH",
        }
    }
    if env.get("SIMULFORM_ROOT") and env.get("LD_LIBRARY_PATH"):
        own = Path(env["SIMULFORM_ROOT"]) / "runtime/lib"
        env["LD_LIBRARY_PATH"] = ":".join(
            p for p in env["LD_LIBRARY_PATH"].split(":") if p and Path(p) != own
        )
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="2", MPLBACKEND="Agg", MPLCONFIGDIR=str(cwd))
    log = cwd / "openems.log"
    start = last = time.monotonic()
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        with log.open("wb") as stream:
            process = subprocess.Popen(
                [exe, "-I", "-X", "utf8", driver],
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=stream,
                env=env,
                creationflags=flags,
            )
    except OSError as exc:
        raise DesignError(f"无法启动 openEMS 的 Python 环境。{exc}") from exc
    try:
        while process.poll() is None:
            check_abort(cancel)
            now = time.monotonic()
            if now - start > 1800 or log.stat().st_size > 5_000_000:
                raise DesignError("场求解超过 30 分钟或日志超限，请先降低网格密度")
            if now - last > 2:
                last = now
                usage = sum(p.stat().st_size for p in (cwd / "field").glob("*.h5") if p.is_file())
                if usage > 1_500_000_000 or shutil.disk_usage(cwd).free < 300_000_000:
                    raise DesignError("场数据超过 1.5 GB 或临时目录空间不足，建议减小网格")
            try:
                process.wait(0.10)
            except subprocess.TimeoutExpired:
                pass
    finally:
        if process.poll() is None:
            # Windows venv redirectors may launch the actual interpreter as a
            # child. Terminate only this job's private tree on cancellation.
            if os.name == "nt":
                tool = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/taskkill.exe"
                if tool.is_file():
                    subprocess.run(
                        [tool, "/T", "/F", "/PID", str(process.pid)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                        creationflags=flags,
                    )
            if process.poll() is None:
                process.kill()
        process.wait()
    check_abort(cancel)
    if process.returncode:
        tail = log.read_text("utf8", errors="replace").strip()[-600:]
        raise DesignError(
            f"openEMS 未完成场求解，请核对独立环境和参数。退出码 {process.returncode}\n{tail}"
        )


def check_result(data, p):
    try:
        if not isinstance(data, dict) or data["engine"] != "openEMS 0.37.0 / CSXCAD 0.7.0":
            raise ValueError
        for key, size in (
            ("e", p["angles"] + 1),
            ("h", p["angles"] + 1),
            ("s11_re", p["points"]),
            ("s11_im", p["points"]),
        ):
            a = np.asarray(data[key], float)
            if a.shape != (size,) or not np.isfinite(a).all():
                raise ValueError
            if key in ("e", "h") and (a.min() < 0 or a.max() > 1.000001 or not np.isclose(a[0], a[-1])):
                raise ValueError
        if not math.isclose(max(max(data["e"]), max(data["h"])), 1.0, rel_tol=1e-6):
            raise ValueError
        if not 0 < data["efficiency"] < 2 or not 0.5 < data["peak_directivity"] < 1e6:
            raise ValueError
        if type(data["index"]) is not int or not 0 <= data["index"] < p["points"]:
            raise ValueError
        g = np.asarray(data["s11_re"]) + 1j * np.asarray(data["s11_im"])
        f = np.linspace(p["start"], p["stop"], p["points"])
        index = int(np.argmin(abs(g)) if p["observe"] == "best" else np.argmin(abs(f - p["hz"])))
        if data["index"] != index:
            raise ValueError
        field = data["field"]
        lower, upper = field["excitation_hz"]
        if not 0 < lower <= p["start"] * (1 + 1e-12) or upper < p["stop"] * (1 - 1e-12):
            raise ValueError
        if (
            not 0 < field["steps"] < field["max_steps"] <= 60_000
            or not 0 < field["timestep_s"] < 1
            or not field["exact_endcriteria"]
            or not math.isclose(field["criterion"], 10 ** (-p["decay"] / 10))
        ):
            raise ValueError
        if (
            len(field["grid"]) != 3
            or math.prod(field["grid"]) != field["points"]
            or field["points"] > 1_500_000
            or not all(type(n) is int and n > 0 for n in field["grid"])
        ):
            raise ValueError
        if (
            not field["kappa_s_m"] >= 0
            or not field["smallest_cell_mm"] > 0
            or not field["relative_prad"] > 0
            or not field["relative_pacc"] > 0
            or not field["relative_pinc"] > 0
            or not math.isclose(field["reflected_peak"], float(abs(g).max()))
            or not math.isclose(field["relative_prad"] / field["relative_pacc"], data["efficiency"])
            or not math.isclose(
                field["relative_pacc"] / field["relative_pinc"],
                1 - abs(g[index]) ** 2,
                rel_tol=1e-6,
                abs_tol=1e-9,
            )
        ):
            raise ValueError
        json.dumps(data, allow_nan=False)
    except (KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
        raise DesignError("openEMS 返回的远场、时钟或端口数据不完整") from exc
    return data


def simulate(p, cancel=None):
    check_abort(cancel)
    exe = interpreter()
    settings = {k: p[k] for k in PARAMS}
    with tempfile.TemporaryDirectory(prefix="simulform-em-") as tmp:
        wd = Path(tmp)
        if shutil.disk_usage(wd).free < 600_000_000:
            raise DesignError("场求解需要临时目录至少有 600 MB 可用空间")
        (wd / "input.json").write_text(json.dumps(settings, allow_nan=False), encoding="ascii")
        _run(exe, wd, cancel)
        path = wd / "solution.json"
        if not path.is_file() or path.stat().st_size > 1_000_000:
            raise DesignError("openEMS 没有生成有效的端口和远场结果")
        try:
            result = json.loads(path.read_text("ascii"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DesignError("openEMS 输出格式有误，请检查独立环境") from exc
        return check_result(result, settings)
