# Simulform

**作者：ThomasYx**

<!-- ThomasYx -->

在 Windows 和 Linux 桌面上，打开 PCB、选定电源和负载、比较多组工况，也能从板上选取走线和器件，查看电压、电流和通信波形。计算在本地完成，原板图只读。

[下载 Windows x64 和 Linux x86-64 便携版](https://github.com/1546742976/Simulform/releases/latest) · [中文快速入门](docs/quickstart.md) · [测试记录](docs/validation.md)

![双路供电板与工况对比](docs/desktop.png)

## 第一次运行

在发布页的 Assets 中选择对应系统的文件。Windows 解压 `windows-x64.zip` 结尾的压缩包，在 `Simulform` 目录中双击 `Simulform.exe`。Linux 解压 `linux-x86_64.tar.gz` 结尾的压缩包，在 `Simulform` 目录中执行 `./simulform`。两种便携版都含 ngspice，无需安装 Python。

演示板会自动跑空载、额定和满载三种工况。单击「满载」，再选「压降」「电流密度」或「温升」查看分布。

- [中文快速入门](docs/quickstart.md) 说明打开板图、配置回路、保存工程和导出结果的方法。
- [信号与电路入门](docs/signals.md) 说明如何看波形、比较上拉电阻、导入网表和对照示波器数据。
- [固件联调入门](docs/firmware.md) 演示芯片怎样读取电容电压并改变下一次输出，附两颗芯片互相反馈的样例。
- [测试记录和边界](docs/validation.md) 列出每种格式的验证程度、计算假设和误差。
- [开发与复现](docs/development.md) 包含测试、构建和独立软件对照命令。
- [第三方软件和公开样板](THIRD_PARTY.md) 列出实际集成方式与版本。

选「分析工具 → 仿真组件与自检 → 基础自检」，可依次检查板级供电、ngspice、高速与射频、固件演示。选「工程 → 信号与天线示例」，可直接打开板上总线、芯片反馈、高速走线，以及立创和 AD 两种贴片天线工程。

## 板级供电

| 功能 | 入口和范围 |
|---|---|
| 立创 EDA 专业版 | `.epro`、`.epro2`、`.epcb2`、带关联文档的 `.eprj3` 工程。可选择多板工程中的一块，见[立创样板对照](docs/easyeda.md)和[旧版八层板复核](docs/easyeda-legacy.md) |
| Altium Designer | ASCII 或二进制 `.PcbDoc`，含本地板图引用的 `.PrjPcb`，见[二进制板对照](docs/ad-binary.md) |
| 立创 EDA 标准版 | PCB JSON 和含板图的 ZIP，已核对公开样板的两种入口和回路压降 |
| 分析 | 单个直流电源、多个恒流负载、供电和回流、串联电阻、过孔电流、铜损、等效稳态板温 |
| 结果 | 板上读数、分层色图、工况比较、测量 CSV 对照、离线 HTML、数值文件、KiPI 交换文件 |

PCB 只给出了部分物理信息。正式判断前要确认端子、铜厚、孔铜厚、实际电流和散热条件。软件对照不等同于实板验证。

## 信号与电路

按 `Ctrl+K` 查找 42 个内置实验，可以直接搜 `I2C`、`STM32` 或「低通」。也可单击「信号与电路」或按 `Ctrl+L`。从「样例」选「RC 充电」，运行分析，黄色曲线显示电容电压，约 1 ms 时升至 2.09 V。还可以测试分压、二极管、MOS 管、运放、滤波、PWM、三相桥、ADC、UART、SPI、I²C、CAN 和 RS-485。

打开 [SF-01 信号工程](examples/SF-01-signals.sform)，进入「信号与电路 → 工程实验」，依次载入两组 I²C 实验。4.7 kΩ 和 2.2 kΩ 两组都能收到 `A5`。看「专项检查」，前一组上升太慢，后一组在设定条件下通过。

![示波器分开显示总线电压、上拉电流和接收结果](docs/i2c.png)

按 `Ctrl+Shift+R` 打开「多工况」，从当前实验选一个参数，填入 2 至 8 个数值。比如在 I²C 默认样例中比较 `1k, 2.2k, 4.7k`，三组都能收到数据，只有 2.2 kΩ 同时满足本例的灌电流和上升时间限制。

![三组上拉电阻的波形和逐项结果](docs/sweep.png)

## 高速信号、射频与天线

- [高速信号](docs/highspeed.md) 可看反射、串扰、差分偏斜和眼图。USB、以太网、DDR、PCIe、HDMI 样例用于比较信号质量，接口认证另需标准测试。
- [射频网络](docs/rf.md) 可拖入 1 至 16 端口 Touchstone 文件，查看史密斯图、损耗与群延时，或为一端口负载计算匹配元件。
- [天线](docs/antenna.md) 可比较振子、线阵和矩形贴片的方向图。内置估算随包提供，贴片三维场求解另装 openEMS。

![PCIe 样例的眼图与采样读数](docs/eye.png)

## 固件联调

按 `Ctrl+K` 选「固件联调」。内置 STM32F407、FE310、ESP32-C3 和 ESP32 四个裸机演示内核。打开 [SF-01 固件工程](examples/SF-01-firmware.sform)，在「工程实验」复算 100 nF 与 200 nF 两组。首次达到门限的时间分别约 69.31 µs 和 138.63 µs。还可断开反馈，或同时运行两颗芯片。内置模型只支持示例所用的指令和外设。Renode 和 PICSimLab 需另行安装。

## 从源码启动

需要 Python 3.11 或更新版本。发布包使用 CPython 3.11.15 x64。源码运行电路实验需要 [ngspice](docs/development.md#电路求解器)，便携包已带求解器。

```sh
python -m pip install -e ".[dev]"
python -m simulform
python -m simulform --run demo -o output/demo
python -m pytest -q -m "not external"
```

Simulform 自有代码采用 [MIT + No Capture License（MITNC-1.1）](LICENSE)。第三方组件按各自条款使用。
