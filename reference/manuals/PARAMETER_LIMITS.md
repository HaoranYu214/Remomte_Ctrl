# Parameter limits: manual sources and code conventions / 参数限制：手册依据与代码约定

## English

Based on the local KXCI manual `4200A-KXCI-907-01D_May_2024.pdf` (Rev. D, May 2024; not included in the repository). Page numbers below are the printed page numbers, e.g. 7-52 is PDF page 173. Chapter 5 covers the SMU, chapter 7 the PMU/PGU; the PMU notes in this library assume the 4225-PMU and must not use the shorter PGU timing.

These are command parameter limits, not test conditions a device can withstand. Items that depend on module model, range, preamplifier or RPM must be chosen for the actual configuration. This document does not change any experiment parameter and does not imply that the code checks every limit.

### PMU voltage and current

| Parameter/command | Manual limit and meaning | Printed page |
|---|---|---|
| Channel ch | The command accepts 1–8; the actual maximum depends on the installed channels. This library mainly uses channels 1/2 of PMU1 | 7-15, 7-48 |
| SOURCE:RANGE | 10 V or 40 V; 10 V after INIT. Changing an experiment voltage does not select 40 V automatically | 7-24 |
| SARB STARTV/STOPV | Endpoints within -10…10 V on the 10 V range, -40…40 V on the 40 V range; adjacent segments of a sequence must have continuous stop/start voltages | 7-48, 7-50 |
| PULSE:TRAIN | vbase and vamplitude are the base and peak levels; on the 10/40 V range the span between the two levels is at most 10/40 V, not an arbitrary ±10/±40 V pulse span | 7-21 |
| MEASURE:RANGE | 0 auto, 1 limited auto, 2 fixed; Segment Arb requires a fixed range | 7-15–7-16 |

Current measurement ranges (A), from the table on 7-15:

| Hardware/voltage range | Available current ranges |
|---|---|
| 10 V PMU, no RPM | 0.2, 0.01 |
| 40 V PMU, no RPM | 0.8, 0.01, 0.0001 |
| 10 V RPM | 0.2, 0.01, 0.001, 0.0001, 0.00001, 0.000001, 0.0000001 |
| 40 V RPM | 0.8, 0.01, 0.0001 |

100 nA = 1e-7 A is the smallest range in the table and only exists with the 10 V RPM. The default candidate list in current_range.py (100 nA–1 mA) is a subset chosen as an experiment strategy, not every hardware range. Automatic range changes are "acquire on a fixed range → analyse → change range and measure again"; Segment Arb is never set to instrument autorange. Over-range criteria, low-utilisation thresholds and retry counts are code strategy, not manual limits; a repeat measurement applies the waveform again.

### Segment Arb timing, sequences and data

| Item | Limit/meaning | Printed page |
|---|---|---|
| Each actual TIME segment | PMU 10 V range 20 ns–1 s; 40 V range 50 ns–1 s; 10 ns resolution | 7-52 |
| Measurement START/STOP | In s, relative to the start of the segment, 10 ns resolution; normally 0 ≤ start < stop ≤ segment length; the manual allows the special case start=stop=0 | 7-40, 7-42 |
| MEAS:TYPE | 0 none, 1 discrete spot mean, 2 discrete waveform, 3 spot mean across pulses, 4 waveform mean across pulses | 7-44 |
| Sequence number | 1–512; define it before adding it to the execution list | 7-48, 7-56 |
| Sequence hardware loop | 1–1e12; not the same as a Python outer loop count | 7-56 |
| One SARB array command | At most 128 array values; longer arrays continue with the matching :ADD command | 7-40, 7-48, 7-52 |
| SAMPLE:RATE | 1e3–200e6 samples/s; 200e6 after INIT | 7-23 |
| KXCI sample budget | At most 65536 points; the rate may be raised for the shortest measurement window or lowered for the total point count, and both conditions must be met together | 7-24 |
| DATA:GET | 1–2048 points per request, large data are read in blocks; this is not the number of stored segments | 7-7 |

