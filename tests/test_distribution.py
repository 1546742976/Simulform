"""Portable release must retain notices while excluding development dependencies."""

from pathlib import PurePosixPath

import pytest

from scripts.linux_bundle import include, include_runtime


@pytest.mark.parametrize("folder", ["include", "tests", "examples", "scripts"])
def test_keep_nested_licenses(folder):
    base = PurePosixPath("numpy-2.4.6.dist-info/licenses/numpy/_core")
    assert include(base / folder / "numpy/libdivide/LICENSE.txt")
    assert not include(PurePosixPath("numpy/_core") / folder / "data.c")


def test_distribution_package_filter():
    assert not include(PurePosixPath("pytest-9.0.0.dist-info/licenses/LICENSE"))
    assert not include(PurePosixPath("numpy_tools/__init__.py"))
    assert not include(PurePosixPath("pyside6_addons-6.11.3.dist-info/METADATA"))
    assert include(PurePosixPath("shiboken6-6.11.3.dist-info/licenses/LICENSE.LGPLv3"))
    assert include(PurePosixPath("PySide6/Qt/lib/libQt6Widgets.so.6"))
    assert not include(PurePosixPath("PySide6/Qt/lib/libQt6Qml.so.6"))


@pytest.mark.parametrize(
    "path",
    [
        "pyside6_essentials-6.11.3.dist-info/METADATA",
        "pyside6_essentials-6.11.3.dist-info/licenses/LicenseRef-Qt-Commercial.txt",
        "OleFileIO_PL.py",
        "olefile/LICENSE.txt",
        "shapely-2.2.0.dist-info/licenses/LICENSE_GEOS",
        "shapely.libs/libgeos_c-abcd.so.1.20.5",
        "numpy.libs/libscipy_openblas64_-abcd.so",
        "scipy.libs/libscipy_openblas-abcd.so",
        "shiboken6/libshiboken6.abi3.so.6.11",
        "PySide6/libpyside6.abi3.so.6.11",
        "PySide6/QtCore.abi3.so",
        "PySide6/QtSvg.abi3.so",
        "PySide6/Qt/lib/libicuuc.so.73",
        "PySide6/Qt/lib/libQt6XcbQpa.so.6",
        "PySide6/Qt/lib/libQt6WaylandClient.so.6",
        "PySide6/Qt/lib/libQt6WlShellIntegration.so.6",
        "PySide6/Qt/lib/libQt6Svg.so.6",
        "PySide6/Qt/plugins/platforms/libqxcb.so",
        "PySide6/Qt/plugins/platforms/libqwayland.so",
        "PySide6/Qt/plugins/platforms/libqoffscreen.so",
        "PySide6/Qt/plugins/platforms/libqminimal.so",
        "PySide6/Qt/plugins/xcbglintegrations/libqxcb-glx-integration.so",
        "PySide6/Qt/plugins/wayland-shell-integration/libwl-shell-plugin.so",
        "PySide6/Qt/plugins/wayland-shell-integration/libxdg-shell.so",
        "PySide6/Qt/plugins/wayland-graphics-integration-client/libqt-plugin-wayland-egl.so",
        "PySide6/Qt/plugins/platforminputcontexts/libibusplatforminputcontextplugin.so",
        "PySide6/Qt/plugins/iconengines/libqsvgicon.so",
        "PySide6/Qt/plugins/imageformats/libqsvg.so",
        "PySide6/Qt/translations/qtbase_zh_CN.qm",
    ],
)
def test_linux_desktop_runtime_keeps_needed_libraries_plugins_and_notices(path):
    assert include(PurePosixPath(path))


@pytest.mark.parametrize(
    "path",
    [
        "PySide6/assistant",
        "PySide6/designer",
        "PySide6/linguist",
        "PySide6/lupdate",
        "PySide6/qmlls",
        "PySide6/Qt/libexec/qmlcachegen",
        "PySide6/libpyside6qml.abi3.so.6.11",
        "PySide6/Qt/plugins/imageformats/libqpdf.so",
        "PySide6/Qt/plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so",
        "PySide6/Qt/plugins/platforms/libqvnc.so",
        "PySide6/Qt/plugins/platforms/libqeglfs.so",
        "PySide6/Qt/lib/libQt6EglFSDeviceIntegration.so.6",
        "PySide6/lib/cmake/PySide6/PySide6Config.cmake",
        "shiboken6/lib/cmake/Shiboken6/Shiboken6Config.cmake",
    ],
)
def test_linux_bundle_omits_development_tools_and_unsupported_plugins(path):
    assert not include(PurePosixPath(path))


def test_linux_cpython_omits_tcl_tk_but_keeps_native_modules_and_license():
    standard_library = PurePosixPath("lib/python3.11")
    native = standard_library / "lib-dynload"
    assert not include_runtime(standard_library / "tkinter/__init__.py")
    assert not include_runtime(native / "_tkinter.cpython-311-x86_64-linux-gnu.so")
    assert not include_runtime(native / "_testclinic.cpython-311-x86_64-linux-gnu.so")
    assert include_runtime(native / "_crypt.cpython-311-x86_64-linux-gnu.so")
    assert include_runtime(standard_library / "LICENSE.txt")
    assert include_runtime(standard_library / "encodings/utf_8.py")
    assert include_runtime(PurePosixPath("lib/libpython3.11.so.1.0"))
