"""Build a relocatable x86-64 Linux archive. No Python or pip required on target."""

from __future__ import annotations

import argparse
import io
import tarfile
from pathlib import Path

from simulform import __version__

from .spice_engine import files

ROOT = Path(__file__).resolve().parents[1]
BASE = "Simulform"
SITE = "runtime/lib/python3.11/site-packages/"
PACKAGES = {"numpy", "scipy", "olefile", "shapely", "pyside6", "shiboken6"}
QT_PLATFORMS = {"libqxcb.so", "libqwayland.so", "libqminimal.so", "libqoffscreen.so"}
START = """#!/bin/sh
set -e
root="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
export SIMULFORM_ROOT="$root"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1
unset PYTHONHOME PYTHONPATH
export LD_LIBRARY_PATH="$root/runtime/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$root/runtime/bin/python3.11" -s -m simulform "$@"
"""


def include(p):
    parts = p.parts
    package = parts[0].lower()
    if package == "olefileio_pl.py":
        return True  # The olefile wheel includes this top-level compatibility module.
    if package.endswith(".dist-info"):
        package = package.partition("-")[0]
        if package == "pyside6_essentials":
            package = "pyside6"
    if package.removesuffix(".libs") not in PACKAGES:
        return False
    # Licenses reproduce the package's source paths, including include/
    # and tests/. They belong to the distribution even when headers do not.
    if parts[0].endswith(".dist-info") and "licenses" in parts:
        return True
    if any(
        q
        in (
            "__pycache__",
            "tests",
            "test",
            "examples",
            "include",
            "scripts",
            "typesystems",
            "glue",
            "qml",
            "metatypes",
        )
        for q in parts
    ) or p.suffix in (".pyi", ".pyc", ".h", ".a"):
        return False
    if parts[0] in ("PySide6", "shiboken6") and "cmake" in parts:
        return False
    if parts[0] != "PySide6":
        return True
    # The wheel also ships Designer, Linguist and QML development tools.
    # Those executables require libraries that the desktop runtime does not use.
    if parts[:3] == ("PySide6", "Qt", "libexec") or parts[:2] == ("PySide6", "doc"):
        return False
    if len(parts) == 2:
        if not p.suffix and not p.name.lower().startswith(("license", "copying", "notice")):
            return False
        if p.name.startswith("libpyside6qml."):
            return False
    if p.name.startswith("Qt") and p.name.endswith(".so"):
        return p.name.split(".")[0] in (
            "QtCore",
            "QtGui",
            "QtWidgets",
            "QtSvg",
            "QtNetwork",
            "QtPrintSupport",
        )
    if parts[:3] == ("PySide6", "Qt", "lib") and p.name.startswith("libQt6"):
        return p.name.split(".")[0] in (
            "libQt6Core",
            "libQt6Gui",
            "libQt6Widgets",
            "libQt6Svg",
            "libQt6Network",
            "libQt6OpenGL",
            "libQt6XcbQpa",
            "libQt6WaylandClient",
            "libQt6WlShellIntegration",
            "libQt6PrintSupport",
            "libQt6DBus",
            "libQt6Xml",
            "libQt6WaylandEglClientHwIntegration",
        )
    if parts[:3] == ("PySide6", "Qt", "translations"):
        return p.name in ("qt_zh_CN.qm", "qtbase_zh_CN.qm")
    if parts[:3] == ("PySide6", "Qt", "plugins"):
        if parts[3] == "platforms":
            return p.name in QT_PLATFORMS
        # QtPdf and QtVirtualKeyboard depend on extra modules outside Essentials.
        if p.name in ("libqpdf.so", "libqtvirtualkeyboardplugin.so"):
            return False
        return parts[3] in (
            "xcbglintegrations",
            "platforminputcontexts",
            "wayland-shell-integration",
            "wayland-graphics-integration-client",
            "wayland-decoration-client",
            "imageformats",
            "styles",
            "iconengines",
            "tls",
        )
    return True


def include_runtime(rel):
    if rel.parts[1] != "python3.11":
        return rel.name.startswith("libpython")
    # Excluding tkinter/ alone leaves its native module linked to Tcl/Tk.
    if rel.name.partition(".")[0] in ("_tkinter", "_testclinic"):
        return False
    excluded = {"site-packages", "__pycache__", "idlelib", "tkinter", "ensurepip", "test", "turtledemo"}
    return not excluded.intersection(rel.parts)


def bundle(runtime, packages, target):
    target.parent.mkdir(exist_ok=True, parents=True)

    def norm(item):
        item.uid = item.gid = 0
        item.uname = item.gname = "root"
        item.mtime = 0
        item.mode = 0o755 if "/bin/" in item.name or item.name.endswith(".so") else 0o644
        return item

    with tarfile.open(target, "w:gz", compresslevel=3, dereference=True) as out:

        def add(file, dest):
            out.add(file, BASE + "/" + dest, recursive=False, filter=norm)

        def content(dest, txt, mode=0o644):
            item = tarfile.TarInfo(BASE + "/" + dest)
            data = txt.encode("utf8")
            item.mode = mode
            item.size = len(data)
            out.addfile(item, io.BytesIO(data))

        content("simulform", START, 0o755)
        for src, name in files(False):
            add(src, name)
        add(runtime / "bin/python3.11", "runtime/bin/python3.11")
        for path in (runtime / "lib").rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            rel = path.relative_to(runtime)
            if include_runtime(rel):
                add(path, "runtime/" + rel.as_posix())
        for path in packages.rglob("*"):
            if path.is_file() and include(path.relative_to(packages)):
                add(path, SITE + path.relative_to(packages).as_posix())
        for path in (ROOT / "simulform").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                add(path, SITE + path.relative_to(ROOT).as_posix())
        for name in ["README.md", "LICENSE", "THIRD_PARTY.md", "requirements.lock"]:
            add(ROOT / name, name)
        for parent in ["examples", "docs", "packaging/notices"]:
            for path in (ROOT / parent).rglob("*"):
                if path.is_file() and path.suffix in (
                    ".md",
                    ".txt",
                    ".csv",
                    ".sform",
                    ".json",
                    ".png",
                    ".bin",
                    ".elf",
                    ".S",
                    ".ld",
                    ".cir",
                    ".s1p",
                    ".s2p",
                    ".s4p",
                    ".ts",
                    ".epcb2",
                    ".PcbDoc",
                ):
                    add(path, path.relative_to(ROOT).as_posix())
    print(target, target.stat().st_size)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument(
        "--runtime", type=Path, default=ROOT / ".work/linux/runtime/cpython-3.11.15-linux-x86_64-gnu"
    )
    p.add_argument("--packages", type=Path, default=ROOT / ".work/linux/site")
    p.add_argument("--out", type=Path, default=ROOT / f"dist/Simulform-{__version__}-linux-x86_64.tar.gz")
    args = p.parse_args()
    bundle(args.runtime, args.packages, args.out)
