# 第三方软件、格式资料与样板

## 便携包

Simulform 的 MITNC-1.1 仅适用于自有部分。下列组件由各自权利人授权。构建脚本保留对应许可证和声明。请保留解压后的完整目录。

| 组件 | 使用方式 | 版本及来源 |
|---|---|---|
| CPython | 解释器和标准库 | [3.11.15](https://www.python.org/downloads/release/python-31115/)，PSF 等，运行时来自 [python-build-standalone](https://github.com/astral-sh/python-build-standalone) |
| NumPy、SciPy | 向量、稀疏矩阵和求解 | [NumPy 2.4.6](https://github.com/numpy/numpy/tree/v2.4.6)、[SciPy 1.17.1](https://github.com/scipy/scipy/tree/v1.17.1)，BSD-3-Clause 及随附数值库许可 |
| Shapely、GEOS | 平面几何、空间索引 | [Shapely 2.2.0](https://github.com/shapely/shapely/tree/2.2.0) BSD-3-Clause，动态链接 [GEOS](https://libgeos.org/) LGPL，详见 wheel 声明 |
| olefile | 只读解析 AD 复合文件容器 | [0.47](https://github.com/decalage2/olefile)，BSD |
| Qt、PySide6 Essentials、Shiboken6 | 跨平台桌面组件和插件，使用 LGPLv3 选项 | [Qt 6.11.3 源码](https://download.qt.io/official_releases/qt/6.11/6.11.3/submodules/)、[Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html)、[绑定源码](https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v6.11.3) |
| ngspice | 独立批处理程序，打开数字网表，输出 RAW 波形 | [47](https://ngspice.sourceforge.io/download.html)，主要为 Modified BSD，各部分条款见随包 `engines/ngspice/docs/COPYING`。包括 LGPL 的 numparam，附完整上游源码和构建补丁 |
| PyInstaller | Windows 引导程序 | [6.22.3](https://github.com/pyinstaller/pyinstaller/tree/v6.22.3)，GPL 和随附引导程序例外条款 |

[LGPLv3](packaging/notices/LGPL-3.0-only.txt) 与 [GPLv3](packaging/notices/GPL-3.0-only.txt) 全文随包提供。Qt 动态库可在 Windows 的 `_internal/PySide6` 或 Linux 的 `runtime/lib/python3.11/site-packages/PySide6/Qt` 找到。可替换为接口兼容的版本。用户可以修改这些 LGPL 库并为调试这些修改进行逆向工程。应用源代码在本项目内，构建说明见 [development.md](docs/development.md)。

Windows 的库声明在 `packaging/notices`，Linux 的库声明在 `runtime/lib/python3.11/site-packages/*.dist-info`，Python 声明位于运行时标准库。非 Qt 组件中附带的 OpenBLAS、编译器运行库等以原文件为准。

ngspice 47 使用 Sparse 数值求解，关闭 XSPICE、KLU、OSDI、OpenMP 和 GUI。源码校验值、工具链、修改及复编方法见[构建说明](docs/development.md#电路求解器)。Windows 版使用 MinGW-w64 及 [GCC 运行库例外条款](https://www.gnu.org/licenses/gcc-exception-3.1.html)下的编译器运行库。第三方组件本身不改用 MITNC。

## GitHub 调研和对照工具

| 项目与固定版本 | 上游许可 | 本项目如何使用 |
|---|---|---|
| [KiPI 1.0.3](https://github.com/drewsum/KiPI/tree/673743097c83d60bf50ef52761ab4f0bcdb4ba03) | GPL-3.0-or-later | 已实现板图和工况交换，另起进程运行原求解器，核对压降与能量残差。主程序不加载 KiPI |
| [EasyEDA Viewer](https://github.com/easyeda/easyeda-viewer/tree/7f63cd8ce207f8300eea9dc37fedff44d488d672) | Apache-2.0 | 对照专业版文档结构和 RA6E2 多板样例 |
| [altium_monkey](https://github.com/wavenumber-eng/altium_monkey/tree/de430f4d200af5f88f2896c38ad62f3f99f06cc7) | AGPL-3.0 | [对照二进制 PCB、内电层、槽孔和机械层](docs/ad-binary.md)，主程序使用自己的解析器 |
| [FYPA](https://github.com/anarthrous-eda/FYPA/tree/90ebeb4ab05edbe276f908a3081ca3bd059f35b3) | AGPL-3.0 | 对照 Sandbox 的 AD 板图、板框与两面生产铜层 |
| [FYSA](https://github.com/anarthrous-eda/FYSA/tree/d1651cdd9b73a904280d78df822d18f9eeb9bd7b) | AGPL-3.0 | [对照实测的 FR-4 阶梯走线和已公布的场解](docs/rf.md) |
| [gerber2ems](https://github.com/antmicro/gerber2ems/tree/487f5478ff29cb54a08aacdbd948753000ba0773) | Apache-2.0 | 对照 VNA 滤波器的 S11、S21，参考端口和网格设置 |

以上上游仓库没有随便携包分发。可选验证环境使用 Gerbonara、PyYAML、PyAMG 和 Triangle。其原始文件和使用条款保留在验证环境，特别是 Triangle 有单独的使用与再分发条件。

另用 [scikit-rf 1.9.0](https://github.com/scikit-rf/scikit-rf/tree/v1.9.0) 读取真实网络文件，复核 S 矩阵与端口转换。可选的 [openEMS 0.37.0](https://github.com/thliebig/openEMS-Project/releases/tag/v0.37.0) 与 CSXCAD 0.7.0 通过单独的 Python 环境进行贴片天线场求解，见[天线验证](docs/antenna.md)。这两类工具均需另行准备。

## 公开样板

[Loop0](https://github.com/Het-Bhavsar/loop0/tree/2decccd0bcca7d2fabbeae3828787dd5160bf469/hardware)、[Avaota A1](https://github.com/AvaotaSBC/Avaota-A1/tree/bbd81c54c9a971e8fd9397fec958a9d9afebdffe/hardware/v1.4)、[NFC 名片](https://github.com/XuanyouLiu/pcb-business-card/tree/7ae4b4e6819ee910bd98a85e3823cb332e783087/altium)、[Hardcore Sonar](https://github.com/AlexGolovko/UltrasonicDeeper/tree/1ba04c732ad30300dcb48b691b95a89c3202319c/hardware/pcb/hardcore-sonar-0.4) 均保留在原仓库。验证脚本只取固定版本并核对 [哈希清单](docs/boards.lock.json)。包内 SF-01、双线基准板、SF-ANT 贴片板与网络样例由 Simulform 自制。对于第三方 PCB 仅提供工况、复算脚本和验证记录。

## 固件适配器

- [Renode 1.17.1](https://github.com/renode/renode/releases/tag/v1.17.1) 使用用户指定的可执行程序和平台文件，通过独立进程运行。验证参考 [STM32F4 PWM](https://github.com/renode/renode/blob/v1.17.1/tests/platforms/STM32F4_Discovery.robot) 和 [HiFive1 GPIO](https://github.com/renode/renode/blob/v1.17.1/tests/unit-tests/hifive1-gpio-int.robot)。
- [PICSimLab 0.9.3](https://github.com/lcgamboa/picsimlab/releases/tag/v0.9.3) 使用用户本地安装包中的 Espressif QEMU 动态库和固件文件。在单独的子进程通过 [QEMU 回调接口](https://github.com/lcgamboa/picsimlab/blob/v0.9.3/src/sim_backend/qemu.h) 交换引脚和时间。
- 上述外部引擎、ROM 及上游示例固件均不随程序分发。请保留所下载发行包的授权文件，按各项目的条款使用。随包四个 ELF 由同目录的自有汇编程序构建。所用工具为 Zig 0.14.1 及 [Espressif Xtensa GCC 13.2.0](https://github.com/espressif/esp-idf/blob/v5.2.3/tools/tools.json)。
