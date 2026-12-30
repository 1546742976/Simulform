# 高速信号实操与校核

要看**反射**，先跑 TDR。要查**旁边的线受了多大干扰**，跑串扰。要查**差分两根线谁先到**，跑偏斜。要判断**接收端还能否分清 0 和 1**，看眼图。所有阈值用于设计对比，接口样例没有执行协议认证。

## 跑一个能看见区别的例子

1. 打开 [SF-01 高速信号工程](../examples/highspeed/SF-01-highspeed.sform)，进入信号实验。在“工程实验”选一项，按 `F5`。从空白工程也可按 `Ctrl+K`，搜索 `TDR`、`串扰` 或 `眼图`。
2. 先跑“串扰 · 间距 0.15 mm”。看“专项检查”，远端峰值约 114 mV，超过本例自定的 100 mV。点“保留对比”，把铜边间距改到 0.60 mm 再跑，远端峰值降到约 30 mV。
3. 再跑“眼图 · 理想匹配线”。切到“眼图”，一位占用的时间称为 1 UI。1 Gb/s 时 1 UI 是 1 ns。理想匹配线可采样窗口约为 1 UI，加 300 ps 峰峰值正弦抖动后约为 0.70 UI。
4. 看“眼图 · 提前到 2% 采样”。127 位中有 6 位读错，当前采样位置的有效开口归零。改回 50% 再算，查看采样错误、眼高、眼宽和门限裕量。图上两个位宽用于看清前后翻转。拖动游标能查看该相位的判错位数，图上方的眼高和眼宽仍按参数中设定的采样相位计算。
5. 工程最后 4 项使用 SF-01 上实际选中的 SDA 和 SCL 走线。激励是人为施加的测试信号。换自己的板时，先核对介质、层厚、铜厚及参考地，再用“走线”重新选焊盘。

工程共 14 个实验，特意保留了过密布线、超出偏斜预算、错误采样相位三个失败示例。计算成功只说明得到了一组结果。请继续看“专项检查”和“模型说明”。

在源码根目录批量复算可用以下命令。Windows 发布版用 `.\Simulform-cli.exe`，Linux 发布版用 `./simulform` 替换 `python -m simulform`。

```sh
python -m simulform --signal project --design examples/highspeed/SF-01-highspeed.sform -o result/si
python -m simulform --signal examples/highspeed/ideal-450ps.json -o result/known-line
python -m simulform --signal pcie -o result/pcie
python -m simulform --lab eye
```

每项结果的 `capture.json` 保留读数、模型说明、线路参数和检查结果。`channel.csv` 是复数频响，`eye.csv` 是折叠波形。`experiment.json` 可重新导入。带板图走线的实验需打开同一工程，以便按焊盘名重建路径。

眼图游标和 `eye.csv` 同时保留等间距的相位、原始波形采样点和指定采样时刻，行间距随相位变化。复算时请读取首列 `phase_ui`。按 `events.csv` 中的发送位 `logic` 区分高低电平。第一个位宽中第 i 列波形对应第 i 位，从 1 UI 开始对应下一位，2 UI 处再前进一位，末尾循环到首位。即使接收电压越过门限，分组仍跟随发送位。

## 选通道与速率

