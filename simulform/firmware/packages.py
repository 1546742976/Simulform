"""Install one explicitly supplied, version-pinned portable simulator locally."""

import hashlib
import os
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

from ..board import DesignError
from .renode import root_dir

# Only the exact, tested upstream binaries may be unpacked by this installer.
ARCHIVES = {
    "226e7f984e9532847733ef3befe11063a225991e6ad7e7c1423d1f59edf2e744": (
        "nt",
        "renode_1.17.1-portable",
        "zip",
    ),
    "ac94177678f0ad8f76f0a95bb1b8ad666b448d9a71545b1a06c80b3a847f8d9c": (
        "posix",
        "renode_1.17.1-portable",
        "tar",
    ),
    "b7014c97a839dc388a253fde10c1914ccb5f9a691e58e540831ba1e6bb208138": ("nt", "picsimlab_win64", "zip"),
    "1862c3e78e99d427b854083d7ce1ab4a3e86023348150bdb695bc381f72921f1": ("posix", "picsimlab", "deb"),
}


def install(archive):
    src = Path(archive)
    if not src.is_file() or not 0 < src.stat().st_size < 512 * 1024 * 1024:
        raise DesignError("请选择原始 Renode 或 PICSimLab 发行包")
    base = root_dir() / "engines"
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base, prefix=".setup-") as folder:
        stage = Path(folder)
        local = stage / "archive"
        shutil.copyfile(src, local)
        with local.open("rb") as f:
            checksum = hashlib.file_digest(f, "sha256").hexdigest()
        if checksum not in ARCHIVES:
            raise DesignError("文件校验值与支持的官方包不符，请核对版本和下载是否完整。SHA-256 " + checksum)
        system, name, kind = ARCHIVES[checksum]
        if system != os.name:
            raise DesignError("此模拟器包与操作系统不匹配")
        dest = base / name
        if dest.exists() or dest.is_symlink():
            raise DesignError(f"安装目录已经存在，原文件已保留。{dest}")
        pending = stage / name
        if kind == "zip":
            with zipfile.ZipFile(local) as z:
                z.extractall(stage)
        elif kind == "tar":
            with tarfile.open(local, "r:gz") as t:
                if hasattr(tarfile, "data_filter"):
                    t.extractall(stage, filter="data")
                else:
                    raise DesignError("解压该便携包需要支持安全解包的 Python 3.11.4 或更新版本")
        else:
            tool = Path("/usr/bin/dpkg-deb")
            if not tool.is_file():
                raise DesignError("需要 dpkg-deb 才能解包。也可直接指定 PICSimLab 的安装位置。")
            proc = subprocess.run([tool, "--extract", local, pending], check=False, timeout=120)
            if proc.returncode:
                raise DesignError("PICSimLab 解包失败，请检查剩余空间")
        if not pending.is_dir() or pending.is_symlink():
            raise DesignError("发行包结构不符合要求")
        pending.rename(dest)
        return dest
