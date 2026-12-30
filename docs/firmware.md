# 固件和电路一起跑

在主窗口按 `Ctrl+K`，输入 `STM32`，按回车。默认使用本地演示内核，随包提供四份自己编写的裸机程序，不需要开发板、网络或编译器。

![选取两颗芯片的反馈实验，右侧显示默认参数下的电容电压预览](library.png)

## 观察同一份程序怎样改变输出

1. 先看「专项检查」。STM32 的 PA6 输出高电平，经过 1 kΩ 电阻给 100 nF 电容充电。电压达到 1.65 V 后，PA0 读到高电平。程序收到中断，关断 PA6，拉高 PA7 表示已经响应。
2. 波形上的 A、B 游标分别标在首次输出和首次过高门限的位置。两者相隔约 **69.315 µs**。勾选 `V(IN)` 和 `V(ACK)`，逐行单击「事件」，可区分过门限、输入翻转和固件响应。滚轮放大时间轴。
3. 点「保留对比」，将对地电容改为 `200n`，按 `F5`。程序没变，充电时间增至约 **138.629 µs**，第一次输出高电平变长。再把电容改回 `100n`，将「输入反馈」改为「断开」。电容继续充电，程序一直等不到中断，响应次数为零。
4. 把同步步长由 `500n` 减到 `250n` 再跑。比较输出脉宽与漏采区间。过门限的模拟时刻与下一次送入芯片的采样时刻分开记录。

![STM32 程序控制电容充放电，绿色是输出，黄色是电容电压，下方是电阻电流](firmware.png)

