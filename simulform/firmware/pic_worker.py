"""Headless worker for the PICSimLab 0.9.3 QEMU ABI. The library owns its process."""

from __future__ import annotations

import ctypes as ct
import hashlib
import json
import os
from pathlib import Path

from .plant import RCNode

# Official win64 ZIP and Ubuntu 22.04.5 LTS x86-64 Debian package.
LIBS = {
    "libqemu-riscv32.dll": "bcf22a89245e07086444c26c958be5291018530c64767a4d45138b565d6bebea",
    "libqemu-xtensa.dll": "276d656d22e50c17ff0ec9bb88701e46b87e916f7b2fb4094f724a7b56db5b1e",
    "libqemu-riscv32.so": "3b551318cf8adc7af85ae474af27729496c4740263913884e2f0c8f963e756fa",
    "libqemu-xtensa.so": "7093c53f5a2be82e6b0a4b6488c923a4982e09b7ac3ab412bee575ffe4ba9e1d",
}
U8, U16, U32, INT, VOID = ct.c_uint8, ct.c_uint16, ct.c_uint32, ct.c_int, ct.c_void_p
Pin = ct.CFUNCTYPE(None, INT, INT)
TimerCallback = ct.CFUNCTYPE(None, VOID)
Clock = 1  # QEMU_CLOCK_VIRTUAL
TRANSLATION_CACHE_MIB = 16


class Timer(ct.Structure):
    _fields_ = [
        ("deadline", ct.c_int64),
        ("list", VOID),
        ("callback", TimerCallback),
        ("context", VOID),
        ("next", VOID),
        ("flags", INT),
        ("scale", INT),
    ]


class Callbacks(ct.Structure):
    _fields_ = [
        ("write", Pin),
        ("direction", Pin),
        ("i2c", ct.CFUNCTYPE(INT, U8, U8, U16)),
        ("spi", ct.CFUNCTYPE(U8, U8, U16)),
        ("uart", ct.CFUNCTYPE(None, U8, U8)),
        ("map", ct.POINTER(ct.c_short)),
        ("rmt", ct.CFUNCTYPE(None, U8, U32, U32)),
    ]


def library_name(c3):
    return ("libqemu-riscv32" if c3 else "libqemu-xtensa") + (".dll" if os.name == "nt" else ".so")


def load(folder, c3):
    path = folder / library_name(c3)
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != LIBS[path.name]:
            raise ValueError("PICSimLab QEMU 与通过验证的 0.9.3 库不匹配")
    if os.name == "nt":
        with os.add_dll_directory(str(folder.parent.parent)):
            return ct.CDLL(str(path))
    return ct.CDLL(str(path))


def main():
    folder = Path(os.environ["SIMULFORM_QEMU_DIR"]).resolve()
    data = json.loads(Path("pins.json").read_text("ascii"))
    c3 = data["part"] == "esp32c3"
    if data["part"] not in ("esp32c3", "esp32"):
        raise ValueError("未知 ESP 芯片")
    node = RCNode(data["tau"], data["low"], data["high"], data["connected"])
    end, step = data["end"], data["step"]
    if not 10 <= step < end <= 100000000 or end > 50000 * step:
        raise ValueError("无效同步间隔")
    driver, ack = (18, 19) if c3 else (2, 18)
    lib = load(folder, c3)

    def api(name, result, *params):
        fn = getattr(lib, name)
        fn.restype = result
        fn.argtypes = params
        return fn

    clock = api("qemu_clock_get_ns", ct.c_int64, INT)
    schedule = api("timer_mod_ns", None, ct.POINTER(Timer), ct.c_int64)
    stop = api("qemu_system_shutdown_request", None, INT)
    gpio = api("qemu_picsimlab_set_pin", None, INT, INT)
    register = api("qemu_picsimlab_register_callbacks", None, ct.POINTER(Callbacks))
    init = api("qemu_init", None, INT, ct.POINTER(ct.c_char_p), VOID)
    timer_init = api("timer_init_full", None, ct.POINTER(Timer), VOID, INT, INT, INT, TimerCallback, VOID)
    run = api("qemu_main_loop", None)
    cleanup = api("qemu_cleanup", None)
    timer = Timer()
    fault = []
    count = 0
    writes = 0
    deadline = step
    clock_slip = 0
    overrun = 0

    def failed(e):
        fault.append(str(e))
        stop(3)

    def transition(pin, value):
        nonlocal writes
        try:
            t = clock(Clock)
            if t > end or pin - 1 not in (driver, ack):
                return
            writes += 1
            if pin - 1 == driver:
                node.drive(t, bool(value), node.response)
            else:
                node.drive(t, node.gate, bool(value))
        except Exception as exc:  # noqa: BLE001 - never let Python unwind through a C callback
            failed(exc)

    @TimerCallback
    def tick(_):
        nonlocal count, deadline, clock_slip, overrun
        try:
            now = clock(Clock)
            clock_slip = max(clock_slip, now - deadline)
            if now >= end:
                node.advance(end)
                overrun = now - end
                stop(3)
                return
            level = node.sample(now)
            if level is not None:
                count += 1
                gpio(5, int(level))  # 1-based board mapping, GPIO4
            deadline = min(end, (now // step + 1) * step)
            schedule(ct.byref(timer), deadline)
        except Exception as exc:  # noqa: BLE001
            failed(exc)

    # The guest has no host network, console, monitor, disk or passthrough.
    # A contiguous IRAM-only ELF is rebuilt by the parent.
    size = 22 if c3 else 40
    pins = (ct.c_short * (size + 1))(size, *range(size))

    def noop(*args):
        return 0

    callbacks = Callbacks()
    for field, typ in callbacks._fields_:
        if field == "map":
            callbacks.map = pins
        else:
            setattr(callbacks, field, typ(transition if field == "write" else noop))
    register(ct.byref(callbacks))
    args = [
        "qemu-system-riscv32" if c3 else "qemu-system-xtensa",
        "-M",
        "esp32c3-picsimlab" if c3 else "esp32-picsimlab",
        "-L",
        str(folder / "fw"),
        "-display",
        "none",
        "-monitor",
        "none",
        "-serial",
        "none",
        # Only the bounded instruction RAM image executes here. Leaving QEMU
        # to size a translation buffer from host RAM can reserve 1 GiB per job.
        "-accel",
        f"tcg,tb-size={TRANSLATION_CACHE_MIB}",
        "-icount",
        "shift=3,align=off,sleep=off",
        "-nic",
        "none",
        "-kernel",
        "program.elf",
    ]
    argv = (ct.c_char_p * (len(args) + 1))(*(x.encode("utf8") for x in args), None)
    init(len(args), argv, None)
    timer_init(ct.byref(timer), None, Clock, 1, 0, tick, None)
    schedule(ct.byref(timer), step)
    run()
    cleanup()
    if fault or node.t != end:
        raise ValueError("ESP32 引脚同步失败 " + str(fault[:1]))
    with Path("timeline.txt").open("w", encoding="ascii") as f:
        f.writelines(f"{t:.9f} {kind} {level}\n" for t, kind, level in node.log)
        f.write(f"done {end} {count} {writes}\n")
    Path("clock.json").write_text(
        json.dumps(dict(slip_ns=clock_slip, stop_lag_ns=overrun, tb_size_mib=TRANSLATION_CACHE_MIB)),
        encoding="ascii",
    )
    return 0
