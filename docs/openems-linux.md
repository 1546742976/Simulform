# Linux 上单独安装 openEMS 0.37

只有「矩形贴片」的三维场计算需要这个组件。内置的振子、线阵和双缝估算可以直接运行。Simulform 通过独立 Python 调用外部引擎，安装包不含第三方求解器。

以下步骤适用于 **Debian 12 amd64、CPython 3.11**。在这个环境中已完成源码编译和两种板图的场求解。所有新增组件都放在当前用户目录。其他发行版请按[上游的依赖说明](https://docs.openems.de/en/latest/install/requirements.html)和[Python 扩展安装指南](https://docs.openems.de/en/stable/install/manual_install.html)准备本机版本，直接转到第 3 步检查。不要把 Debian 12 的开发包混装到其他系统。

## 1. 准备离线材料

在联网的同版本、同架构 Debian 上运行。机器需要 Bash、curl、可用的 Debian 12 官方 APT 索引、Python 3.11 和 venv 模块。目标机需有 Bash、Python 3.11、venv、GCC、G++、make、binutils、libc6-dev、dpkg-deb、tar 和基础运行库。验证环境已有 `libcurl4`、`libdouble-conversion3`、`libexpat1`、`libpng16-16`、`libxml2`、`liblzma5`、`libssl3`、`libzstd1` 和 `zlib1g`。使用空目录，路径避免空格。

源代码取自 [openEMS 0.37.0 官方发布树](https://github.com/thliebig/openEMS-Project/tree/974294ba7d812ef5a46a4760593057aee7ce6866)。这里分别下载三个固定提交，防止顶层源码归档缺失子模块。

```bash
set -eu
kit="$HOME/openems-037-kit"
mkdir -p "$kit"/{src,debs,wheels}
cd "$kit"
download_source() {
    curl -fLsS --retry 2 "https://codeload.github.com/thliebig/$1/tar.gz/$2" -o "src/$1.tar.gz"
    printf '%s  %s\n' "$3" "src/$1.tar.gz" | sha256sum -c -
}
download_source CSXCAD c46e3206f20027b0b4605c797d07bddab76de942 \
    d1a2e032c3611a227252b860d727b926ebd8b311b505248f9f5c000aa8fced4c
download_source fparser 4b9c845b449b520c4b8c5f23c74cd04820084f81 \
    07f320b67df0f80a13766b0a74b2372edcba465ee33366bc57962bdfb76c0d1b
download_source openEMS 305df56aa7df4d2f18c687083f484a96f9a22610 \
    34cfc4132e97c311ad52401757db49f7f24a7c9b66b202e70dfd565843527455
```

从 Debian 仓库下载所需的库与头文件。这里只取包，不执行系统安装或升级。下列清单对应已验证机器。精简系统若缺少传递依赖，可用后文的动态库检查定位。

```bash
cd "$kit/debs"
apt-get download \
  libaec0 libboost-atomic1.74-dev libboost-atomic1.74.0 libboost-chrono1.74-dev \
  libboost-chrono1.74.0 libboost-date-time1.74-dev libboost-date-time1.74.0 \
  libboost-program-options1.74-dev libboost-program-options1.74.0 \
  libboost-serialization1.74-dev libboost-serialization1.74.0 libboost-system1.74-dev \
  libboost-system1.74.0 libboost-thread1.74-dev libboost-thread1.74.0 libboost1.74-dev \
  libbrotli1 libcgal-dev libdeflate0 libeigen3-dev libexpat1-dev libfreetype6 \
  libgmp-dev libgmp10 libgmpxx4ldbl libhdf5-103-1 libhdf5-dev libhdf5-hl-100 \
  libhwloc15 libjbig0 libjpeg62-turbo libjsoncpp25 liblerc4 liblz4-1 libmpfr-dev \
  libmpfr6 libnetcdf19 libnuma1 libpugixml1v5 libpython3.11-dev libsz2 libtbb-dev \
  libtbb12 libtbbbind-2-5 libtbbmalloc2 libtiff6 libtinyxml-dev libtinyxml2.6.2v5 \
  libutfcpp-dev libvtk9-dev libvtk9.1 libwebp7 zlib1g-dev
cd "$kit"
python3 -m venv "$HOME/openems-037-download"
"$HOME/openems-037-download/bin/python3" -m pip download \
  --only-binary=:all: --dest wheels \
  cmake==3.31.6 contourpy==1.3.3 cycler==0.12.1 Cython==3.1.6 fonttools==4.69.1 \
  h5py==3.14.0 kiwisolver==1.5.1 matplotlib==3.10.3 numpy==2.2.6 packaging==26.4 \
  pillow==13.0.0 pip==25.2 pyparsing==3.3.4 python-dateutil==4.0.0 setuptools==80.9.0 \
  tzdata==2026.6 wheel==0.45.1
sha256sum src/*.tar.gz debs/*.deb wheels/*.whl > SHA256SUMS
```

将整个 `openems-037-kit` 目录复制到目标机用户主目录。联网机器和构建机器是同一台时可直接继续。保留 `SHA256SUMS` 和对应文件，便于在完全相同的包版本上复算。

## 2. 在目标机编译

下面各段在同一个 Bash 会话中依次执行。目标目录 `$HOME/.local/opt/openems-0.37` 应为新目录。先验证传输完整性，解压原生库，再为求解器创建独立虚拟环境。

```bash
set -eu
kit="$HOME/openems-037-kit"
root="$HOME/.local/opt/openems-0.37"
cd "$kit"
sha256sum -c SHA256SUMS
mkdir -p "$root"/{src,deps,build,local,cmake}
for name in fparser CSXCAD openEMS; do
    mkdir -p "$root/src/$name"
    tar -xzf "src/$name.tar.gz" --strip-components=1 -C "$root/src/$name"
done
for deb in debs/*.deb; do
    dpkg-deb -x "$deb" "$root/deps"
done
python3 -m venv "$root/engine"
"$root/engine/bin/python3" -m pip install --upgrade --no-index --find-links="$kit/wheels" \
    pip setuptools wheel Cython numpy h5py matplotlib cmake
cd "$root"
```

使用 Debian 的串行 HDF5 和 VTK 9.1 文件读写库。这里给 CMake 指定已有库的位置，跳过与贴片场求解无关的桌面和 MPI 组件。

```bash
cat > cmake/FindHDF5.cmake <<'EOF'
find_path(HDF5_INCLUDE_DIRS hdf5.h PATHS "$ENV{DEBINC}/hdf5/serial" NO_DEFAULT_PATH REQUIRED)
find_library(HDF5_LIBRARIES hdf5_serial PATHS "$ENV{DEBLIB}" NO_DEFAULT_PATH REQUIRED)
find_library(HDF5_HL_LIBRARIES hdf5_serial_hl PATHS "$ENV{DEBLIB}" NO_DEFAULT_PATH REQUIRED)
get_filename_component(HDF5_LIBRARY_DIRS "${HDF5_LIBRARIES}" DIRECTORY)
include(FindPackageHandleStandardArgs)
find_package_handle_standard_args(HDF5 REQUIRED_VARS HDF5_INCLUDE_DIRS HDF5_LIBRARIES HDF5_HL_LIBRARIES)
EOF
cat > cmake/VTKConfig.cmake <<'EOF'
set(VTK_INCLUDE_DIR "$ENV{DEBINC}/vtk-9.1")
file(STRINGS "${VTK_INCLUDE_DIR}/vtkVersionMacros.h" ver REGEX "^#define VTK_VERSION ")
string(REGEX REPLACE ".*\"([0-9][.0-9]*)\".*" "\\1" VTK_VERSION "${ver}")
set(VTK_LIBRARIES "")
foreach(mod IN ITEMS IOGeometry IOPLY IOXML IOXMLParser IOLegacy IOCore CommonExecutionModel CommonDataModel CommonTransforms CommonMath CommonCore)
    find_library(VTK_${mod}_LIB NAMES vtk${mod}-9.1 PATHS "$ENV{DEBLIB}" NO_DEFAULT_PATH REQUIRED)
    list(APPEND VTK_LIBRARIES "${VTK_${mod}_LIB}")
endforeach()
EOF
```

按依赖顺序编译 fparser、CSXCAD、openEMS 和 Python 扩展。下列括号让编译用的环境变量只在子进程生效。默认用两个编译线程，内存较小时把 `--parallel 2` 改成 `--parallel 1`。

```bash
(
    set -eu
    unset PYTHONHOME PYTHONPATH
    export VIRTUAL_ENV="$root/engine"
    export PATH="$VIRTUAL_ENV/bin:/usr/bin:/bin"
    prefix="$root/local"
    deps="$root/deps/usr"
    inc="$deps/include"
    lib="$deps/lib/x86_64-linux-gnu"
    export DEBINC="$inc" DEBLIB="$lib"
    export LD_LIBRARY_PATH="$prefix/lib:$lib" LIBRARY_PATH="$prefix/lib:$lib"
    export C_INCLUDE_PATH="$prefix/include:$inc:$inc/x86_64-linux-gnu:$inc/hdf5/serial"
    export CPLUS_INCLUDE_PATH="$C_INCLUDE_PATH:$inc/vtk-9.1:$inc/utf8cpp:$inc/eigen3"
    export CMAKE_PREFIX_PATH="$root/cmake:$prefix:$deps:$lib/cmake"
    export CMAKE_LIBRARY_PATH="$prefix/lib:$lib"
    export CMAKE_INCLUDE_PATH="$prefix/include:$inc:$inc/x86_64-linux-gnu"
    export LDFLAGS="-Wl,--disable-new-dtags,-rpath-link,$lib,-rpath,$lib,-rpath,$prefix/lib -L$lib -L$prefix/lib"
    for name in fparser CSXCAD openEMS; do
        opt=0
        if [ "$name" = openEMS ]; then opt=2; fi
        cmake -S "src/$name" -B "build/$name" -DCMAKE_BUILD_TYPE=Release \
          -DCMAKE_INSTALL_PREFIX="$prefix" -DCMAKE_MODULE_PATH="$root/cmake" \
          -DCMAKE_CXX_FLAGS_RELEASE="-O$opt -DNDEBUG -g0" \
          -DCMAKE_C_FLAGS_RELEASE="-O$opt -DNDEBUG -g0" \
          -DFPARSER_ROOT_DIR="$prefix" -DCSXCAD_ROOT_DIR="$prefix" \
          -DTinyXML_LIBRARY="$lib/libtinyxml.so" -DTinyXML_INCLUDE_DIR="$inc" \
          -DVTK_DIR="$root/cmake" -DCGAL_DIR="$lib/cmake/CGAL" \
          -DBOOST_ROOT="$deps" -DBoost_INCLUDE_DIR="$inc" -DBOOST_LIBRARYDIR="$lib" \
          -DCMAKE_DISABLE_FIND_PACKAGE_MPI=ON
        cmake --build "build/$name" --parallel 2
        cmake --install "build/$name"
    done
    export OPENEMS_INSTALL_PATH="$prefix" CSXCAD_INSTALL_PATH="$prefix"
    export OPENEMS_NOSCM=1 CSXCAD_NOSCM=1 CSXCAD_PYSRC_PATH="$root/src/CSXCAD/python"
    export CXXFLAGS="-O0 -g0" CFLAGS="-O0 -g0"
    export CPPFLAGS="-I$inc/python3.11 -I$inc/x86_64-linux-gnu/python3.11"
    for name in CSXCAD openEMS; do
        python3 -m pip install --no-index --no-deps --no-build-isolation "$root/src/$name/python"
    done
)
```

运行时保留 `engine`、`local` 和 `deps`。编译时已把库目录写入运行时搜索路径。整体移动安装目录后需要在新位置重建。

## 3. 让 Simulform 找到求解器

在启动 Simulform 的终端设置独立解释器的绝对路径。若已在其他目录安装，替换第一行。先按应用实际使用的 `-I` 隔离模式测试，预期输出 `0.37.0 0.7.0`。

```bash
export SIMULFORM_OPENEMS_PYTHON="$HOME/.local/opt/openems-0.37/engine/bin/python3"
"$SIMULFORM_OPENEMS_PYTHON" -I -c 'import openEMS, CSXCAD, numpy, h5py, matplotlib; print(openEMS.__version__, CSXCAD.__version__)'
```

从这个终端启动桌面程序，打开[立创专业版贴片工程](../examples/antenna/SF-ANT-Pro.sform)，在「矩形贴片」中选择「PCB 铜面和层叠」与「openEMS 三维场」。从源码运行时，回到 Simulform 项目根目录，使用原本安装了 Simulform 的 Python 执行以下命令。

```bash
python -m simulform --signal examples/antenna/field.json \
  --design examples/antenna/SF-ANT-Pro.sform -o output/peer-pro
```

打开 `output/peer-pro/signals.html`。参考算例采用 49 × 47 × 45 个网格点和 401 个扫频点，最低反射约为 2.430 GHz、−27.28 dB，指向性约 6.81 dBi。适用范围、网格变化与两台机器的比较步骤见[天线验证记录](antenna.md)。

- 提示缺少 Python 包时，检查指定解释器。隔离模式会忽略 `PYTHONPATH` 和用户包目录。
- 提示缺少共享库时，在本机核对 `ldd "$HOME/.local/opt/openems-0.37/local/lib/libopenEMS.so"` 中的 `not found` 项，补齐匹配版本的 Debian 依赖。
- 首次计算前保证临时目录至少有 600 MB 可用空间。后台取消后可直接调整参数重算。
