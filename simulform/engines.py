"""Local component inventory and functional smoke tests. No downloads or user designs."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .board import DesignError
from .firmware.picsimlab import locate
from .firmware.renode import find_renode
from .signals.ngspice import find_engine
from .signals.openems import interpreter


@dataclass(frozen=True)
class Component:
    title: str
    purpose: str
    finder: Callable[[], Path] | None = None
    optional: bool = False

    def location(self):
        """Only check for files. Never start external programs during discovery."""
        if self.finder is None:
            return True, "随 Simulform 提供"
        try:
            return True, str(self.finder())
        except (ValueError, OSError) as exc:
            return False, str(exc)


def pic_directory():
    folder = locate(False)
    if locate(True) != folder:
        raise DesignError("ESP32 和 ESP32-C3 需要同一份 PICSimLab 的 QEMU 库")
    return folder


COMPONENTS = {
    "board": Component("板级供电", "电源、回流、铜损和温升"),
    "spice": Component("ngspice", "电路、电机驱动、采样和总线", find_engine),
    "signals": Component("高速与射频", "眼图、网络参数和天线估算"),
    "local": Component("固件演示", "四种内置内核与双芯片闭环"),
    "renode": Component("Renode", "STM32F407、FE310", find_renode, True),
    "picsimlab": Component("PICSimLab", "ESP32、ESP32-C3", pic_directory, True),
    "openems": Component("openEMS", "矩形贴片三维场求解", interpreter, True),
}


def check(key, cancel=None):
    """Compare actual solver output to known controls, independent of GUI state."""
    from .signals.lab import recipe, run_lab
    from .signals.schema import check_abort

    check_abort(cancel)

    def run(name, **overrides):
        check_abort(cancel)
        data = recipe(name)
        if overrides:
            data["config"]["params"].update(overrides)
        return run_lab(data, cancel=cancel)

    if key == "board":
        from .dc import simulate
        from .demo import reference_board, reference_case

        r = simulate(reference_board(), reference_case(2.0))
        drop = 1000 * (5 - r.loads[0].voltage_v)
        copper = r.copper_w * 1000
        if abs(drop - 40) > 0.001 or abs(copper - 80) > 0.16:
            raise DesignError(f"双线基准不符，测得 {drop:.6g} mV 和 {copper:.6g} mW")
        return f"双线基准 2 A　·　压降 {drop:.2f} mV　·　铜损 {copper:.2f} mW"
    if key == "spice":
        r = run("divider")
        v = r.stats()["V(OUT)"]["value"]
        if abs(v - 2.5) > 1e-6:
            raise DesignError(f"等阻分压应为 2.5 V，得到 {v:g} V")
        return f"{r.info['engine']}　·　等阻分压 {v:.3f} V"
    if key == "signals":
        eye = run("pcie").info["measurements"]
        loss = run("touchstone").info["measurements"]["insertion_loss_db"]
        d = run("dipole").info["measurements"]["directivity_dbi"]
        if eye["sample_errors"] or abs(loss - 3.0103) > 0.001 or abs(d - 2.15088) > 0.001:
            raise DesignError("眼图、三阶低通或半波振子的结果偏离基准")
        return f"误码 0　·　1 GHz 插损 {loss:.3f} dB　·　指向性 {d:.3f} dBi"
    if key == "openems":
        c = run("patch", solver="openems")
        m = c.info["measurements"]
        f = m["min_s11_hz"] / 1e9
        d = m["directivity_dbi"]
        if not 2.3 < f < 2.6 or not 5 < d < 8 or len(c.info["port"]["frequency_hz"]) != 401:
            raise DesignError("贴片天线返回数据超出自检范围，请核对求解器安装")
        return f"401 个频点　·　最低反射 {f:.3f} GHz　·　指向性 {d:.3f} dBi"
    if key not in ("local", "renode", "picsimlab"):
        raise DesignError("未知组件")
    chips = []
    if key in ("local", "renode"):
        chips.extend(["stm32f407", "fe310"])
    if key in ("local", "picsimlab"):
        chips.extend(["esp32", "esp32c3"])
    first = None
    for chip in chips:
        result = run(chip, backend=key)
        charge = result.info["measurements"]["charge_s"]
        if (
            not all(result.info["checks"].values())
            or charge is None
            or abs(charge * 1e6 - 69.314718) > 0.01
        ):
            raise DesignError(chip + " 输入反馈未通过，请检查模拟器的启动记录")
        if first is None:
            first = charge
    if key == "local" and not all(run("pair").info["checks"].values()):
        raise DesignError("双芯片交叉反馈未通过")
    dual = "，含双芯片互测" if key == "local" else ""
    return f"{len(chips)} 款芯片闭环{dual}　·　首次充电 {first * 1e6:.2f} µs"


def diagnose(selection):
    """Exit nonzero on a required failure. Optional absent backends are reported."""
    passed = True
    info = {}
    for key, item in COMPONENTS.items():
        if selection not in ("list", "all", "core", key) or selection == "core" and item.optional:
            continue
        found, detail = item.location()
        row = info[key] = {"available": found, "optional": item.optional, "detail": detail}
        if selection == "list":
            continue
        if not found and item.optional and selection == "all":
            row["skipped"] = True
            continue
        try:
            if not found:
                raise DesignError(detail)
            row["result"] = check(key)
            row["passed"] = True
        except Exception as exc:  # noqa: BLE001 - return other component results on failure
            row.update(passed=False, error=str(exc))
            passed = False
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if passed and info else 1
