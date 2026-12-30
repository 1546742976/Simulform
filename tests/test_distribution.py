"""Portable release must retain notices while excluding development dependencies."""

from pathlib import PurePosixPath

import pytest

from scripts.linux_bundle import include


@pytest.mark.parametrize("folder", ["include", "tests", "examples", "scripts"])
def test_keep_nested_licenses(folder):
    base = PurePosixPath("numpy-2.4.6.dist-info/licenses/numpy/_core")
    assert include(base / folder / "numpy/libdivide/LICENSE.txt")
    assert not include(PurePosixPath("numpy/_core") / folder / "data.c")


def test_distribution_package_filter():
    assert not include(PurePosixPath("pytest-9.0.0.dist-info/licenses/LICENSE"))
    assert include(PurePosixPath("shiboken6-6.11.3.dist-info/licenses/LICENSE.LGPLv3"))
    assert include(PurePosixPath("PySide6/Qt/lib/libQt6Widgets.so.6"))
    assert not include(PurePosixPath("PySide6/Qt/lib/libQt6Qml.so.6"))
