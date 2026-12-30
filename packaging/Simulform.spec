# -*- mode: python ; coding: utf-8 -*-
import tomllib
from pathlib import Path

from PyInstaller.utils.win32 import versioninfo as vi

root = Path(SPECPATH).parent
with (root / "pyproject.toml").open("rb") as manifest:
    release = tomllib.load(manifest)["project"]["version"]


def file_version(name, description):
    numbers = (*map(int, release.split(".")), 0)
    fields = {
        "ProductName": "Simulform",
        "FileDescription": description,
        "OriginalFilename": name + ".exe",
        "InternalName": name,
        "FileVersion": release,
        "ProductVersion": release,
        "LegalCopyright": "Copyright (c) 2026 1546742976",
    }
    strings = [vi.StringStruct(k, v) for k, v in fields.items()]
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            vi.StringFileInfo([vi.StringTable("080404B0", strings)]),
            vi.VarFileInfo([vi.VarStruct("Translation", [0x0804, 1200])]),
        ],
    )


a = Analysis(
    [str(root / "scripts" / "desktop_entry.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[
        (str(root / "simulform/board_report.html"), "simulform"),
        (str(root / "simulform/firmware/monitor.ipy"), "simulform/firmware"),
        (str(root / "simulform/ui/previews.json"), "simulform/ui"),
        (str(root / "simulform/signals/openems_worker.py"), "simulform/signals"),
    ],
    module_collection_mode={"simulform.firmware.plant": "pyz+py"},
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "pandas", "scipy.datasets", "PySide6.QtQml"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)
options = dict(exclude_binaries=True, debug=False, bootloader_ignore_signals=False, strip=False, upx=False)
options["icon"] = str(root / "build" / "simulform.ico")
gui = EXE(
    pyz,
    a.scripts,
    [],
    name="Simulform",
    console=False,
    version=file_version("Simulform", "Simulform PCB 仿真工作台"),
    **options,
)
console = EXE(
    pyz,
    a.scripts,
    [],
    name="Simulform-cli",
    console=True,
    version=file_version("Simulform-cli", "Simulform PCB 仿真命令行"),
    **options,
)
coll = COLLECT(gui, console, a.binaries, a.datas, strip=False, upx=False, name="Simulform")