**The 2048 stored segments are confirmed by the hardware documentation:** the "Segment ARB and timing" section of the [Tektronix 4200A-SCS datasheet](https://www.tek.com.cn/datasheet/4200a-scs-parameter-analyzer) lists 2048 segments and 512 sequences, per channel according to footnote 2. MAX_SEGMENTS_PER_SEQUENCE in this library keeps its old name, but the shared check actually sums the segments of all defined sequences per channel; reused sequences/loops do not take extra storage. The 2048 on KXCI 7-7 is the number of points per DATA:GET; do not mix the two up. 7-56/7-57 give no explicit limit for the total number of execution-list entries; 512 is the numbering/count range of defined sequences and is not an execution-list length. The 40 s single-segment capability in the hardware documentation does not replace the 1 s TIME limit of KXCI Rev. D used by this library.

Convert the time variables of each script into real segment lengths first:

- PV2 has segments of 2 × rise_time, so rise_time ≤ 1 s is not enough; these segments require rise_time ≤ 0.5 s.
- In PUND/FTJ/FET, dwell is the duration of a separate plateau segment; the total time includes rise, dwell, fall and idle.
- The width of ordinary pulse mode uses a different definition; its formula cannot be applied to SARB plateau segments.
- FORC branch times scale with the reversal voltage; reversal points close to +Vmax can produce very short real segments.
- When FET READ_DELAY > 1 s the current implementation splits write/read into separate executions with a Python wait; communication and reconfiguration add time, so this is not an exact hardware delay. wait_after_* in FTJ Identical V2 is also a software wait.
- Segments with TYPE=0 get start=stop=0 in this library; the general check for measured segments requires a positive window. This is how the library handles the manual's special case.

### Ordinary PMU pulse mode

Only for entries that call PULSE:TIMES, such as pulse_train.py and pulse_sweep.py; manual 7-17–7-19.

| Parameter | PMU 10 V range | 40 V range |
|---|---|---|
| period | 60 ns–1 s | 500 ns–1 s |
| width | 40 ns…period-10 ns | 250 ns…period-10 ns |
| rise/fall | 20 ns–33 ms | 50 ns–33 ms |
| delay | 0, or at least 20 ns | 0, or at least 50 ns |
| BURST:COUNT | 1–10000 | 1–10000 |

These individual limits must also meet the combined constraints (7-19):

- All active channels share the period; the last period sent applies to all channels.
- width < period, and width > 0.5 × (rise + fall); rise ≤ width.
- delay < period - width - 0.5 × (rise + fall).
- off_time = period - delay - width - 0.5 × (rise + fall) > 40 ns.

PIV StartPercent/StopPercent are fractions 0–1 (7-32); keep start before stop when configuring. WAVEFORM PrePercent/PostPercent are also 0–1, but they are the acquisition fractions before and after the pulse, not start/stop positions; the base is width + 0.5 × (rise + fall), and the pre-acquisition time must not exceed delay (7-34).

### Common PMU options

- LOAD_RESISTANCE/LOAD_RESISTANCES: the DUT load is 1–1e7 Ω (7-11); it is the load estimate used to compute output levels, not a current compliance.
- ENABLE_LLEC: 0/1 switch; enabling it applies pulses iteratively before the measurement to estimate the load (7-10). The local KXCI pages do not explicitly promise support for every SARB use; Python accepting the field does not mean every waveform is supported.
- ENABLE_CONNECTION_COMP: enables saved compensation; short/offset calibration must be done under the corresponding wiring, and the switch does not perform the calibration (7-5, 7-12).
- RPM routing: 0=PMU, 1=CV 2-wire, 2=SMU, 3=CV 4-wire (7-22); set by the actual cable topology, not a way to swap instrument channels in software.

### SMU sweeps and single points

| Parameter | Manual meaning/limit | Printed page |
|---|---|---|
| Channel | Command numbers 1–9, must match the channels installed/mapped in KCon | 5-6, 5-33 |
| VL voltage list, DV voltage | -210…210 V is the outer command limit; the actual output is also limited by module range and output capability | 5-16, 5-33 |
| VL/IL point count | At most 4096 points per list, counted after expansion | 5-16 |
| Current compliance of a voltage source | Maximum magnitude 0.105 A for 4200/4201, 1.05 A for 4210/4211; use together with the module's output capability | 5-33 |
| Minimum VL current compliance | 100 pA with preamplifier, 100 nA without; lower values are raised to the allowed minimum by KXCI | 5-16 |
| sweep_delay / DT | 0–6.553 s, wait from setting the output to the start of the measurement, not the whole measurement time | 5-10 |
| hold_time / HT | 0–655.3 s, hold before the sweep starts | 5-12 |
| integration / IT | IT1=0.1 PLC, IT2=1 PLC, IT3=10 PLC; IT4 custom | 5-39 |
| IT4 X/Y/Z | X delay factor 0–100; Y filter factor 0–100; Z integration time 0.01–10 PLC | 5-39 |
| RG numeric range | Sets the autorange lower limit, not a fixed measurement range; lowest 100 nA without preamplifier, down to 1 pA with one; the highest range is 100 mA or 1 A depending on model | 5-41 |
| DV range code | 0 auto; 1=20 V; 2/3=200 V; 4=200 mV and 5=2 V need a preamplifier | 5-33 |

For segmented I-V, SEGMENT_STEP is the voltage step inside each segment; POSITIVE_PEAK_STEP in Memristor is the change between the peaks of adjacent cycles; together they set the final list length. 4096 is the limit of one complete list, not of the turning-point list.

RG and compliance are different parameters; a 1 pA measurement range does not mean a 1 pA current compliance is allowed. timeout_s, Python SETTLE_TIME_S, repeat counts and file-saving switches are program settings with no KXCI hardware limit that applies directly.

### Data-processing parameters

area_cm2/DEVICE_AREA_CM2 is the effective device area in cm² and should be positive for analysis; it is not an instrument range. Current in A divided by area gives A/cm²; charge in C divided by area and multiplied by 1e6 gives μC/cm². CURRENT_EPS, RES_MIN/MAX, plot scales and file labels are post-processing or saving rules and should not be labelled as manual limits.

### Reading mode numbers and saved parameters

The same number means different things in different parameters; look at the parameter name first.

| Saved parameter/command field | Meaning of the values |
|---|---|
| TEST_MODE / MEAS:TYPE | 0 no acquisition but output still possible; 1 spot mean per pulse/segment; 2 waveform each time; 3 spot mean across repeated pulses; 4 waveform mean across repeated pulses (7-13, 7-44) |
| IRangeType | 0 autorange; 1 autorange with lower limit; 2 fixed range (7-15); unrelated to TEST_MODE=2 above |
| INIT argument | 0 ordinary pulse; 1 Segment Arb (7-9–7-10) |
| CH1_DUALSWEEP | 0 single sweep; 1 dual (forward and back) sweep (7-29); not a two-channel switch |
| ACQUIRE_HIGH / ACQUIRE_LOW | Whether V, I, time and status of the pulse high/low level are saved; at least one must be on (7-14) |
| ENABLE_LOAD_CONFIG | Library switch: True/1 sends the LOAD configuration; False/0 skips it and does not mean a DUT resistance of 0 |
| ENABLE_LLEC / ENABLE_CONNECTION_COMP | True/1 enables the option; False/0 leaves it off; see the implementation for the commands |
| PREVIEW_ONLY | True runs only the entry's preview path; False runs the measurement; a program switch, not a KXCI mode |
| SAVE_WAVEFORM_PREVIEW | Whether a preview is also saved; does not control whether the device is driven, nor whether raw measurement data are saved |
| SAVE_EVERY_RUN | Whether FTJ endurance saves every target test result; the summary is still updated when off |
| MeasureSquare | Whether the square write segment is acquired; False does not remove the write pulse |
| VRange / VOLTAGE_RANGE_CODE | SMU DV source range code, see the SMU table; 0 is auto and must not be read with the PMU mode table |

SARB seq_id is the waveform sequence number and loop its execution count; r001 is the file-group number. Status in the Raw/Channel sheets is the instrument's raw status code, not one of the boolean switches above, and a non-zero value is not simply one kind of error. For the data status format see 7-7–7-8; for SMU reading status see 5-37–5-38.

### Instrument range versus device safe range

The instrument allowing 10/40 V or ±210 V on the SMU only describes command capability. The maximum write voltage, read voltage, pulse width, duty cycle, current and cumulative count a device tolerates must come from existing results or specifications for that device; the library has no verified general "safe range".

The SMU CURRENT_COMPLIANCE is the current compliance parameter; the PMU Irange/CURRENT_RANGES is a measurement range and LOAD_RESISTANCE a load compensation input; neither protects the device by limiting current. PREVIEW_ONLY and dry-run can check the flow or the waveform construction but cannot prove the real device is safe.

## 中文

依据本地 KXCI 手册 `4200A-KXCI-907-01D_May_2024.pdf`（Rev. D，May 2024；不在仓库中）。下文页码是手册印刷页码，例如 7-52 对应 PDF 第 173 页。章节 5 是 SMU，章节 7 是 PMU/PGU；本库的 PMU 注释采用 4225-PMU 条件，不能套用 PGU 的更短时序。

这些是指令参数边界，不代表器件可以承受的测试条件。涉及模块型号、量程、前置放大器或 RPM 的项目必须按实际配置选择。本文没有改变任何实验参数，也不表示代码已校验全部边界。

### PMU 电压与电流

| 参数/命令 | 手册限制与含义 | 印刷页 |
|---|---|---|
| 通道 ch | 指令支持 1–8，实际最大值由已安装通道决定；本库主要使用 PMU1 的 1/2 通道 | 7-15、7-48 |
| SOURCE:RANGE | 10 V 或 40 V；INIT 后默认为 10 V。改实验电压数值不会自动选择 40 V | 7-24 |
| SARB STARTV/STOPV | 10 V 档端点在 -10…10 V，40 V 档在 -40…40 V；同一序列相邻段的 stop/start 电压必须连续 | 7-48、7-50 |
| PULSE:TRAIN | vbase 与 vamplitude 是基准和峰值电平；10/40 V 档的两电平跨度最多 10/40 V，不能将它理解成任意 ±10/±40 V 脉冲跨度 | 7-21 |
| MEASURE:RANGE | 0 自动、1 有下限的自动、2 固定；Segment Arb 必须用固定量程 | 7-15–7-16 |

电流测量量程（A），按 7-15 表格整理：

| 硬件/电压档 | 可用电流量程 |
|---|---|
| 10 V PMU，无 RPM | 0.2、0.01 |
| 40 V PMU，无 RPM | 0.8、0.01、0.0001 |
| 10 V RPM | 0.2、0.01、0.001、0.0001、0.00001、0.000001、0.0000001 |
| 40 V RPM | 0.8、0.01、0.0001 |

100 nA = 1e-7 A 是表中最小档，只在 10 V RPM 列中可用。本库 current_range.py 的默认候选列表是 100 nA–1 mA，是实验策略采用的子集，不是全部硬件量程。自动改档是“固定档采集 → 分析 → 换档重测”，不会把 Segment Arb 设置成仪器 autorange。过量程判据、低利用率阈值、重试次数是代码策略，不是手册限制；重测会重新施加波形。

### Segment Arb 时序、序列与数据

| 项目 | 边界/含义 | 印刷页 |
|---|---|---|
| 每个实际 TIME 段 | PMU 10 V 档 20 ns–1 s；40 V 档 50 ns–1 s；时间分辨率 10 ns | 7-52 |
| 测量 START/STOP | 单位 s，相对本段起点，10 ns 分辨率；通常 0 ≤ start < stop ≤ 段长；手册允许 start=stop=0 的特殊情形 | 7-40、7-42 |
| MEAS:TYPE | 0 不测，1 离散定点平均，2 离散波形，3 跨脉冲定点平均，4 跨脉冲波形平均 | 7-44 |
| 序列编号 | 1–512；先定义再加入执行列表 | 7-48、7-56 |
| 序列硬件 loop | 1–1e12；不等于 Python 外层循环数 | 7-56 |
| 一条 SARB 数组命令 | 最多 128 个数组值；更长数组使用对应 :ADD 命令续传 | 7-40、7-48、7-52 |
| SAMPLE:RATE | 1e3–200e6 samples/s；INIT 默认 200e6 | 7-23 |
| KXCI 采样点预算 | 最大 65536 点；可能为最短测量窗升采样率，或为总点数降采样率，两个条件必须能够同时满足 | 7-24 |
| DATA:GET | 每次请求 1–2048 点，大数据按块读取；这不是存储段数 | 7-7 |

**2048 存储段已核对硬件资料：** [Tektronix 4200A-SCS官方技术资料](https://www.tek.com.cn/datasheet/4200a-scs-parameter-analyzer) 的“Segment ARB和定时”明确列出2048段、512序列，脚注2为每通道。本库MAX_SEGMENTS_PER_SEQUENCE虽然沿用旧名称，实际公共校验按每通道所有已定义序列的段数之和检查；复用序列/loop不重复占用存储。KXCI 7-7的2048则是DATA:GET每次读取的点数，两者不可混淆。7-56/7-57未明确列出执行列表总条目数上限，512是已定义序列的编号/数量范围，不能直接当成执行列表长度。硬件资料列出的单段40 s能力也不取代本库使用的KXCI Rev.D TIME命令1 s上限。

不同脚本的时间变量要先换算成真实段长：

- PV2 存在 2 × rise_time 的段，因此单看 rise_time ≤ 1 s 不够；这些段要求 rise_time ≤ 0.5 s。
- PUND/FTJ/FET 的 dwell 是独立平台段持续时间；段总时间包含 rise、dwell、fall、idle。
- 普通 pulse mode 的 width 采用另一种定义，不能将其公式直接用于 SARB 平台段。
- FORC 的分支时间按反转电压缩放；靠近 +Vmax 的反转点可能产生过短的真实段。
- FET 的 READ_DELAY > 1 s 时，当前实现拆分写/读执行并用 Python 等待；通信和重配置也增加间隔，不能解释成精确硬件延迟。FTJ Identical V2 的 wait_after_* 同样属于软件等待。
- TYPE=0 的段在本库被设为 start=stop=0；测量段的通用校验要求正窗口。这是库对手册特殊情形的具体处理。

### 普通 PMU 脉冲模式

仅适用于 pulse_train.py、pulse_sweep.py 等调用 PULSE:TIMES 的入口；手册 7-17–7-19。

| 参数 | PMU 10 V 档 | 40 V 档 |
|---|---|---|
| period | 60 ns–1 s | 500 ns–1 s |
| width | 40 ns…period-10 ns | 250 ns…period-10 ns |
| rise/fall | 20 ns–33 ms | 50 ns–33 ms |
| delay | 0 或非零最小 20 ns | 0 或非零最小 50 ns |
| BURST:COUNT | 1–10000 | 1–10000 |

这些独立边界必须同时满足下列组合约束（7-19）：

- 所有活动通道共用 period，最后发送的 period 对全部通道生效。
- width < period，且 width > 0.5 × (rise + fall)；rise ≤ width。
- delay < period - width - 0.5 × (rise + fall)。
- off_time = period - delay - width - 0.5 × (rise + fall) > 40 ns。

PIV 的 StartPercent/StopPercent 均为 0–1 的比例（7-32），配置时保持先后顺序。WAVEFORM 的 PrePercent/PostPercent 也是 0–1，但含义是脉冲前后采集比例，不是起止坐标；比例基准为 width + 0.5 × (rise + fall)，前置采集时长不得超过 delay（7-34）。

### PMU 公共选项

- LOAD_RESISTANCE/LOAD_RESISTANCES：设置的 DUT 负载为 1–1e7 Ω（7-11）；这是输出电平计算使用的负载估计，不是电流合规保护。
- ENABLE_LLEC：0/1 开关；启用会在正式测量前迭代施加脉冲并估算负载（7-10）。本地 KXCI 页未明确承诺每种 SARB 用法的支持性；不能只因 Python 接受此字段就认为所有波形都支持。
- ENABLE_CONNECTION_COMP：启用已保存的补偿；短路/偏移校准需按各自接线条件执行，启用开关不等于完成校准（7-5、7-12）。
- RPM 路由：0=PMU，1=CV 两线，2=SMU，3=CV 四线（7-22）；由实际线缆拓扑决定，不是通过软件任意交换仪器通道。

### SMU 扫描与单点

| 参数 | 手册含义/限制 | 印刷页 |
|---|---|---|
| 通道 | 指令编号 1–9，必须与 KCon 中已安装/映射通道一致 | 5-6、5-33 |
| VL 电压列表、DV 电压 | -210…210 V 是指令外边界；实际输出还受模块量程和输出能力约束 | 5-16、5-33 |
| VL/IL 点数 | 单次列表最多 4096 点，按展开后的实际点数计算 | 5-16 |
| 电压源电流 compliance | 4200/4201 最大幅值 0.105 A；4210/4211 最大幅值 1.05 A；必须结合模块输出能力使用 | 5-33 |
| VL 最小电流 compliance | 有前放 100 pA，无前放 100 nA；低于允许值时 KXCI 提升到允许下限 | 5-16 |
| sweep_delay / DT | 0–6.553 s，设置输出到开始测量的等待，不含全部测量耗时 | 5-10 |
| hold_time / HT | 0–655.3 s，扫描开始前保持 | 5-12 |
| integration / IT | IT1=0.1 PLC，IT2=1 PLC，IT3=10 PLC；IT4 自定义 | 5-39 |
| IT4 X/Y/Z | X 延迟因子 0–100；Y 滤波因子 0–100；Z 积分时间 0.01–10 PLC | 5-39 |
| RG 数字量程 | 指定自动量程下限，并非固定测量档；无前放最低 100 nA，有前放可到 1 pA；最大测量档按型号为 100 mA 或 1 A | 5-41 |
| DV 的 range code | 0 自动；1=20 V；2/3=200 V；4=200 mV、5=2 V 需前放 | 5-33 |

对分段 I-V，SEGMENT_STEP 是每一段内的采样电压步长；Memristor 的 POSITIVE_PEAK_STEP 是相邻循环峰值的变化，两者共同决定最终列表点数。4096 是单次完整列表的限制，不是转折点列表长度限制。

RG 与 compliance 不是同一参数；1 pA 测量档也不意味着允许 1 pA 电流合规值。timeout_s、Python SETTLE_TIME_S、重复次数和文件保存开关属于程序设置，没有可直接套用的 KXCI 硬件上限。

### 数据处理参数

area_cm2/DEVICE_AREA_CM2 为器件有效面积，单位 cm²，分析时应为正数；不是仪器量程。电流 A 除以面积得到 A/cm²；电荷 C 除以面积并乘 1e6 得到 μC/cm²。CURRENT_EPS、RES_MIN/MAX、图形比例、文件标签均属于后处理或保存规则，不应标成手册的硬限制。

### 模式数字与保存参数怎么读

同一个数字在不同参数中含义不同，应先看参数名。

| 保存的参数/指令字段 | 取值含义 |
|---|---|
| TEST_MODE / MEAS:TYPE | 0 不采集但仍可输出；1 每脉冲/段定点平均；2 每次采波形；3 跨重复脉冲定点平均；4 跨重复脉冲波形平均（7-13、7-44） |
| IRangeType | 0 自动量程；1 指定自动量程下限；2 固定档（7-15）；与上面的 TEST_MODE=2 完全不同 |
| INIT 的参数 | 0 普通脉冲；1 Segment Arb（7-9–7-10） |
| CH1_DUALSWEEP | 0 单向扫描；1 往返扫描（7-29），不是双通道开关 |
| ACQUIRE_HIGH / ACQUIRE_LOW | 是否保存脉冲高/低电平的 V、I、时间、状态；至少开一项（7-14） |
| ENABLE_LOAD_CONFIG | 本库开关：True/1 发送 LOAD 配置；False/0 跳过，不代表 DUT 电阻为 0 |
| ENABLE_LLEC / ENABLE_CONNECTION_COMP | True/1 启用对应选项；False/0 关闭/不启用，具体命令见实现 |
| PREVIEW_ONLY | True 只走入口提供的预览流程；False 走测量流程；是程序开关，不是 KXCI 模式 |
| SAVE_WAVEFORM_PREVIEW | 是否额外保存预览，不控制器件是否输出，也不等同于保存/丢弃原始测量数据 |
| SAVE_EVERY_RUN | FTJ endurance 是否逐次保存目标测试结果；关闭时仍更新汇总 |
| MeasureSquare | 是否采集方形写入段；False 不取消该写入脉冲 |
| VRange / VOLTAGE_RANGE_CODE | SMU DV 的源量程代码，见 SMU 表；0 是自动，不能按 PMU 模式表解释 |

SARB seq_id 是波形序列的编号，loop 是执行次数；r001 是文件组编号。Raw/Channel 表里的 Status 是仪器原始状态码，不是上述布尔开关，也不能将任何非零值简单当作同一种错误。数据状态格式参见 7-7–7-8；SMU 读数状态参见 5-37–5-38。

### 仪器范围与器件安全范围

仪器允许 10/40 V 或 SMU 的 ±210 V，只说明对应指令能力。器件最大允许写入电压、读取电压、脉宽、占空比、电流和累计次数，要依据该器件已有测试结果或规格确定，库内没有经过验证的通用“安全范围”。

SMU 的 CURRENT_COMPLIANCE 才是电流合规参数；PMU 的 Irange/CURRENT_RANGES 是测量量程，LOAD_RESISTANCE 是负载补偿输入，二者都不能当成器件保护限流。PREVIEW_ONLY 和 dry-run 能验证流程或波形构造，不能证明实际器件安全。
