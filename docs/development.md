# 开发和复现

## 源码与基础测试

建议在项目根目录使用隔离的 CPython 3.11 x64 环境。下面将当前环境的解释器写作 `python`。Windows 激活命令为 `.venv\Scripts\Activate.ps1`，Linux 为 `. .venv/bin/activate`。

```sh
python -m venv .venv
# 激活环境后运行
python -m pip install -r requirements.lock -e ".[dev]"
python -m simulform --run reference -o output/reference
python -m pytest -q -m "not external"
python -m ruff check simulform scripts tests
python -m simulform
```

开发环境用 Qt 离屏运行交互测试。命令行可指定 `QT_QPA_PLATFORM=offscreen` 和 `SIMULFORM_THEME=dark`，然后用 `python -m simulform --smoke output/desktop.png`。默认演示板会运行三组工况，显示 J2.1、J3.1 的波形与两点压差，截取真实界面并退出。缺少任一波形或截图保存失败时返回非零退出码。指定外部板图时只运行该板的工况。X11 也可用 `xvfb-run -a python -m simulform --smoke output/desktop.png`。

用下列命令验证焊盘激励。数值测试需要能找到 ngspice。截图命令会等待工况和测点求解完成，检查驱动和回流测点的数据来源，以及 U/I 同屏下的配对通道。

```sh
python -m simulform examples/SF-01-pad-signals.sform --smoke output/pad-signals.png
python -m simulform examples/SF-01-multiple-sources.sform --smoke output/multiple-sources.png
python -m pytest -q -k "test_pad_ or test_coupled_pads or test_multi_pad_ui" -m "not external"
```

准备好 Loop0 充电板、RA6E2 和 AD 名片后，运行 `python -m pytest -q -m external tests/test_pad_network.py tests/test_pad_return.py tests/test_coupled_pads.py`。检查双格式铜路、回流端口矩阵、同网多源调频以及负端测点缓存。样板不随包分发，缺少时用 `-ra` 查看所需路径。

## 公开样板与数值对照

获取外部数据和工具需要网络。只跑内置样例可省略这一节。脚本在 `.work` 放置原始板图和工具，`output` 存放本地报告。以下命令在全新项目中执行。已有对应目录时保留已有副本，先核对版本。对照环境还需要可选的 Triangle 等依赖，其许可见[第三方声明](../THIRD_PARTY.md)。

```sh
python -m pip install -e ".[reference]"
python -m scripts.reference_boards
git clone https://github.com/easyeda/easyeda-viewer.git .work/upstream/easyeda-viewer
git -C .work/upstream/easyeda-viewer checkout --detach 7f63cd8ce207f8300eea9dc37fedff44d488d672
git clone https://github.com/drewsum/KiPI.git .work/upstream/KiPI
git -C .work/upstream/KiPI checkout --detach 673743097c83d60bf50ef52761ab4f0bcdb4ba03
python -m scripts.audit_boards
python -m scripts.validate_dc --kipi .work/upstream/KiPI
python -m pytest -q
```

- `scripts.reference_boards` 根据 [SHA-256 清单](boards.lock.json) 校验 12 份输入。已存在且不一致时终止，保留原文件。
- `scripts.audit_boards` 将每层生产铜面差异保存为 WKT，板框、网络、钻孔、测试点和差异统计写入 `output/validation/boards.json`。
- `scripts.validate_dc` 分别运行本地有限元和指定的 KiPI 程序，将独立结果及收敛指标写入 `output/validation/dc.json`。不提供 `--kipi` 时仅检验本地算法。示例大网格要预留几 GB 内存。首次对照不要传 `--reuse`。
- 核心模块从 `importer` 到 `board`、`copper`、`mesh`、`network`、`dc` 和 `thermal`。每次求解检查电流与能量守恒。图形界面通过独立子进程运行 `batch`，结果带板图、工况和求解器信息。

## 电路求解器

