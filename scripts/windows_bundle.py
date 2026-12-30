"""Stage documentation and license notices, then archive a clean PyInstaller build."""

from __future__ import annotations

import argparse
import shutil
import sys
import zipfile
from importlib.metadata import distribution
from pathlib import Path

from simulform import __version__

from .pic_runtime import prepare
from .spice_engine import files

ROOT = Path(__file__).resolve().parents[1]


def make(folder, target):
    if not all((folder / x).is_file() for x in ("Simulform.exe", "Simulform-cli.exe")):
        raise FileNotFoundError("Missing PyInstaller output")
    prepare(folder)
    for f in ("README.md", "LICENSE", "THIRD_PARTY.md", "requirements.lock"):
        shutil.copyfile(ROOT / f, folder / f)
    for f in ("examples", "docs", "packaging/notices"):
        shutil.copytree(ROOT / f, folder / f, dirs_exist_ok=True)
    for src, name in files(True):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, path)
    dest = folder / "packaging/notices"
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", dest / "CPython.txt")
    for package in (
        "numpy",
        "scipy",
        "olefile",
        "shapely",
        "PySide6-Essentials",
        "shiboken6",
        "pyinstaller",
    ):
        dist = distribution(package)
        for f in dist.files or []:
            path = Path(f)
            if not path.parts[0].endswith(".dist-info"):
                continue
            if (
                path.name != "METADATA"
                and "licenses" not in path.parts
                and not path.name.lower().startswith(("license", "copying", "notice"))
            ):
                continue
            dst = dest / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist.locate_file(f), dst)
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=4) as z:
        for p in sorted(folder.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                z.write(p, p.relative_to(folder.parent).as_posix())
    with zipfile.ZipFile(target) as z:
        corrupt = z.testzip()
        if corrupt:
            raise RuntimeError("Corrupt file " + corrupt)
    print(target, target.stat().st_size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / f"dist/Simulform-{__version__}-windows-x64.zip")
    args = parser.parse_args()
    make(args.folder, args.out)
