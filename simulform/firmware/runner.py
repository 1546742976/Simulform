"""Launch only the configured engine, with bounded output, time and cancellation."""

from __future__ import annotations

import os
import subprocess
import time

from ..board import DesignError
from ..signals.schema import check_abort


def run_worker(argv, folder, cancel, timeout=60, extra_env=None):
    check_abort(cancel)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in ("LD_LIBRARY_PATH", "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP")
    }
    env.update(extra_env or {})
    log = folder / "stdout.txt"
    start = time.monotonic()
    with log.open("wb") as out:
        try:
            p = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=out,
                cwd=folder,
                env=env,
                creationflags=flags,
            )
        except OSError as e:
            raise DesignError(f"无法启动固件模拟器，检查安装位置和系统库。{e}") from e
        try:
            while True:
                check_abort(cancel)
                finished = p.poll() is not None
                # Include a final burst of output just before the process exited.
                if os.fstat(out.fileno()).st_size > 8_000_000:
                    raise DesignError("固件模拟器日志超过 8 MB，请检查平台配置和固件是否反复报错或打印")
                if finished:
                    break
                remaining = timeout - (time.monotonic() - start)
                if remaining <= 0:
                    raise DesignError(
                        f"固件联调超时（上限 {timeout:g} 秒，含模拟器启动）。"
                        "请降低系统负载后重试，或缩短仿真时长。"
                    )
                try:
                    p.wait(min(0.06, remaining))
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if p.poll() is None:
                p.kill()
            p.wait()
    with log.open("rb") as src:
        src.seek(max(0, log.stat().st_size - 1500))
        tail = src.read().decode("utf8", "replace")
    if p.returncode:
        raise DesignError(f"固件模拟器异常退出 ({p.returncode})\n" + tail[-400:])
    return tail