源码运行电路测试可用已安装的 [ngspice](https://ngspice.sourceforge.io/download.html) 批处理程序。环境变量 `SIMULFORM_NGSPICE` 可指向已知可信的程序绝对路径。Windows 使用 `ngspice_con.exe`，Linux 使用 `ngspice`。信号实验见[操作说明](signals.md)。基础板级计算不依赖 ngspice。

便携包采用 [ngspice 47 源码包](https://downloads.sourceforge.net/project/ngspice/ng-spice-rework/47/ngspice-47.tar.gz)，SHA-256 为 `894e649651f1838a14095e5a5439e7d3aa63e87ede14d283173fda4fcdef675f`。执行 `python -m scripts.spice_engine --prepare` 将归档下载、核验并解压到 `.work/upstream`。脚本对 `cktsopt.c` 应用一处[补丁](../packaging/ngspice-47-minimal.patch)，去掉关闭 XSPICE 后引用不存在枚举的警告分支。便携包里对应的归档和补丁在 `engines/ngspice/source`，源码权利声明在 `engines/ngspice/docs`。

请为两端使用单独的构建目录。Debian 12 使用 GCC、G++、Autoconf、Libtool、GNU Make、Bison 和 Flex。在准备好的 `ngspice-47` 源码目录运行下列命令。编译前确认 C 和 C++ 编译器都已安装。

```sh
mkdir -p sf-min
cd sf-min
../configure --without-x --without-readline --without-fftw3 --disable-xspice \
  --disable-osdi --disable-openmp --disable-klu --disable-shared --without-wingui \
  CFLAGS="-O2 -fcommon" LDFLAGS="-s"
make -j3 LIBS="-lm -lstdc++"
./src/ngspice -v
ldd src/ngspice
```

将 `src/ngspice` 复制到项目的 `.work/linux/spice47/ngspice`。Linux 使用系统的 glibc、libm、libstdc++ 和 libgcc_s。

Windows x64 使用 Rtools45 的 MSYS2 和 MinGW-w64 工具链。在 `.work/upstream/ngspice-47` 目录运行下列命令。

```sh
mkdir -p sf-min
cd sf-min
../configure --build=x86_64-w64-mingw32 --host=x86_64-w64-mingw32 \
  --without-x --without-readline --without-fftw3 --disable-xspice --disable-osdi \
  --disable-openmp --disable-klu --disable-shared --without-wingui \
  CFLAGS="-O2 -fcommon -m64" LDFLAGS="-s -static-libgcc"
make -j6
make -C src -W ngspice-main.o LDFLAGS="-s -all-static -static-libgcc" ngspice.exe
./src/ngspice.exe -v
objdump -p src/ngspice.exe | grep 'DLL Name'
```

打包时自动把 `sf-min/src/ngspice.exe` 复制为 `engines/ngspice/bin/ngspice_con.exe`。保留源码目录的 `COPYING`、`AUTHORS` 和 `README`。主程序只通过独立进程中的数字网表和 RAW 文件与求解器交换数据。可以替换单独的求解器。

## 便携包

Windows x64 在只装了运行时依赖及 PyInstaller 的独立 Python 环境构建，使用未占用的输出目录。不要把用于外部对照的研究环境整体打包。

```powershell
python -m pip install -r requirements.lock pyinstaller==6.22.3
python -m scripts.make_icon
python -m PyInstaller --distpath dist/windows --workpath build/windows packaging/Simulform.spec
python -m scripts.windows_bundle dist/windows/Simulform
python -m scripts.verify_bundle dist/windows/Simulform/Simulform-cli.exe output/windows-verification
python -m scripts.verify_signals dist/windows/Simulform/Simulform-cli.exe output/windows-verification
```

Linux x86-64 包使用 uv 提供的可移动 CPython 3.11.15（python-build-standalone 20260510）和二进制 wheel。打包时只保留运行桌面所需的 Qt 模块和插件，保留第三方许可原文。构建命令可以在 Windows 上执行。目标系统需要兼容的 glibc、libstdc++、OpenGL、X11/xcb 或 Wayland 库与中文字体。在 Debian 12 的最小系统上，应在离线使用前准备好下列运行库及其系统依赖。图形环境已经提供的无需重复安装。

```text
libgl1 libegl1 libopengl0 libglib2.0-0 libfontconfig1 libdbus-1-3
libx11-6 libx11-xcb1 libxkbcommon0 libxkbcommon-x11-0 libxrender1 libxi6
libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-render-util0
libxcb-shape0 libxcb-xfixes0 libxcb-randr0 libxcb-xkb1 libxcb-sync1
libxcb-xinerama0 libxcb-xinput0 libxcb-glx0 libxcb-util1 libgomp1 fonts-noto-cjk
libxcb-render0 libxcb-shm0 libgssapi-krb5-2 libbrotli1 libcrypt1 libzstd1
libwayland-client0 libwayland-cursor0 libwayland-egl1 libfreetype6 zlib1g
```

```sh
uv python install cpython-3.11.15-linux-x86_64-gnu --install-dir .work/linux/runtime --no-bin
uv pip install --target .work/linux/site --python-platform x86_64-manylinux_2_35 --python-version 3.11 --only-binary :all: -r requirements.lock
python -m scripts.linux_bundle
python -m scripts.checksums
```

将压缩包解压到 Linux 目标机并切换到有测试样板的源码根目录，执行 `python3 -m scripts.verify_bundle /path/to/Simulform/simulform output/linux-verification`。复算脚本清除继承的 Python 环境变量，重新生成两个内置工程、立创与 AD 工程，在含中文和空格的目录中启动独立程序两次，核验 CSV 和离线 HTML，最后核对原文件校验值。普通用户仅需便携目录，不需要复算脚本或系统 Python。

要把板级验收从四组扩展到八组，在 `scripts.verify_bundle` 命令末尾加 `--formats`。先按[立创复核说明](easyeda.md)和 [AD 复核说明](ad-binary.md)准备样板。保留 `.work/upstream/easyeda-viewer/samples/RA6E2-eprj3` 目录。新增四组的端子、网格和电流序列都在 [examples/boards](../examples/boards)，分别覆盖[旧版 .epro](easyeda-legacy.md)、专业版 .eprj3、标准版 PCB JSON 和二进制 AD。

用带有源码依赖的 Python 设置好 ngspice 后运行 `python -m scripts.verify_sweeps`。它对 42 个实验各计算三组输入，并核对读数、波形变化和六种边界条件。在 `output/validation/sweeps.json` 中，`errors` 保存运行和复核失败原因，`cases_with_failed_checks` 统计触发模型阈值的工况数。

信号复核命令为 `python3 -m scripts.verify_signals /path/to/Simulform/simulform output/linux-verification`。可用 `xvfb-run -a` 启动虚拟屏幕。脚本运行 42 个内置实验，检查示波器、眼图、史密斯图和天线方向图，还会复算分压网表、板上总线、高速走线、网络文件、两种格式的贴片板和 I²C 多工况。校验程序会忽略开发环境配置的求解器路径，并写出 `signals-verified.json`。

跨平台复核时，先用 `--version` 记录解压出的程序版本。桌面端也可在「分析工具 → 仿真组件与自检」查看。板级测试的 `verified.json` 和信号测试的 `signals-verified.json` 从同一份程序读取版本号，逐项对照结果文件。两个脚本都使用去除开发工具路径的子进程环境。每次复核使用新的输出目录。

完整的源码回归可设置 `SIMULFORM_TEST_PICSIMLAB=1` 和 `SIMULFORM_TEST_OPENEMS=1`，同时设置对应模拟器路径并准备上文的外部样板。没有外部模拟器或专用验证样板时，部分测试会跳过。使用 `python -m pytest -ra` 查看缺项。

## 固件与实验预览

[固件入门](firmware.md)给出可选外部模拟器版本和安装方法。自备 Zig 0.14.1 与 Espressif 的 `esp-13.2.0_20230928` Xtensa 工具链可复编示例。下例在项目根目录进行，路径按实际工具位置填写。`--check` 会逐字节校验重新生成的映像，保留原文件。

```powershell
python -m scripts.build_firmware --zig .work/firmware/tools/ziglang/zig.exe --check --xtensa-bin .work/firmware/xtensa-esp-elf/bin
python -m scripts.validate_firmware
python -m scripts.validate_firmware --backend renode
python -m scripts.validate_firmware --backend picsimlab
python -m scripts.previews
```

最后三项验证引擎中的两个可选项及图形预览。验证脚本需要 ngspice，外部引擎选择见[固件说明](firmware.md#可选外部模拟器)。结果写入 `output/firmware`。修改样例后重新生成 `simulform/ui/previews.json`，预览由默认样例的仿真曲线降采样得到。用户工程不会用于生成内置预览。

Windows 包的 PICSimLab 子进程通过 CPython 自带的 `python.exe` 运行，复用 `_internal` 里的运行库。`python._pth` 和 `pic-runtime.zip` 由 `scripts/pic_runtime.py` 生成，查找路径只包含随包文件。PyInstaller 主程序仍负责桌面和命令行。请保留 `_internal` 目录。
