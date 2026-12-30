"""Isolated stock CPython launcher for the optional Windows QEMU host.

The PyInstaller executable can run the desktop but PICSimLab's timer callback
aborts in that host on Windows. Reuse CPython's already bundled DLLs with its
own console launcher, a closed search path and a small read-only stdlib ZIP.
"""

import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def prepare(folder):
    python = Path(sys.base_prefix)
    lib = python / "Lib"
    dest = Path(folder) / "_internal"
    if sys.version_info[:2] != (3, 11) or not (dest / "python311.dll").is_file():
        raise RuntimeError("Use Windows CPython 3.11 and the Simulform spec")
    shutil.copyfile(python / "python.exe", dest / "python.exe")
    (dest / "python._pth").write_text("pic-runtime.zip\n.\n", encoding="ascii")
    with zipfile.ZipFile(dest / "pic-runtime.zip", "w", compression=zipfile.ZIP_DEFLATED) as z:
        for d in ("encodings", "importlib", "collections", "ctypes", "json", "re", "urllib"):
            for src in sorted((lib / d).glob("*.py")):
                z.write(src, src.relative_to(lib).as_posix())
        modules = [
            "abc",
            "codecs",
            "copyreg",
            "enum",
            "fnmatch",
            "functools",
            "genericpath",
            "hashlib",
            "io",
            "ipaddress",
            "keyword",
            "linecache",
            "ntpath",
            "operator",
            "os",
            "pathlib",
            "posixpath",
            "reprlib",
            "stat",
            "struct",
            "types",
            "warnings",
            "_collections_abc",
            "_weakrefset",
            "traceback",
            "textwrap",
            "contextlib",
            "weakref",
            "locale",
            "_sitebuiltins",
            "__future__",
            "threading",
            "token",
            "tokenize",
        ]
        for key in modules:
            z.write(lib / (key + ".py"), key + ".py")
        z.writestr("simulform/__init__.py", "")
        z.writestr("simulform/firmware/__init__.py", "")
        for key in ("pic_worker", "plant"):
            file = ROOT / f"simulform/firmware/{key}.py"
            z.write(file, file.relative_to(ROOT).as_posix())
        z.writestr(
            "sf_pic.py", "from simulform.firmware.pic_worker import main\nraise SystemExit(main())\n"
        )
