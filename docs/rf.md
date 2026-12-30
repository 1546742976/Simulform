# 射频走线、S 参数与 L 型匹配

在信号实验的「射频」分组选实验。已有网络文件可用「导入」直接打开，匹配负载时先选「L 型匹配 · 负载」，再选「导入 S 参数」。所有样例均可离线运行。

| 想看什么 | 打开哪个文件 | 核对读数 |
| --- | --- | --- |
| 低通滤波器 | [lowpass.s2p](../examples/rf/lowpass.s2p) | 50 Ω、1 GHz，S21 插入损耗和 S11 回波损耗都是 3.0103 dB |
| 25 Ω 负载 | [load.s1p](../examples/rf/load.s1p) | 按反射读出 25 Ω、驻波比 2。用 1 GHz 正支匹配，串联 3.9789 nH、源侧并联 3.1831 pF |
| 两根不同延时的传输线 | [pair.s4p](../examples/rf/pair.s4p) | 1→3 为 250 ps，2→4 为 260 ps。默认的 1→2 是近端耦合 |
| 同一网络的差模和共模 | [mixed.ts](../examples/rf/mixed.ts) | 差模 1→2 的群延时为 255 ps。改为「还原单端」可回到四根单端引脚 |
| FR-4 宽窄台阶 | [fr4-step.json](../examples/rf/fr4-step.json) | 20 mm 窄线，100 MHz 至 14 GHz，两个台阶。参考面和公开实测对齐 |

这些样例是公式生成的网络和仿真配置。公开测量数据仅在下文的独立验证中使用。

在已安装项目的 Windows 或 Linux 环境下，从仓库根目录运行。

```sh
python -m simulform --signal examples/rf/lowpass.s2p -o output/rf/lowpass
python -m simulform --signal examples/rf/mixed.ts -o output/rf/mixed
python -m simulform --signal rfmatch -o output/rf/match
python -m simulform --signal rfline -o output/rf/line
python -m simulform --signal examples/rf/fr4-step.json -o output/rf/step
```

打开输出目录的 `signals.html`。`waveforms.csv` 保存复数通道，`rf.csv` 保存当前端口对的逐频读数，`experiment.json` 可用于复算。完整网络可导出 `network.sNp`。有实数参考和反射数据时，同时生成 `smith.svg`。

## 比较多个工况

先选一个参数，输入 2 至 8 个值。每个工况只改变这一项，其余设置和原文件相同。可用 `--sweep list` 查看当前模式和附件下可扫的参数。命令行输出请使用空目录。

```sh
python -m simulform --signal rfline --sweep length_mm=30mm,60mm,90mm -o output/rf/lengths
python -m simulform --signal rfmatch --sweep power=5mW,10mW,20mW -o output/rf/power
python -m simulform --signal examples/rf/mixed.ts --sweep delay_in=0ps,50ps,100ps -o output/rf/deembed
python -m simulform --signal examples/rf/pair.s4p --sweep out_port=2,3,4 -o output/rf/ports
```

打开 `sweep.html` 比较曲线和表格。用 `sweep.csv` 核对未取整的指标，逐组的 `case-01/experiment.json` 等文件可独立复算。

| 扫描量 | 在 1 GHz 核对什么 |
| --- | --- |
| 线长 30、60、90 mm | 走线相位延迟约为 177.71、355.41、533.12 ps。群延时还受反射和色散影响 |
| 可用源功率 5、10、20 mW | 理想匹配下负载得到同样的功率。S11 是比值，三条曲线重合 |
| 输入去嵌 0、50、100 ps | SDD21 群延时为 255、205、155 ps。只移除相位，幅值保持一致 |
| 从端口 1 到端口 2、3、4 | S21、S31 群延时分别为 40、250 ps。S41 为零，群延时留空 |

数值可按栏位直接填写，也可带明确单位。起始频率 `100MHz` 和 `0.1GHz` 等价，线宽 `1000µm` 等于 `1mm`，功率 `0.01W` 等于 `10mW`。扫频点与匹配频率需落在所选数据范围内。导入实测负载后，设置「匹配频率」时请核对实测频带，程序不外推。

## 文件和端口

