# Three-terminal FET tests / 三端 FET 测试

## English

[fet_sweep.py](fet_sweep.py): with `MODE="output"` at the top of the file, Vgs is fixed and Vds is swept; with `MODE="transfer"`, Vds is fixed and Vgs is swept.
Channel definitions, test points, configuration commands and acquisition steps are written directly in each file; see [example.py](example.py) for the basics.

### Source as a voltage source

Gate→SMU1, Drain→SMU2, Source→SMU3. All three terminals use voltage-source mode.
Source is held at 0 V by default, and VS and IS are measured and saved as well:

~~~python
query("CH3, 'VS', 'IS', 1, 3")
query("SS")
query("VC3, 0.0, 0.001")  # Source at 0 V with its own 1 mA compliance.
~~~

Each terminal has independent parameters in PARAMS:

| Parameter | Default | Meaning |
|---|---|---|
| source_voltage | 0.0 | Fixed Source voltage, V |
| gate_compliance | 1e-6 | Gate current compliance, A |
| drain_compliance | 1e-3 | Drain current compliance, A |
| source_compliance | 1e-3 | Source current compliance, A |
| gate_current_range | auto | Gate autorange lower limit |
| drain_current_range | auto | Drain autorange lower limit |
| source_current_range | auto | Source autorange lower limit |

current_range is auto or a positive number (A); it is neither a fixed range nor a compliance.
The Source compliance must cover the expected return current; in compliance the actual VS may differ from the setpoint, and the raw status is kept.
Raw readings are VG/IG, VD/ID, VS/IS. Processed VGS=VG−VS, VDS=VD−VS.

Sweep paths and fixed biases are defined as Vgs/Vds. If source_voltage is changed, the program adds the Source bias to the Gate/Drain commands
so the relative voltages stay the same; the measured relative voltages are still computed from the read-back values.

### Sweep and running

`MODE` selects the mode; the turning points and fixed biases of both modes are kept in `SWEEP_SETTINGS`, so switching MODE needs no voltage edits.

| SWEEP_SETTINGS | output | transfer |
|---|---|---|
| turning_points | [0, 1] (Vds) | [-1, 1, -1] (Vgs) |
| fixed_biases | [0, 0.5, 1] (Vgs) | [0.1] (Vds) |
| STEP (shared by both modes) | 0.05 V | 0.05 V |

Shared turning points are measured once; one list holds at most 4096 points. Each fixed bias is measured as its own curve, with output off, saving and reconnection in between.
Set INST, the channels and SMU_CONNECTIONS to match the actual wiring. PREVIEW_ONLY=True only previews the relative-voltage plan;
set it to False to connect to the instrument. SHOW_RESULTS controls whether the Python figure is shown afterwards; the PNG is always saved.

~~~powershell
python measurements/smu/3terminal/fet_sweep.py
~~~

hold_time is the hold at the first point; sweep_delay is the wait before each reading (both in s). integration is IT1/2/3,
i.e. 0.1/1/10 PLC. timeout_s can be None, auto or a positive number of seconds.

### Six-variable acquisition and display

By default KXCI_PLOT=False, using DM2 + LI with the six variables VG, IG, VD, ID, VS, IS enabled explicitly.
True is kept for future hardware trials: LI the six columns first, then switch to DM1 with the swept terminal VG or VD on the x axis and IG, IS on the two y axes.
The six columns are still read and their point counts checked; a missing column or wrong count raises an error and the curve is not saved as complete.
It has not been verified that the extra buffers keep their data after the switch; matching point counts do not prove the data are valid, so check readings that are not plotted, such as ID, on the instrument.
This does not imply the instrument can acquire at most three variables in DM1.
DM1/DM2 are display and measurement selection settings; VR/VL are linear/list sweep settings; do not confuse them.
KXCI_IG_LIMITS sets the IG plot axis (None uses ±gate_compliance); the IS axis uses ±source_compliance.
To plot other variables edit XN/YA/YB directly; the unused ID axis configuration has been removed.
Python still saves the Id, log(abs(Id)), Ig triple plot; raw Is is in Excel.

Reference: KXCI manual (local `reference/manuals/4200A-KXCI-907-01D_May_2024.pdf`, not in the repository) CH (5-7),
LI (5-23) and DO (5-37 to 5-38); LI enables only the listed measurements.

### Output and interruption

Each run saves an Excel workbook and PNG with a run number. The workbook contains:

- Raw: CurveIndex, point index, commanded Vgs/Vds/Vs, voltages and currents of the three terminals, status, VGS/VDS.
- Curves: bias, start/end time, completed/failed/interrupted, point count, number of points in compliance on any channel.
- SweepPlan: all commanded points of every curve and the Source bias.
- Parameters: instrument, wiring, independent parameters of the three terminals and the Source voltage-source configuration.

The workbook is updated after every curve, so earlier data are kept on failure. A curve that was not read back completely is not saved as a completed result.
Signed currents and compliance status are kept; threshold/mobility are not extracted and nothing is normalised by area.

### Shared module roles

[points.py](../../../src/keithley4200/smu/points.py) holds the common rules for linear, segmented, logarithmic and custom lists.
[fet.py](../../../src/keithley4200/smu/fet.py) keeps the parameter checks and curve-family table structure shared by output/transfer; atomic writing reuses src/keithley4200/output.py.
The FET offline preview is in smu/preview.py and the result plots in smu/plotting.py; these functions send no instrument commands.
CH, VL, VC, timing, ranges, acquisition and the optional KXCI plot configuration are written out in the experiment file.

## 中文