| 实验键 | 电气模型 | 默认速率 | 单端或差分阻抗 | 开路源峰峰值 | 10%–90% 边沿 | 默认眼高 / 眼宽 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `eye` | 通用 NRZ 单端 | 1 Gb/s | 50 Ω | 2.0 V | 150 ps | 0.971 V / 0.949 UI |
| `usb` | [USB 2.0 HS](https://e2e.ti.com/cfs-file/__key/communityserver-discussions-components-files/791/Universal-Serial-Bus-Specification.pdf#page=157) 差分 | 480 Mb/s | 90 Ω | 1.6 V | 500 ps | 0.785 V / 0.950 UI |
| `ethernet` | [1000BASE-X](https://docs.amd.com/api/khub/documents/IvL2L8dBLCWQ7J28syaOOA/content#page=23) 串行差分 | 1.25 Gb/s | 100 Ω | 1.6 V | 120 ps | 0.773 V / 0.950 UI |
| `ddr` | [DDR4-3200](https://www.micron.com/products/memory/dram-components/ddr4-sdram) 单根 DQ | 3200 MT/s | 40 Ω | 1.2 V | 55 ps | 0.560 V / 0.949 UI |
| `pcie` | [PCIe 3.0](https://pcisig.com/what-bit-rate-pcie-30-and-how-does-it-compare-prior-generations-pcie) 一条差分通道 | 8 GT/s | 85 Ω | 1.6 V | 25 ps | 0.690 V / 0.948 UI |
| `hdmi` | [HDMI 2.0](https://www.ti.com/lit/ug/tidue62/tidue62.pdf#page=2) 一对 TMDS 数据线 | 6 Gb/s | 100 Ω | 1.6 V | 35 ps | 0.712 V / 0.948 UI |

表中资料用于核对速率。阻抗、驱动器、门限与边沿都是可编辑的设计设定。默认源阻和负载均等于对应阻抗，DDR 偏置及门限为 0.6 V，其余为 0 V。默认通道长 100 mm，有效介电常数 3.5，直流电阻 0.1 Ω，1 GHz 导体衰减 2 dB/m，损耗角正切 0.015。每位采 48 点，随机抖动 RMS 为 0.005 UI，正弦抖动峰峰值为 0.03 UI，每个码型周期有 5 个正弦周期，种子 17。

- 改速率时，边沿和抖动仍按秒保存。希望保持相同 UI 占比时，请同步换算这两项。每个边沿少于 3 个采样点会告警。先加倍每位采样数，比较眼宽和眼高。
- 电气激励都是二电平周期码。USB 不含 NRZI、位填充与认证模板。1000BASE-X 只取串行线速，未生成帧和 8b/10b 码组，也不模拟双绞线 1000BASE-T。DDR 不含 DQS 训练与读写切换。PCIe 不含均衡、隔直、链路训练和编码。HDMI 不含视频编码与多通道同步。
- 差分眼图中的 `rs`、`rl` 是两线之间的总等效阻抗，使用两侧各半电阻的对称激励。串扰和偏斜中的 `rs`、`rl` 是每根线各自对地的阻抗。`V(SRC)` 是开路电压，理想匹配时负载只有开路幅度的一半。`I(TX)` 取流入线路为正，`I(RX)` 取流入负载为正。接收采样噪声只加到 `V(RX)`，电流用加噪前的实际线路电压计算。

### 直接用立创专业版或 Altium 板图

先按[快速上手](quickstart.md)加载 PCB。在实验的“走线”里选源焊盘、终点和参考网络。`tdr`、`eye` 和 `ddr` 选 `LINE`。其他实验选 `P` 和 `N`，方向均从驱动端到接收端。串扰中的 P 为激励线，N 为受扰线。选中板图后，路径替代手填几何，眼图仍使用填入的频变损耗。

- 只把同层、同向、等宽、同介质且共用参考层的平行区间当成耦合线。重叠长度至少 0.05 mm，铜边间距不超过到参考层净距的 25 倍。冲突时优先较近的区间。其余走线保留各自的长度、单线阻抗、延时及直流电阻。过孔只计串联电阻。
- “自动判断耦合”在快速模式找不到有效区间时，会提示并按两条独立线估算。要求耦合段、精确模式、串扰和偏斜实验都会明确报错。精确模式对耦合截面使用至少 26 的网格密度。
- 参考地覆盖不连续时，`return_LINE`、`return_P` 或 `return_N` 会提示回流风险。精确模式会拒绝关键参考资料缺失或覆盖缺口过大的路径。分支、焊盘寄生、拐角耦合、回流绕行与过孔高频效应未纳入该模型。

### 改用 Touchstone 测量数据

在六种眼图中加载完整的二端口或四端口通道文件，保留收发参数。此时不再套用板图或手填通道。也可直接导入[合成的 450 ps 无损线](../examples/highspeed/ideal-450ps.json)，检查传播时间与 1 V 眼高。

1. 二端口按 1 → 2。四端口按文件选择 1+/2− → 3+/4− 或 1+/3− → 2+/4−。混模文件按已声明的两路差模端口，其他共模端口匹配。
2. 至少需要三个频点，频段应覆盖线速的 1/4 至 1/2。这只是最低门槛。请尽量覆盖直流和主要边沿频谱。若文件缺直流，用首个频点去延时后的实部估计。超过文件频段时，在最高频率前 10% 做半余弦渐降，频带外取零。隔直通道要提供真实的低频响应。
3. 用有足够传输幅度的相邻 S21 相位斜率中位数估计延时，先去延时，再做复数线性插值并恢复传播相位。如频点稀疏导致相位绕回，改填已知的“文件传播时间”或提供更密的扫频。该设置用于对齐与插值，不会另加一段传输线。
4. 固定实参考阻抗时，两端反射和双向传输均进入加载计算。对文件里的全部端口检查无源性，最大奇异值超过 1.000001 会告警，超过 1.1 会拒绝。文件声明参考值为占位符时，只按原校准线匹配使用波比，忽略手填端接，省略电流和功率波无源性判定。请保留原始文件中的校准注释。

## 怎样核对数值

### TDR 阶跃反射

`tdr` 沿线路逐次传播有限斜率的线性阶跃，在各阻抗变化处计算反射和透射。手填均匀线的传播时间为 `t = 长度 × √εeff / c`，端接反射系数为 `Γ = (RL − Z0) / (RL + Z0)`。板图模式把每段直流电阻各半放在段首、段尾，保留阻抗台阶。边沿时间取全幅上升时间，达到首段往返时间时不再报告可分离的初始阻抗。

默认开路源 1 V，源阻抗与线路均为 50 Ω，线长 150 mm，εeff 为 4。单程 1.00069 ns，首个负载回波从发射起算约 2.00138 ns 后返回。匹配时没有回波。

| 端接 | Γ | 负载稳态电压 | 负载稳态电流 | `V(BACK)` 首次变化 |
| --- | ---: | ---: | ---: | ---: |
| 50 Ω | 0 | 0.500 V | 10.00 mA | 0 |
| 开路 | +1 | 1.000 V | 0 | +0.500 V |
| 短路 | −1 | 0 | 20.00 mA | −0.500 V |
| 100 Ω | +1/3 | 0.667 V | 6.67 mA | +0.167 V |

`V(BACK)` 是朝驱动器返回的电压波。改变源阻抗后还会有反复往返，观察窗末值与直流终值要分别查看。时间轴从仿真起点开始，事件时间标的是阶跃完成。原理可对照 [Tektronix TDR 入门](https://map-assets.tek.com/map-assets/emea/pdf-files/Tektronix-Understanding-Applying-TDR-Primer_48W-74128-0.pdf#page=7)。

### 串扰与偏斜

`xtalk` 与 `skew` 使用[对称耦合线奇偶模传输](https://eng.libretexts.org/Bookshelves/Electrical_Engineering/Electronics/Microwave_and_RF_Design_II_-_Transmission_Lines_%28Steer%29/05%3A_Coupled_Lines_and_Applications/5.05%3A_Symmetric_Coupled_Transmission_Lines)。对入选的每段求二维截面，分别传播同相和反相信号，再还原两根线的电压和电流。差分阻抗为 `2 Zodd`，共模阻抗为 `Zeven / 2`。多段线路显示最长平行段的阻抗，实际计算级联全部区间。自动端接可取每线 `√(Zeven × Zodd)` 或 `Zodd`。

激励为半余弦全幅边沿。用周期响应截取一次跳变，起始残差超过开路源的 0.1% 会告警。未加入额外频变损耗。串扰峰值包含后续反射。偏斜为 N 与 P 各自 50% 电平首次正确方向穿越的时间差，正值表示 N 较晚。`V(CM)` 为接收端平均电压相对初始稳态的变化。

### 眼图、损耗和抖动

- [PRBS7 与 PRBS9](https://www.intel.com/programmable/technical-pdfs/683217.pdf#page=72) 各使用完整的 127 位或 511 位周期，另有交替码、连续 8 个 0 与 8 个 1 的码型。用高斯累积分布生成边沿，在每个跳变时刻加正弦和高斯随机抖动。若偏移达到 0.5 UI，停止计算并提示核对输入。
- 每段总串联阻抗为 `Z = Rdc + Z0 · [jωτ + (1+j) · ln(10)/10 · A · L · √(f/1 GHz)]`，总并联导纳为 `Y = (j + tanδ) · ωτ / Z0`。其中 τ 是无损单程延时，A 是 1 GHz 导体衰减的 dB/m 数值，L 以米计。按传输线矩阵级联，频域求解周期稳态，再反变换。该损耗近似未拟合完整的材料色散。
- 频响中的电压比以开路源为分母。理想匹配无损线为 −6.021 dB，而散射参数 S21 为 0 dB。输入反射系数按源阻抗作参考。串扰频响取远端受扰线电压比，偏斜频响使用无发射偏斜的纯差模激励。
- 按传播时间对齐。每一位在指定采样相位读值，最低的 1 减最高的 0 得眼高。围绕此相位求所有位都满足门限的连续交集，在线性插值的原始采样点间定位眼宽边界，限制在 0–1 UI 内。任何一位错判或恰好落在门限上，开口归零。
- 在每个预期跳变的 ±0.5 UI 内查找唯一同向穿越，报告时间误差峰峰值和标准差。另计缺失、重复和多余穿越。数值包含码间干扰，不单独分解抖动来源。有限码型和固定种子便于复算，不能外推长期误码率。

## 验证记录

可复算的断言见 [tests/test_si.py](https://github.com/1546742976/Simulform/blob/main/tests/test_si.py)。运行 `python -m pytest tests/test_si.py -q`。无 ngspice 或外部实板文件时，只跳过依赖相应输入的测试。

| 对照 | 结果与边界 |
| --- | --- |
| ngspice 无损传输线 T 元件，1 ps 步长 | 源阻 / 线阻抗 / 负载四组为 50/50/50、30/62/150、70/60/1000、50/50/0.01 Ω。全波形对照要求两端电压误差均小于 0.5 mV，负载电流误差小于 2 µA |
| [FYSA 汇总的 Cohn 薄带线参考](https://github.com/anarthrous-eda/FYSA/blob/d1651cdd9b73a904280d78df822d18f9eeb9bd7b/docs/validation.md) | 宽 0.4 mm，间距 0.1 mm，上下各 0.5 mm，厚度 0，εr 3.5。网格 40 求得偶模 75.459 Ω、奇模 40.446 Ω，参考 75.581 Ω、40.646 Ω。两项误差均小于 0.5%，几何均值端接时远端串扰小于 10⁻¹⁰ V |
| 默认外层微带，网格密度由 18 加倍到 36 | 差分阻抗 89.823 → 90.108 Ω，近端串扰 25.577 → 25.478 mV，远端 113.909 → 113.853 mV。N 晚发 60 ps 时接收偏斜约 59.985 ps，对称零偏斜时共模变化小于 10⁻¹⁰ V |
| PRBS7 理想匹配与正弦抖动 | 清除损耗、抖动和噪声后眼高 1 V，眼宽约 1 UI。仅加 300 ps 正弦抖动，测得约 300.058 ps，眼宽 0.69994 UI。六个默认模板的每位采样数从 48 提高到 96，眼高与眼宽变化分别小于 0.003 V 与 0.003 UI |
| [Loop0 充电板](https://github.com/Het-Bhavsar/loop0/tree/2decccd0bcca7d2fabbeae3828787dd5160bf469/hardware) 立创专业版与 AD 两种文件 | 采用[同一工况](../examples/loop0-cases.json)，SDA 为 U1.32 → U4.8，SCL 为 U1.30 → U4.9。两份板图的 SDA 单程延时均约 84.024 ps，识别平行段 11.500 mm。按默认串扰测试得到近端 28.342 mV、远端 18.226 mV。参考地有缺口，两者均告警。强制施加高速激励只用于核对导入一致性 |
| [FYSA 收录的实测 FR-4 通道](https://github.com/anarthrous-eda/FYSA/tree/d1651cdd9b73a904280d78df822d18f9eeb9bd7b/ExampleDesigns/Validation_FR4_Microstrip) | [Ziad Hatab 的 mTRL 测量](https://github.com/ZiadHatab/SMA-PCB-mTRL-kit)中，窄段长 20 mm、宽 0.880 mm，两侧参考线宽 2.941 mm。279 点覆盖 100 MHz–14 GHz。保留原校准，0.5 GHz 的两倍电压传输比与文件 S21 复数误差小于 10⁻¹²。用该文件模拟默认 1 Gb/s 通道得到 128.73 ps 延时、0.984 V 眼高、0.950 UI 眼宽。实测的是频域参数，眼图由模型计算 |

外部夹具使用 `.work/boards/Loop0.epro2`、`.work/boards/Loop0_Charger_Board.PcbDoc` 与 `.work/upstream/FYSA/ExampleDesigns/Validation_FR4_Microstrip/reference/line_90ohm_step.s2p`。最后一份文件的 SHA-256 为 `4eed53db7863527e950bb9c7e2c4dea30f0374deccbc49f98b7f4bb86c6bb9c4`。归档中的 `R 50` 是占位值。

实现过程参考了 [PyBERT](https://github.com/capn-freako/PyBERT) 的链路仿真流程、[SignalIntegrity](https://github.com/Nubis-Communications/SignalIntegrity) 的波形与眼图分析，以及 [scikit-rf 的低频外推示例](https://scikit-rf.readthedocs.io/en/latest/examples/networktheory/DC%20Extrapolation%20for%20Time%20Domain%20.html)。这里的求解器、参数接口和测试用 Simulform 自身的代码实现，不调用这些项目运行。