- 按 [IBIS Touchstone 2.1 规范](https://ibis.org/touchstone_ver2.1/touchstone_ver2_1.pdf) 读取 1.x、2.0、2.1 的 **S 参数**。支持 `.s1p` 至 `.s16p` 和带版本头的 `.ts`，频率单位 Hz、kHz、MHz、GHz，数据格式 RI、MA、DB，角度用度。支持分行矩阵、Full、Upper、Lower、逐端口实数参考和混模顺序。噪声段只做格式检查。Z、Y、H、G 参数请先转换成 S。
- 一个文件最多 10,000,000 字节、100,000 个频点、500,000 个复数系数。频率严格递增，直流点可在第一行。图表和逐频 CSV 使用正频率，完整网络重新导出时保留原有直流点。只有直流的网络无法作频率图。逐端口参考为 1 µΩ 至 1 GΩ 之间的正实数。带有冲突、复数或随频率变化的端口阻抗注释时中止并提示。
- 支持 scikit-rf 的 `write_z0=True` 导出格式。1.x 文件选项行以空的 `R` 结尾时，每个网络样点后必须紧跟一行 `! Port Impedance`，每个端口写一对实部、虚部。只有各点的参考保持相同且虚部为零时才采用。重新导出多个不同参考时，改用 2.0 的 `[Reference]`。
- `S21` 表示从端口 1 激励、端口 2 接收。其他端口都按各自参考阻抗终接。1.x 双端口文件的四列顺序是 S11、S21、S12、S22。2.x 双端口文件需给出 `[Two-Port Data Order]`。三端口及以上按行排列。三角矩阵按互易对称补全。
- 独立的 `s21.s1p` 和 `s12.s1p` 按文件名自动作为单列传输处理。其他名字的单列传输文件可手动选「仅传输」。缺少反射和其余系数时，禁用输入阻抗、史密斯图、无源性检验和双端口导出。单列数据无法说明整个双端口的行为。
- 混模默认 `auto`，按 `1,2 3,4` 依次配对。请核对探头接线，若输入在 1、3，输出在 2、4，请改填 `1,3 2,4`。每对正脚在前。变换后的顺序为所有差模、所有共模、剩余单端。每对的功率波按差、和分别除以 √2，端口参考分别为单端值的 2 倍和 1/2。若同一对的两个参考不等，先重归一到共同实数参考。`SDD21` 代表差模输入到差模输出，`SCD21` 代表差模输入到共模输出。双端口只能组成一对差分线，此时默认传输项 `SCD11` 为同一对的差模到共模转换。其 `insertion_loss_db` 列表示模式转换衰减。混模文件按 `[Mixed-Mode Order]` 原顺序读取，`[Reference]` 仍按物理单端端口排列。
- 重归一化直接变换入射波与出射波，可处理理想直通或开路。先变换物理单端参考，再按所选模式配对。最后在当前输入和输出端口移动参考面。正数去除匹配无损线的**单程**延时，负数增加延时。`Sij` 乘以 `exp(+j 2π f (τi + τj))`，反射经过两次同一个端口。这个操作只修正相位，夹具损耗和夹具失配仍保留。
- 对于 mTRL 校准文件，请查清校准面和实际参考阻抗。识别到 `placeholder`、`do not renormalise` 等占位注释时，保留原波幅比和说明，禁用从占位值推算物理阻抗、功率波无源性和改变参考。其他来源的文件若误填 `R 50` 且无相关注释，软件无法自动判定。

读取文件时，电路样例的扫频设置不参与计算。读数频率取最近的正频点，设为 0 时取中间样点。频点之间的峰谷需要加密原始扫描才能发现。

## 怎样看结果

**回波和传输**。输入反射系数为 Γ。回波损耗为 `−20 log10 |Γ|`，插入损耗为 `−20 log10 |Sji|`。波形图画的是幅值 dB，和损耗的符号相反。固定实数参考时，输入阻抗为 `Z₀(1+Γ)/(1−Γ)`。驻波比为 `(1+|Γ|)/(1−|Γ|)`，适用于 `|Γ| < 1`。开路极限、零幅度对应的无限损耗、无法定义的量在 `rf.csv` 留空。

**群延时**。将传输相位展开后，取它对角频率的负导数。非均匀扫频按实际间距求导。孤立点及幅值不超过 −160 dB 的点留空，避免跨过传输零点求导。相邻点之间的相位变化接近半圈会提示加密采样。若中间漏掉整圈，单凭文件无法还原。对于有已知长度的走线模型，间隔达到准静态传播相位的 0.45 圈时，先移除这段线性相位，对残余相位求导，再加回已知传播延迟。实测文件未代入此假设。

**移动参考面**。修改去嵌延时时，图表和群延时会在原采样展开结果上叠加指定的相位变化。比如频率每隔 1 GHz 采一点，输入去嵌填 −1 ns 会使 S21 群延时增加 1 ns，传输相位每隔一点多转 −360°，输入反射相位多转 −720°。波形 CSV 保留主值相角，单看这一列看不出整圈变化。保存实验到工程可保留原文件和去嵌参数，单独导出的 Touchstone 仅含移动参考面后的复数样点。

**能量检查**。对完整、固定实数参考的功率波矩阵，逐频检查最大奇异值。超过 1.000001 的样点会提示并保留原值。互易性使用 `max |Sij−Sji|`。这些数值仅覆盖实际采样点，不能证明因果性、稳定性或接口合规。相关背景见 [NIST 微波电路理论](https://www.nist.gov/system/files/documents/2017/05/09/MicrowaveCircuitTheory-proof.pdf)。

**L 型匹配**。负载可以是串联 RLC 或一个实测反射文件。自动模式要求目标频点的负载电阻为正。低电阻时先串联电抗，把电导调到 `1/Z₀`，再从源侧并联补偿。高电阻时先在负载侧并联，再串联补偿。正支、负支对应两种代数解，实际用 L 或 C 取决于负载。元件 Q 为 0 时使用理想元件，非零时按目标频点的 `|X|/Q` 加入固定串联电阻。自动解按理想元件求得，有限 Q 需要再看实际回波和功耗。源内阻等于参考阻抗，负载所得功率、匹配网络损耗和反射功率之和等于可用源功率。导出的是匹配网络接上负载后的单端口响应。

## 走线模型

「走线 · 双端口」可以选取同一网络的两个焊盘和独立参考平面。程序沿 PCB 路径提取线长、线宽、层叠、铜厚、电阻率及过孔，再按经过的先后次序级联各段。选择路径后，手动几何和电阻率不参与计算。温度取自 PCB 工况。没有选路径时，可手动指定微带、带状线或特性阻抗。

1. 微带有 Hammerstad–Jensen 解析截面和二维静电截面两种。带状线取上下两侧净间距做二维求解。特性阻抗指定模式使用均匀介质传播速度。无损、无色散、50 Ω 终接的 50 Ω 线满足 `S11=0` 和 `S21=exp(−j2πfℓ√εr/c)`。
2. 以给定频率的介电常数和损耗角正切为锚点，在 1 kHz 至 1 THz 间采用对数分布弛豫近似。保持静态截面的填充系数，外层微带按适用区间加入 Kirschning–Jansen 几何色散。介质厚度超过自由空间波长的 1/10 时，几何项按频率上限估算并提示，材料和传播使用实际频率。这一处理让加宽扫频范围时，低频段原有的色散预测保持不变。导体损耗由直流电阻、趋肤深度和粗糙度修正近似。带状线的导体损耗按等宽导体估算。参考 [Qucs 微带线公式](https://qucs.github.io/tech/node75.html) 和 [scikit-rf MLine 参数说明](https://scikit-rf.readthedocs.io/en/latest/api/media/generated/skrf.media.mline.MLine.html)。
3. 由每米串联阻抗 `Z′=R+jωL`、并联导纳 `Y′=G+jωC` 计算特性阻抗 `√(Z′/Y′)` 与传播常数 `√(Z′Y′)`，再从每段的复传播因子求出反射和透射。传播损耗和走线相位延迟仅描述平面线段。完整端口的插入损耗和群延时还包括过渡、反射、色散及多次往返。
4. 仅同层同介质、同高度的相邻微带考虑宽度台阶的附加电感和电容。宽度比取 1.5 至 3.5，介电常数不高于 10。窄线宽度与介质厚度相差较大时提示电感近似的适用条件，详见 [Qucs 台阶公式 11.202–11.206](https://qucs.github.io/tech/node80.html)。过孔计入孔铜直流电阻。用户指定的每孔 L 与 C 使用串联电感、两端各一半并联电容的 π 网络。一个跨多层的孔只加一次寄生参数。
5. 这个分段模型忽略支路负载、辐射、高阶模、连接器及完整三维过孔回流。固定实数参考时，参考面在宽窄交界，端部宽线只用于计算台阶寄生。关闭台阶时端部宽线宽度不影响曲线。宽线 TRL 模式仅适用于手动微带，按两端宽线随频率变化的**复特性阻抗**计算行波，参考面在两端宽窄变化处。此时保留复数曲线和 CSV，关闭固定实数参考下的史密斯图、无源性检验和 Touchstone 输出。校准背景见 [multiline TRL](https://scikit-rf.readthedocs.io/en/latest/examples/metrology/Multiline%20TRL.html)。

## 公开参考验证

[验证脚本](https://github.com/1546742976/Simulform/blob/main/scripts/validate_rf.py) 输出 [完整误差、参数、下载地址和文件校验值](reference-rf.json)。测试使用公开历史测量和已有独立求解器结果。本次没有在实验室重新测量。示例和程序中没有打包第三方原始测量或求解器代码。

### 已校准的 FR-4 实测通道

[Ziad Hatab 的 SMA-PCB-mTRL-kit](https://github.com/ZiadHatab/SMA-PCB-mTRL-kit/tree/031c6947e991b8d8807231ca0fbf627c27d32279) 提供 R&S ZVA67 的 2023 年 6 月测量。[FYSA 发布的校准数据和方法](https://github.com/anarthrous-eda/FYSA/tree/d1651cdd9b73a904280d78df822d18f9eeb9bd7b/ExampleDesigns/Validation_FR4_Microstrip) 给出 279 个频点，100 MHz 至 14 GHz，步进 50 MHz。用两根宽 2.941 mm 的微带作为参考，窄段长 20 mm、宽 0.880 mm，铜厚 35 µm，介质高 1.55 mm，表面没有阻焊。文件里的 `R 50` 为占位值。

Dk 4.849、Df 0.0213 是上游在另一组宽线拟合的 1 GHz 材料数据。粗糙度取 1 µm。Simulform 没有对窄段调参。窄段是几何预测检查，宽线仅用于复查输入参数。把实测复数 `(S11+S22)/2` 与 `(S21+S12)/2` 分别作为对称模型的反射和传输参考。下表每格依次为 S11、S21 的**复数均方根误差** `√mean(|模型值−实测值|²)`，无量纲，未换算成 dB 或百分数。

| 模型 | 0.1–5 GHz | 0.1–10 GHz | 0.1–14 GHz |
| --- | --- | --- | --- |
| Simulform 二维截面，计宽度台阶 | 0.01443 / 0.00676 | 0.02895 / 0.01454 | 0.03100 / 0.01578 |
| Simulform 二维截面，仅阻抗突变 | 0.02151 / 0.05454 | 0.05453 / 0.11052 | 0.06555 / 0.14315 |
| Simulform 解析截面，计宽度台阶 | 0.01320 / 0.00701 | 0.02844 / 0.01835 | 0.03075 / 0.01880 |
| FYSA 公布的参考曲线 | 0.01465 / 0.00606 | 0.02960 / 0.01317 | 0.03358 / 0.01825 |

本例的窄线宽度与介质厚度之比为 0.568，偏离台阶电感原式的标定条件 1。宽线的有效介电常数最大相对误差为 0.558%，每厘米衰减均方根误差为 0.01390 dB。单块板的结果不能外推到其他材料、板层、连接器或频段。

### 仪器文件、公开场解和解析对照

- [gerber2ems 的 VNA 滤波器测量](https://github.com/antmicro/gerber2ems/tree/487f5478ff29cb54a08aacdbd948753000ba0773/examples/filter/vna) 含分别保存的 S11、S21，各 1001 点，100 MHz 至 6 GHz。S21 峰值位于 3.3922 GHz，插入损耗 2.1689 dB，回波损耗 13.9218 dB，群延时 2.059 ns。峰值附近连续半功率样点覆盖 3.1975 至 3.6282 GHz。S11 有 99 个样点幅度超过 1.000001，最大值 1.25837，程序保留并提示。此项核对文件读数，没有用两列数据补造反向参数。
- [FYSA 的 openEMS 公开场解](https://github.com/anarthrous-eda/FYSA/tree/d1651cdd9b73a904280d78df822d18f9eeb9bd7b/tests/data/crosscheck/openems) 提供一段无损直线。宽 0.4 mm、高 0.2 mm、长 12 mm、Dk 4.2，参考面在中心两侧各 6 mm。场解用零厚理想导体，此处用 0.01 µm 无损近似。0.1 至 30 GHz、300 点，S11 和 S21 的复数均方根误差为 0.00385、0.00635。
- [scikit-rf 1.9.0](https://github.com/scikit-rf/scikit-rf/tree/v1.9.0) 与本程序读入同六个外部 Touchstone 文件，频率及复数矩阵最大差均为 0。[四端口过孔对](https://github.com/anarthrous-eda/FYSA/blob/d1651cdd9b73a904280d78df822d18f9eeb9bd7b/tests/data/crosscheck/via_shapes/pair_via_through.s4p) 重归一到 50 Ω、转换差共模后，两步的最大差依次为 4.22×10⁻¹⁵、3.67×10⁻¹⁵。三阶低通与 scikit-rf 独立 L-C-L 级联所得 S 矩阵最大差 1.14×10⁻¹⁵ 以内。与解析传输功率 `1/(1+(f/fc)⁶)` 的最大差在 1.12×10⁻¹⁵ 以内。
- 四个随项目提供的网络用 scikit-rf 重读后，复数矩阵最大差为 0。`mixed.ts` 声明差、差、共、共排列，scikit-rf 1.9.0 读入后按每对差、共相邻排列。比较时对其行和列同时按下标 `[0, 2, 1, 3]` 还原顺序。
- 回归脚本仅为这组输入设检查线。重归一、混模和低通矩阵最大差 ≤ 10⁻¹²。二维截面含台阶的 14 GHz 复数均方根误差，S11 ≤ 0.05、S21 ≤ 0.03。无损直线的 30 GHz S21 ≤ 0.03。上述阈值不代表产品或协议的验收要求。

### 复算方法

本地测试无需外部数据。下列命令从仓库根目录运行。`--examples` 可以在独立目录重新生成自建样例。

```sh
python -m pytest -q tests/test_rf.py tests/test_rf_touchstone.py
python -m scripts.validate_rf --examples output/rf/generated
```

独立交叉验证另外使用 scikit-rf。将它及额外依赖安装到隔离目录，沿用当前项目已安装的 NumPy 和 SciPy。首次指定 `--fetch` 才会下载缺少的七份文件，按固定提交和 SHA-256 核对。之后取消 `--fetch` 即可离线复算。若已有两个仓库的原文件，也可将 `--upstream` 指向包含 `FYSA` 和 `gerber2ems` 的目录。

```sh
uv pip install --target .work/rf/site --no-deps scikit-rf==1.9.0 pandas==2.3.3 python-dateutil six pytz tzdata typing-extensions
python -m scripts.validate_rf --site .work/rf/site --upstream .work/rf/input --fetch --out output/rf/validation.json
```

### Python 接口

```python
from pathlib import Path

from simulform.signals.lab import recipe, run_lab
from simulform.signals.rf import rf_points
from simulform.signals.touchstone import attach_network, read_network, write_network

packet = attach_network(Path("examples/rf/pair.s4p"))
net = read_network(packet)
print(net.frequency[0], net.s[0, 2, 0])  # 第一个频点的 S31

experiment = recipe("touchstone")
experiment["network"] = packet
experiment["config"]["params"].update(mode="mixed", pairs="1,2 3,4")
capture = run_lab(experiment)
print(rf_points(capture)["group_delay_s"])
write_network(Path("output/rf/pair.ts"), capture)
```

`packet` 只包含 `name`、`sha256` 与 Base64 编码的 `data`。工程重新打开时直接校验并解析附件，无需回读原路径。模型内部从 `v["_network"]` 接收同一对象。`Network.s` 的数组下标依次为频点、接收端口、激励端口，Python 从 0 开始。界面端口从 1 开始。`write_network(path, capture_or_network)` 写入完成后返回实际路径，自动补齐缺少的 `.sNp` 后缀。混模、逐端口参考或指定 `.ts` 时使用 2.0 格式，否则使用常规 1.x。导出时保留完整 S 矩阵，统一为 Hz 和 RI。原注释、噪声及其他辅助块只保留在原始附件。