打开 [SF-01 固件工程](../examples/SF-01-firmware.sform)，按 `Ctrl+K`，点「工程实验」，可以依次复算上述三组条件和下方两组双芯片实验。公式和数据见[验证记录](validation.md#固件闭环)。

## 两颗芯片同时运行

选「双芯片 · 交叉反馈」。可以分别给 A 和 B 选芯片。两份 ELF 都从复位开始运行。A 的输出经第一条 RC 到 B 的输入，B 的输出经第二条 RC 回到 A。每颗芯片按自己的时钟执行。一次同步先处理两侧全部输出，再求出两边的电容电压，最后同时送入两个输入。双芯片实验只用内置内核和随包固件。

- **两侧就绪再更新** 在同步点检查两个比较器。两侧都高才送高，两侧都低才送低，否则保持原状态。这是额外的理想 C 元件。默认 A 为 STM32F407，B 为 ESP32-C3，两个电容分别为 100 nF、90 nF，500 µs 内各响应 5 次。
- **交叉直连** 去掉该元件。第二条 RC 先到门限，A 收到中断并关断自己的输出，第一条 RC 还没充到门限。B 一直等不到上升沿，响应次数为 0。此例专门展示电路导致的程序停滞。
- **断开输入** 可单独切断任一方向，在事件表查找哪一侧先失去响应。检查项判定首次响应和采样，后续是否持续工作要结合响应次数和事件。两侧时序很接近时应继续减小步长。

「添加走线」可分别选一段 PCB 导线，把其电阻和电容计入对应通道。外加 RC 参数应排除已计入的走线贡献。这里使用一阶慢沿模型，忽略走线电感、串扰和驱动限流。示例的引脚映射由实验定义，打开任意板图不会自动为器件加载程序。

## 支持的芯片和范围

| 模板 | 输出 / 输入 / 响应 | 已测试的时间与中断路径 | 可选外部引擎 |
|---|---|---|---|
| STM32F407 | PA6 / PA0 / PA7 | Thumb，SysTick、EXTI0、NVIC | Renode |
| FE310 | GPIO16 / GPIO18 / GPIO17 | RV32，CLINT、GPIO、PLIC 26 | Renode |
| ESP32-C3 | GPIO18 / GPIO4 / GPIO19 | RV32，cycle 计时、GPIO 中断矩阵 | PICSimLab 的 QEMU |
| ESP32 | GPIO2 / GPIO4 / GPIO18 | Xtensa LX6，CCOUNT 计时、GPIO 中断 | PICSimLab 的 QEMU |

演示内核只解释配套程序用到的指令和寄存器。STM32、FE310 每条指令 10 ns，ESP 两款为 8 ns。STM32 样例的 SysTick 按 72 MHz，FE310 的 CLINT 按 62 MHz，ESP32-C3 的 cycle 计数按虚拟纳秒，LX6 的 CCOUNT 按 40 MHz。没有外设总线争用、实际中断入栈时延和缓存，ESP 只运行一个核。上述频率用于对照模型，不能当作实物时钟。未实现通用 SDK、完整 RTOS、Wi-Fi、真实射频或外设全覆盖。

可在单芯片模式「载入 ELF」。只读入对应架构、小端 32 位、独立执行、程序段位于给定闪存或 IRAM、无需动态装载的裸机映像，最大 2 MB。程序段基址依次为 `0x08000000`、`0x20400000`、`0x40380000`、`0x40080000`。参照 [示例源文件](../examples/firmware/stm32f407.S) 和 [链接脚本](../examples/firmware/tiny.ld) 使用固定引脚。保存到工程时嵌入映像及 SHA-256。外部模拟器也使用这一输入约束。只加载可信来源的程序。输入检查和子进程都不能替代操作系统隔离。

## 可选外部模拟器

默认模式已可运行上面的实验。想用完整度更高的指令模型复核时，再按系统选择 [Renode 1.17.1](https://github.com/renode/renode/releases/tag/v1.17.1) 或 [PICSimLab 0.9.3](https://github.com/lcgamboa/picsimlab/releases/tag/v0.9.3)。这两个项目各自发布和授权。在可写的便携目录启动程序，点「分析工具 → 仿真组件与自检 → 安装离线包」，选择下面对应的官方压缩包。安装后点该行的自检按钮。也可以把官方包放到便携目录，在该目录运行对应命令。安装命令只校验并解包本地文件，不连接网络、不写系统安装目录，不覆盖已有的模拟器。

Windows x64 使用 [Renode ZIP](https://github.com/renode/renode/releases/download/v1.17.1/renode-1.17.1.windows-portable.zip) 和 [PICSimLab ZIP](https://github.com/lcgamboa/picsimlab/releases/download/v0.9.3/PICSimLab_0.9.3_260920_win64.zip)。

```powershell
.\Simulform-cli.exe --install-engine renode-1.17.1.windows-portable.zip
.\Simulform-cli.exe --install-engine PICSimLab_0.9.3_260920_win64.zip
.\Simulform-cli.exe --signal examples/firmware/stm32f407-external.json -o output/renode
.\Simulform-cli.exe --signal examples/firmware/esp32c3-external.json -o output/picsimlab
```

Linux x86-64 使用 [Renode tar.gz](https://github.com/renode/renode/releases/download/v1.17.1/renode-1.17.1.linux-portable.tar.gz) 和 [PICSimLab DEB](https://github.com/lcgamboa/picsimlab/releases/download/v0.9.3/PICSimLab_0.9.3_260920_Ubuntu_22.04.5_LTS_amd64.deb)。后者需要 `dpkg-deb` 解包，运行依赖 `libfdt1` 和系统共享库。

```sh
./simulform --install-engine renode-1.17.1.linux-portable.tar.gz
./simulform --install-engine PICSimLab_0.9.3_260920_Ubuntu_22.04.5_LTS_amd64.deb
./simulform --signal examples/firmware/stm32f407-external.json -o output/renode
./simulform --signal examples/firmware/esp32c3-external.json -o output/picsimlab
```

也可设置环境变量 `SIMULFORM_RENODE` 为可执行文件的绝对路径，`SIMULFORM_PICSIMLAB` 为解压后安装根目录的绝对路径，再启动程序。在「虚拟芯片」选择引擎。找不到引擎时会明确报错。外部引擎记录输入注入和输出寄存器写入，ACK 表示固件确认响应。内置内核还能记录进入中断的时间。

Renode 使用本地平台描述，略去联网加载的寄存器注释。FE310 的 [SiFive_GPIO](https://github.com/renode/renode-infrastructure/blob/137582ff0564c25f0bf3ea24870018c87a66f88c/src/Emulator/Peripherals/Peripherals/GPIOPort/SiFive_GPIO.cs) 对输入脚有写入限制。适配器在虚拟 CPU 暂停时短暂开启模型写权限，调用 GPIO 输入，恢复并核对原配置。ESP 经 [PICSimLab 的 QEMU 接口](https://github.com/lcgamboa/picsimlab/blob/v0.9.3/src/sim_backend/qemu.h) 在独立进程运行，记录同步回调的最大时钟偏差。翻译缓存设为 16 MiB，避免在这组片内存程序上预留过大的缓存。仿真终止时关闭该进程。

命令输出目录中的 `signals.html` 是离线报告，`events.csv` 给出时间线，`waveforms.csv` 是波形，`capture.json` 记录模型、参数和校验值。`experiment.json` 可导入重算。
