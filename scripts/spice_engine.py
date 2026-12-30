"""Source bundle and reproducible build inputs for the optional batch executable."""

from __future__ import annotations

import argparse
import hashlib
import tarfile
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
UP = ROOT / ".work/upstream"
ARCHIVE = UP / "ngspice-47.tar.gz"
SRC = UP / "ngspice-47"
URL = "https://downloads.sourceforge.net/project/ngspice/ng-spice-rework/47/ngspice-47.tar.gz"
SHA = "894e649651f1838a14095e5a5439e7d3aa63e87ede14d283173fda4fcdef675f"


def checked():
    if not ARCHIVE.is_file() or hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() != SHA:
        raise ValueError("缺少匹配的 ngspice 47 源码归档，请运行 python -m scripts.spice_engine --prepare")


def prepare():
    UP.mkdir(exist_ok=True, parents=True)
    if not ARCHIVE.exists():
        with urlopen(URL, timeout=120) as response:
            data = response.read(100_000_000)
        if hashlib.sha256(data).hexdigest() != SHA:
            raise ValueError("ngspice 源码包哈希不符合锁定版本")
        ARCHIVE.write_bytes(data)
    checked()
    if not SRC.exists():
        with tarfile.open(ARCHIVE, "r:gz") as tar:
            for item in tar:
                if not item.name.startswith("ngspice-47/") and item.name != "ngspice-47":
                    raise ValueError("未知 ngspice 解压目录")
                if not (item.isfile() or item.isdir()):
                    continue
                if item.name.startswith("ngspice-47/examples/utf-8/"):
                    continue
                tar.extract(item, path=UP, filter="data")
    # Version 47 references an XSPICE-only enum in the non-XSPICE switch.
    # Remove only the unreachable warning arm, as documented in the source patch.
    path = SRC / "src/spicelib/analysis/cktsopt.c"
    text = path.read_bytes()
    bad = b"#else\n    case OPT_ENH_RSHUNT:"
    if bad in text:
        i = text.index(bad)
        path.write_bytes(text[:i] + text[text.index(b"#endif", i) :])
    print(SRC)


def files(windows):
    checked()
    if windows:
        driver = SRC / "sf-min/src/ngspice.exe"
        name = "ngspice_con.exe"
        signature = b"MZ"
    else:
        driver = ROOT / ".work/linux/spice47/ngspice"
        name = "ngspice"
        signature = b"\x7fELF"
    if not driver.is_file() or not driver.read_bytes().startswith(signature):
        raise ValueError(f"请先按 docs/development.md 生成 {driver}")
    yield driver, "engines/ngspice/bin/" + name
    for path in (SRC / "COPYING", SRC / "AUTHORS", SRC / "README"):
        yield path, "engines/ngspice/docs/" + path.name
    yield ROOT / "packaging/ngspice-47-minimal.patch", "engines/ngspice/source/ngspice-47-minimal.patch"
    yield ROOT / "packaging/ngspice-47-minimal.patch", "packaging/ngspice-47-minimal.patch"
    yield ARCHIVE, "engines/ngspice/source/" + ARCHIVE.name


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--prepare", action="store_true")
    if p.parse_args().prepare:
        prepare()
    else:
        checked()
