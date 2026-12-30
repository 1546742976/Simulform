"""Keep a batch export separate from previous runs and unrelated inputs."""

from contextlib import contextmanager
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

from .board import DesignError


def occupied(path):
    return path.exists() or path.is_symlink()


def default_output(project=False):
    for i in count(1):
        name = "simulform" if i == 1 else f"simulform-{i}"
        path = Path("output") / (name + ".sform" if project else name)
        if not occupied(path):
            return path


def require_unused(path):
    if occupied(path):
        raise DesignError(f"{path} 已存在，已保留原文件。请用 -o 选择新的位置")


class OutputFolder:
    """Preflight before solving, then check again under a short publish lock."""

    def __init__(self, folder, names, numbered=None):
        self.path = Path(folder)
        self.names = tuple(names)
        self.numbered = numbered
        self.check()

    def check(self):
        if not self.path.is_dir():
            require_unused(self.path)
            return
        for name in self.names:
            require_unused(self.path / name)
        if self.numbered:
            for child in self.path.iterdir():
                prefix, sep, suffix = child.name.casefold().rpartition("-")
                if sep and prefix == self.numbered and suffix.isdecimal():
                    require_unused(child)

    @contextmanager
    def stage(self):
        """Only move complete exports to their final names, with the HTML index last."""
        self.path.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".sf-", dir=self.path) as tmp:
            draft = Path(tmp)
            yield draft
            lock = self.path / ".simulform-publish"
            try:
                lock.mkdir()
            except FileExistsError as exc:
                raise DesignError("目录正在发布其他结果，请用 -o 选择新目录") from exc
            try:
                self.check()
                # Also cover supplementary files introduced by future models.
                entries = sorted(draft.iterdir(), key=lambda p: p.suffix == ".html")
                for entry in entries:
                    require_unused(self.path / entry.name)
                for entry in entries:
                    entry.rename(self.path / entry.name)
            finally:
                lock.rmdir()
