# 天线方向图与端口

在信号实验的「射频」分类选「振子天线」「线阵」或「矩形贴片」。三个默认实验都能离线计算。看覆盖方向时选「指向性」，看天线本身损耗时选「增益」，看接上给定阻抗的电源还能辐射多少时选「实现增益」。

## 先跑一块板

打开 [立创专业版对照工程](../examples/antenna/SF-ANT-Pro.sform) 或 [Altium 对照工程](../examples/antenna/SF-ANT-AD.sform)，保留同目录的板文件。两个工程各有两个内置贴片实验。第一个找扫描区间内反射最小的频点，第二个看固定工作频率 2.45 GHz。

在默认双缝估算下，最低 S11 为 −11.96 dB，出现在 2.515 GHz。2.45 GHz 处只有 −2.57 dB。若目标回波损耗为 10 dB，前者通过，后者未通过。调好一个频点后，还要检查实际工作频段。

从源码根目录运行以下命令可生成独立报告。

```sh
python -m simulform --signal project --design examples/antenna/SF-ANT-Pro.sform -o output/antenna-pro
python -m simulform --signal project --design examples/antenna/SF-ANT-AD.sform -o output/antenna-ad
python -m simulform --signal dipole -o output/dipole
python -m simulform --signal array -o output/array
python -m simulform --signal patch -o output/patch
```

- `signals.html` 汇总结果。工程中多个实验分别写入 `experiment-01`、`experiment-02` 等目录。
- `polar.svg` 和 `waveforms.csv` 保存两条主截面方向图。角度 0° 指向 +Z 法线，90° 在 E 面指向 +X，在 H 面指向 +Y。两条曲线共用同一功率基准。数值在峰值以下 120 dB 截断，极图默认显示最高 40 dB。
- `port.svg`、`impedance.svg`、`port.csv` 和 `network.s1p` 保存端口曲线、史密斯图和一端口数据。参考面在馈点。没有去嵌接头或馈线。
- `experiment.json` 保存参数。`capture.json` 的 `info.measurements` 保存最终参与计算的尺寸和结果，`info.board` 记录板文件指纹、工况、层叠来源和馈点。使用 PCB 几何时，以实取尺寸为准。

### 板图适用范围

[SF-ANT.epcb2](../examples/antenna/SF-ANT.epcb2) 和 [SF-ANT.PcbDoc](../examples/antenna/SF-ANT.PcbDoc) 是按同一组尺寸编写的立创专业版 2 文本与 Altium ASCII 最小测试数据。这里验证了两条导入链路和后续计算。没有做供应商编辑器往返、二进制 AD 文件或天线实物验收。

1. 选择「PCB 铜面和层叠」。模型检查两层板，板框和顶层实心矩形贴片都要与 X、Y 轴对齐且同中心。底层参考地必须完整铺满矩形板。多余铜面、开槽、孔洞、过孔、偏心贴片和不完整的板框都会中止计算。
2. 底层参考地填网络名，示例为 `GND`。顶层馈点填焊盘名，示例为 `P0`。留空时只接受唯一的顶层非地焊盘。焊盘中心必须在贴片内，Y 为中心线，X 避开中心零点和边缘。端口从底面投影垂直连接到该焊盘中心。
3. 介质厚度优先采用当前工况的层间距，再用导入层叠。介电常数取板图。缺少材料时选「PCB 铜面＋手填介质」。损耗正切和对应的参考频率始终由实验提供。选择「手动矩形」可脱离板图计算。
4. 顶层贴片和底面按理想导体建模。忽略铜损、阻焊、器件、接头和真实馈针形状。程序仅读取板图，传给外部场求解器的输入为数值参数和模型选项。

## 读懂数值

指向性 D 反映辐射能量集中程度。增益 G = D × 辐射效率。实现增益 = G × (1 − |S11|²)。先在线性域相乘，再转成 dBi。输入阻抗为 Z₀(1 + S11)/(1 − S11)，驻波比为 (1 + |S11|)/(1 − |S11|)。

扫频匹配带宽取最低反射点所在的连续达标区间，按 |S11| 线性插值。触及扫描端点时只给已覆盖的带宽下限。匹配检查单独判断观察频点。确定工作频率后，建议把「观察频点」改为「指定频率附近」并增加采样点。最低反射频率与输入电抗为零的频率可以不同。