[fet_sweep.py](fet_sweep.py)：文件顶部 `MODE="output"` 时固定 Vgs、扫描 Vds；`MODE="transfer"` 时固定 Vds、扫描 Vgs。
通道定义、测试点、配置命令和采集步骤直接写在各文件中；基础教学见 [example.py](example.py)。

### Source 使用电压源

Gate→SMU1，Drain→SMU2，Source→SMU3。三个端子都使用电压源模式。
Source 默认固定 0 V，并且同时测量、保存 VS 和 IS：

~~~python
query("CH3, 'VS', 'IS', 1, 3")
query("SS")
query("VC3, 0.0, 0.001")  # Source 0 V，独立限流 1 mA。
~~~

PARAMS 中各端子参数独立：

| 参数 | 默认值 | 含义 |
|---|---|---|
| source_voltage | 0.0 | Source 固定电压，V |
| gate_compliance | 1e-6 | Gate 电流限值，A |
| drain_compliance | 1e-3 | Drain 电流限值，A |
| source_compliance | 1e-3 | Source 电流限值，A |
| gate_current_range | auto | Gate 自动量程下限 |
| drain_current_range | auto | Drain 自动量程下限 |
| source_current_range | auto | Source 自动量程下限 |

current_range 可为 auto 或正数（A）；它不是固定量程，也不是 compliance。
Source 的限流需要覆盖预期回流；达到限流时实际 VS 可能偏离设定值，保留原始状态。
原始读数为 VG/IG、VD/ID、VS/IS。处理后的 VGS=VG−VS、VDS=VD−VS。

扫描路径和固定偏置按 Vgs/Vds 定义。若修改 source_voltage，程序给 Gate/Drain 指令加上 Source 偏置，
使相对电压设置保持一致；实测相对电压仍由读回值相减得到。

### 扫描与运行

`MODE` 选择模式；两种模式各自的转折点和固定偏置写在 `SWEEP_SETTINGS` 里，切换 MODE 时不用再改电压。

| SWEEP_SETTINGS | output | transfer |
|---|---|---|
| turning_points | [0, 1]（Vds） | [-1, 1, -1]（Vgs） |
| fixed_biases | [0, 0.5, 1]（Vgs） | [0.1]（Vds） |
| STEP（两种模式共用） | 0.05 V | 0.05 V |

共享转折点只测一次，单条列表最多 4096 点。每个固定偏置独立测一条曲线，期间包含关断、保存和重连。
修改 INST、通道和 SMU_CONNECTIONS 对应实际接线。PREVIEW_ONLY=True 只预览相对电压计划；
改成 False 才连接仪器。SHOW_RESULTS 控制完成后显示 Python 图，PNG 仍保存。

~~~powershell
python measurements/smu/3terminal/fet_sweep.py
~~~

hold_time 是首点保持；sweep_delay 是每点读前等待（均为 s）。integration 为 IT1/2/3，
对应 0.1/1/10 PLC。timeout_s 可为 None、auto 或正秒数。

### 六变量采集与显示

默认 KXCI_PLOT=False，使用 DM2 + LI，明确启用 VG、IG、VD、ID、VS、IS 六个变量。
保留 True 供以后实机试验：先 LI 六列，再切 DM1，横轴为扫描端 VG 或 VD，两个纵轴为 IG、IS。
仍读取并检查六列的点数，缺列或点数不符会报错，不保存为完整曲线。
尚未验证切换后额外缓冲是否保留测量；点数通过也不等于确认数据有效，实机还需核对未画出的 ID 等读数。
不能据此断言仪器在 DM1 下最多只能采集三个变量。
DM1/DM2 是显示及测量选择设置；VR/VL 是线性/列表扫描设置，不能混为一谈。
KXCI_IG_LIMITS 控制 IG 图轴（None 使用 ±gate_compliance）；IS 轴使用 ±source_compliance。
改画其他变量可直接编辑 XN/YA/YB；不再保留未参与绘图的 ID 轴配置。
Python 仍保存 Id、log(abs(Id))、Ig 三联图；Is 原始数据在 Excel 中。

依据：KXCI 手册（本地 `reference/manuals/4200A-KXCI-907-01D_May_2024.pdf`，不在仓库中） 的 CH（5-7）、
LI（5-23）和 DO（5-37 至 5-38）；LI 只启用列出的测量量。

### 输出和中断

每次保存带运行编号的 Excel 和 PNG。Excel 包括：

- Raw：CurveIndex、点序号、指令 Vgs/Vds/Vs、三端电压电流、状态、VGS/VDS。
- Curves：偏置、起止时间、完成/失败/中断、点数、任意通道限流的点数。
- SweepPlan：所有曲线的完整指令点和 Source 偏置。
- Parameters：仪器、接线、三端独立参数和 Source 电压源配置。

每条曲线更新一次工作簿，失败时保留之前完成的数据。未完整读回的当前曲线不会作为完成结果保存。
保留带符号电流和限流状态，不自动提取阈值/迁移率，不做面积归一化。

### 公共模块职责

[points.py](../../../src/keithley4200/smu/points.py) 负责线性、分段、对数和自定义列表的通用规则。
[fet.py](../../../src/keithley4200/smu/fet.py) 保留 output/transfer 共用的参数检查与曲线族表结构；原子写入复用 src/keithley4200/output.py。
FET 离线预览位于 smu/preview.py，结果图位于 smu/plotting.py；这些函数不发送仪器命令。
CH、VL、VC、时序、量程、采集和可选 KXCI 图形配置均在实验文件中直接展开。
