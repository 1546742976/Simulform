"""Rebuild Simulform's bare-metal feedback test images with Zig 0.14.1."""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples/firmware"
TARGETS = {
    "stm32f407": ("thumb-freestanding-eabi", "cortex_m4", 0x08000000),
    "esp32c3": ("riscv32-freestanding", "generic_rv32", 0x40380000),
    "fe310": ("riscv32-freestanding", "generic_rv32", 0x20400000),
}


def build(executable, check=False):
    cache = ROOT / ".work/zigcache"
    env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(cache), ZIG_LOCAL_CACHE_DIR=str(cache / "local"))
    ver = subprocess.check_output([executable, "version"], env=env, text=True).strip()
    if ver != "0.14.1":
        raise RuntimeError("Please use Zig 0.14.1 for reproducible examples")
    with tempfile.TemporaryDirectory() as folder:
        for name, (triple, cpu, address) in TARGETS.items():
            link = Path(folder) / "tiny.ld"
            image = Path(folder) / (name + ".elf")
            link.write_text(
                (EXAMPLES / "tiny.ld").read_text("ascii").replace("BASE_ADDRESS", hex(address)),
                encoding="ascii",
            )
            args = [
                executable,
                "cc",
                "-target",
                triple,
                "-mcpu=" + cpu,
                "-Os",
                "-g0",
                "-fno-sanitize=all",
                "-nostdlib",
                "-T",
                link,
                EXAMPLES / (name + ".S"),
                "-o",
                image,
            ]
            subprocess.run(args, env=env, check=True)
            data = image.read_bytes()
            if not data.startswith(b"\x7fELF") or not int.from_bytes(data[24:28], "little"):
                raise RuntimeError("Missing ELF entry point for " + name)
            dest = EXAMPLES / image.name
            if check:
                if dest.read_bytes() != data:
                    raise RuntimeError("Image has changed: " + name)
            else:
                dest.write_bytes(data)
            print(name, hashlib.sha256(data).hexdigest())


def build_xtensa(folder, check):
    with tempfile.TemporaryDirectory() as td:
        binary = Path(td) / "esp32.elf"
        suffix = ".exe" if os.name == "nt" else ""
        argv = [
            folder / ("xtensa-esp32-elf-gcc" + suffix),
            "-nostdlib",
            "-fno-pie",
            "-mtext-section-literals",
            "-mabi=call0",
            "-Wl,--defsym,BASE_ADDRESS=0x40080000",
            "-Wl,-T,examples/firmware/tiny.ld",
            "examples/firmware/esp32.S",
            "-o",
            binary,
        ]
        subprocess.run(argv, check=True, cwd=ROOT)
        subprocess.run([folder / ("xtensa-esp32-elf-strip" + suffix), "-s", binary], check=True, cwd=ROOT)
        data = binary.read_bytes()
        dest = EXAMPLES / "esp32.elf"
        if check:
            if dest.read_bytes() != data:
                raise RuntimeError("Image has changed: esp32")
        else:
            dest.write_bytes(data)
        print("esp32", hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--zig", default="zig")
    cli.add_argument("--check", action="store_true")
    cli.add_argument("--xtensa-bin", type=Path, help="Optional path to Espressif's bin directory")
    options = cli.parse_args()
    build(options.zig, options.check)
    if options.xtensa_bin:
        build_xtensa(options.xtensa_bin.resolve(), options.check)