| 实验 | 默认或样例结果 | 适用范围 |
| --- | --- | --- |
| [短振子](../examples/antenna/short.json) | 总长 0.05 λ，D 为 1.764 dBi，辐射电阻 0.495 Ω | 电短、中心馈电细导线，短振子电流接近三角形 |
| 半波振子 | 1 GHz，总长 149.896 mm，D 为 2.151 dBi，E 面半功率宽度 78.08°，H 面全向 | 输入 73.08 + j42.52 Ω，接 50 Ω 后 S11 为 −8.60 dB，实现增益 1.506 dBi |
| 线阵 | 8 个半波阵元沿 Y 排列，间距 0.5 λ，扫描 20°，相邻相位 −61.56°，D 为 11.955 dBi，H 面波宽 13.64° | 自由空间前后对称。固定 XZ 切面不随扫描转动。端口仅给孤立阵元的响应 |
| [栅瓣](../examples/antenna/grating.json) | 阵元间距为 λ，扫描 30°，可见区内出现额外峰值 | 减小间距或扫描角可消除空间混叠 |

振子沿 X 轴。用正弦电流近似和全空间功率积分求辐射电阻，用[感应电动势法](https://www.fars.k6ya.org/docs/Stearns_K6OIK-Antenna_Modeling_for_Radio_Amateurs-ARRL_Pacificon-Oct_2017.pdf#page=20)估算电抗。线阵按各阵元的复数场叠加，指向性使用球面积分，忽略互耦、馈电网络损耗与幅相误差。阵列端口不包含有源反射。

贴片估算参照[矩形微带贴片的双缝模型](https://rf-opto.etti.tuiasi.ro/docs/files/Antenna%20Theory_Wiley_2nd%20-%20BALANIS_cap14.pdf#page=12)，计算两条辐射缝的自电导与互电导，按边缘场修正有效长度。以 TM10 单模并联谐振器估算输入阻抗，电容 C = ε₀εᵣWL/(2h)，馈点折算系数为 sin²(πx/L)。单模估算假设无限地和介质，忽略背瓣及馈针电感。输出超出主模附近时，实验会提示检查适用性。

## 可选的 openEMS 三维场求解

调研了 [gerber2ems 的 PCB 网格和端口流程](https://github.com/antmicro/gerber2ems/tree/487f5478ff29cb54a08aacdbd948753000ba0773) 与 [FYSA 的分项验证](https://github.com/anarthrous-eda/FYSA/blob/d1651cdd9b73a904280d78df822d18f9eeb9bd7b/docs/validation.md)。本项目直接读取已导入的贴片几何，在独立 Python 进程中调用 [openEMS 0.37.0](https://github.com/thliebig/openEMS-Project/releases/tag/v0.37.0) 与 CSXCAD 0.7.0。以上第三方项目及官方教程源码均未随主程序分发。

Windows 验证使用 CPython 3.14.9 x64、NumPy 2.6.0、h5py 3.16.0、Matplotlib 3.11.2。[官方 Windows 压缩包](https://github.com/thliebig/openEMS-Project/releases/download/v0.37.0/openEMS_x64_v0.37.0_msvc.zip) 的 SHA-256 为 `e4f14fd6e9be7d0c1fd9c244768c21c1c2b62b8aa81f08253ebf6e06040cda5a`。将包内含 `python` 子目录的安装目录放在 `.work/em/openEMS`，可用 PowerShell 在单独的环境中安装。

```powershell
uv venv --python 3.14 .work/em/py
uv pip install --python .work/em/py/Scripts/python.exe numpy==2.6.0 h5py==3.16.0 matplotlib==3.11.2
uv pip install --python .work/em/py/Scripts/python.exe --no-index --find-links .work/em/openEMS/python openEMS==0.37.0 CSXCAD==0.7.0
$env:CSXCAD_INSTALL_PATH=(Resolve-Path .work/em/openEMS).Path
$env:OPENEMS_INSTALL_PATH=$env:CSXCAD_INSTALL_PATH
$env:SIMULFORM_OPENEMS_PYTHON=(Resolve-Path .work/em/py/Scripts/python.exe).Path
```

在 Windows 上，`CSXCAD_INSTALL_PATH` 比 `OPENEMS_INSTALL_PATH` 优先。如果换过安装位置，请把两项指向同一份包含 `CSXCAD.dll` 和 `openEMS.dll` 的目录。`SIMULFORM_OPENEMS_PYTHON` 必须是与这套库匹配的独立解释器。单独复制虚拟环境目录不能替代原有的 Python 安装。

Linux 请按 [openEMS 独立安装与复算指南](openems-linux.md)准备原生库及 Python 扩展，将 `SIMULFORM_OPENEMS_PYTHON` 设为独立虚拟环境中 Python 的绝对路径。外部进程启用 `-I` 隔离模式，忽略 `PYTHONPATH` 和用户包目录。请从配置好环境变量的终端启动应用。未配置引擎会明确报错。

```sh
python -m simulform --signal examples/antenna/field.json --design examples/antenna/SF-ANT-AD.sform -o output/field
```

[场求解示例](../examples/antenna/field.json) 从板图提取 60 × 60 mm 基板、32 × 40 mm 贴片、1.524 mm 介质、εᵣ = 3.38 和 −6 mm 的 X 馈点偏移。50 Ω 集总端口沿 +Z 激励。2.45 GHz 处损耗正切 0.001 换算成固定电导率 0.00046069 S/m。默认高斯脉冲中心 2 GHz，半带宽 1 GHz。扫频 1 至 3 GHz，共 401 点。窄带请求会拓宽激励脉冲的频带，扫描结果仍按所选频段输出。

默认边界为六面 Mur，也可选 8 层 PML。场求解器在有限基板和有限地上求解，用近远场变换得到 XZ、YZ 两个主截面。报告的场求解峰值取样于这些截面。若最大辐射方向偏离主截面，仍需做全空间角度搜索。

单次外部任务最多 150 万网格点、30 分钟，启动前临时目录至少留 600 MB。场数据超过 1.5 GB 或剩余空间低于 300 MB 时中止。可在后台计算期间取消。自动清理该次计算的临时目录。达到时间步上限会报告失败。若扫频出现 |S11| 大于 1，报告保留原值并提示功率检查未通过。

## 验证记录

[完整数值及两块板的指纹](reference-antenna.json)来自计算，没有做硬件测量。Windows 上两种文件的 401 点复数 S11 最大绝对差在双缝模型下为 2.06 × 10⁻¹⁵ 以内，在默认三维场求解下为 0。这里验证的是两种格式对同一几何的解释是否一致。

[官方贴片教程](https://github.com/thliebig/openEMS/blob/master/python/Tutorials/Simple_Patch_Antenna.py)与[对照参数](../examples/antenna/tutorial.json)采用 40 dB 残能衰减门限、2° 方向图采样、Mur 边界和 49 × 47 × 45 网格。独立运行原始脚本和本项目适配器，均得到 2.435 GHz 最低反射。官方脚本间歇检查停止条件，适配器采用精确停止检查，停止步数不同。两者指向性峰值分别为 6.8115 与 6.8101 dBi。两截面的最大差异为 0.0534 dB，401 点复 S11 均方根差为 0.00950。适配器在此门限下最大 |S11| 为 1.0041，功率检查未通过。因此板图默认采用 60 dB 衰减门限。

第二次完整执行复算脚本后，适配器七组计算的汇总值与首次一致。官方脚本本次停止于第 11 476 步，给出 6.8105 dBi，和适配器的截面最大差异为 0.0648 dB，复 S11 均方根差为 0.00985。复核时按容差对照方向图和整条复数曲线。

下表为 60 dB 门限下的敏感性检查。首列为最高激励频率对应的自由空间每波长单元数。每行的指向性按各自最低反射频点计算。

| 单元数 | 介质分层 | 边界 | 网格点 | 最低反射频率 | 最低 S11 | 2.45 GHz 处 S11 | 指向性 |
| ---: | ---: | --- | --- | ---: | ---: | ---: | ---: |
| 20 | 4 | Mur | 49 × 47 × 45 | 2.430 GHz | −27.28 dB | −10.59 dB | 6.806 dBi |
| 24 | 4 | Mur | 56 × 55 × 51 | 2.445 GHz | −38.73 dB | −22.74 dB | 6.808 dBi |
| 32 | 4 | Mur | 71 × 71 × 61 | 2.450 GHz | −32.56 dB | −32.56 dB | 6.785 dBi |
| 32 | 6 | Mur | 71 × 71 × 65 | 2.455 GHz | −27.86 dB | −27.55 dB | 6.789 dBi |
| 24 | 4 | PML | 56 × 55 × 52 | 2.445 GHz | −34.86 dB | −21.17 dB | 6.847 dBi |

最后一次增加介质分层时，最低反射频率移动一个 5 MHz 采样间隔，指向性变化 0.0049 dB，但 2.45 GHz 处的 S11 变化 5.01 dB。指向性较稳定，**深反射谷的幅值尚未收敛**。双缝估算给出 2.515 GHz，与有限板场求解相差 60 至 85 MHz。用于定版前应加密馈点、加细频率采样并核对材料和实测端口。

### Windows 与 Debian 的核对

Debian 12 x86_64 离线虚拟机使用 GCC 12.2、CPython 3.11.2、HDF5 1.10.8 和 VTK 9.1.0。从官方 0.37.0 发布树锁定 [openEMS](https://github.com/thliebig/openEMS/tree/305df56aa7df4d2f18c687083f484a96f9a22610)、[CSXCAD](https://github.com/thliebig/CSXCAD/tree/c46e3206f20027b0b4605c797d07bddab76de942) 与 [fparser](https://github.com/thliebig/fparser/tree/4b9c845b449b520c4b8c5f23c74cd04820084f81)，在普通用户目录内单独编译。两端使用相同激励、网格设置和停止条件。各行只比较相同算例，跨系统吻合度不能代替网格检查或硬件验收。

| 核对路径 | 最低反射频率 | 指向性 | 复 S11 最大绝对差 | 两截面最大差 |
| --- | ---: | ---: | ---: | ---: |
| 官方教程参数，经独立求解接口运行 | 2.435 GHz | 6.81015 dBi | 4.15 × 10⁻¹⁶ 以内 | 0.0000132 dB 以内 |
| Altium 小网格，经命令行载入工程 | 2.410 GHz | 6.83577 dBi | 4.01 × 10⁻¹⁶ 以内 | 0.0000104 dB 以内 |
| 立创专业版，默认 401 点场解，经命令行载入工程 | 2.430 GHz | 6.80552 dBi | 3.38 × 10⁻¹⁶ 以内 | 0.00001351 dB 以内 |

立创对照记录保存在 [board_comparison](reference-antenna.json)。两端均在 15 862 步停止，最低 S11 都为 −27.276 dB。另在两端运行时触发取消，确认中止所选外部进程。Debian 测试期间另一组场求解正常继续。

小网格沿用贴片板图，将 `field.json` 的 `start`、`stop` 改为 2 × 10⁹ 和 2.9 × 10⁹ Hz，`points` 设为 181，`mesh` 设为 16，`layers` 设为 3，`angles` 设为字符串 `"180"`。网格共 31 × 33 × 33 点。这组参数用于验证不同系统上的计算和导出流程。

### 复算

```sh
python -m pytest -q tests/test_antenna.py
python -m scripts.validate_antenna
python -m scripts.validate_antenna --fdtd --tutorial .work/em/openEMS/python/Tutorials/Simple_Patch_Antenna.py
python -m scripts.validate_antenna --recheck
```

默认复算只跑内置模型。设置 `SIMULFORM_TEST_OPENEMS=1` 可让 pytest 增跑一次三维场求解。脚本的 `--fdtd` 会运行七组场求解，`--tutorial` 另跑经 SHA-256 核对的官方原始脚本，`--recheck` 从现有结果重新汇总。输出默认写入 `.work/em/checks`。

要对比另一台机器，先在那台机器运行以下命令。把生成的 `peer-pro` 结果目录复制到原计算机的 `output` 下，再用第二条命令复核两次场解的板文件指纹、材料与设置、复数 S11 和两个方向图截面。

```sh
python -m simulform --signal examples/antenna/field.json --design examples/antenna/SF-ANT-Pro.sform -o output/peer-pro
python -m scripts.validate_antenna --recheck --peer output/peer-pro
```
