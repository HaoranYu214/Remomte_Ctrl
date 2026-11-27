# FTJ program/read experiments

[English](#english) | [中文](#中文)

## English

Each base entry defines its waveform locally: write, then measure a read_v plateau to derive resistance/conductance. Edit params or call run_test(params_override=...). build_waveform(parameters=...) takes complete settings and returns sequence/execution metadata without a global cache.

| Entry | Difference |
|---|---|
| [ftj_RV.py](ftj_RV.py) | One R–V scan. `scan_path="from_zero"`: 0 → +Vp → 0 → −Vp → 0; `"from_peak"`: +Vp → −Vp → +Vp; both repeat `scan_cycles` times. Files are named `RV_fromzero_…` / `RV_frompeak_…` |
| [ftj_RV_stepwise.py](ftj_RV_stepwise.py) | from_peak path, separate preset/write/read executions and per-step checkpoints (files `RV_stepwise_…`) |
| [ftj_ISPP_V1.py](ftj_ISPP_V1.py) | One write sequence per level, shared read sequence |
| [ftj_ISPP_V2.py](ftj_ISPP_V2.py) | One complete ladder per polarity |
| [ftj_Identical_V1.py](ftj_Identical_V1.py) | Fixed-amplitude repeated writes/reads within SARB |
| [ftj_Identical_V2.py](ftj_Identical_V2.py) | Separate executions with host wait_after_* delays |
| [ftj_PWM.py](ftj_PWM.py) | write_base_dwell × width_multipliers |
| [ftj_MRD.py](ftj_MRD.py) | Repeated reset/read/write/read at each level |
| [ftj_endurance.py](ftj_endurance.py) | Repeated complete target runs with progress summary |

### Settings and execution

base_v is the inter-pulse level; offset_v shifts RV write levels; read_v is physically applied. *_rise/fall/dwell/idle are SARB segment durations. wait_after_* are host waits with scheduling/communication overhead. Repetition counts consume segment/sample budgets.

Use the [shared parameter API](../README.md#standalone-and-workflow-configuration) for explicit per-run overrides and preview. Instrument mode/range limits are in the [parameter reference](../../../reference/manuals/PARAMETER_LIMITS.md).

Identical V2 checkpoints after each step and on failure/interruption. Unmeasured writes may return zero points; a read missing either channel stops the run. Saving adds host overhead.

### Endurance and output

TARGET_MODULE_NAME selects RV (ftj_RV), Identical V1 or V2. TARGET_PARAM_OVERRIDES={} inherits the selected entry's defaults; overrides change only this call. LOOP_COUNT counts complete runs; internal sequence_cycle_count (V1), plan_repeat_count (V2), and per-polarity repetitions still apply. The runner explicitly acquires with preview_only=False. SAVE_EVERY_RUN=False retains the summary without every target's complete files.

Each invocation updates one Excel summary with status/time. Filename voltage labels precede timing: Identical/PWM use configured positive/negative levels, ISPP uses scan stops, RV uses offset_v +/- abs(vp), and MRD includes write range/reference. Vp/Vn denote ends even if offset makes both the same sign. Two-decimal labels are for display; Parameters retains full settings. Plots share the workbook stem and reserved run number.

## 中文

基础入口在本地定义波形：先写入，再测 read_v 平台，计算电阻/电导。修改 params 或调用 run_test(params_override=...)；build_waveform(parameters=...) 接收完整参数并返回序列/执行信息，不保留全局缓存。

| 入口 | 区别 |
|---|---|
| [ftj_RV.py](ftj_RV.py) | 一次完整 R–V 扫描。`scan_path="from_zero"`：0 → +Vp → 0 → −Vp → 0；`"from_peak"`：+Vp → −Vp → +Vp；都按 `scan_cycles` 重复。数据文件名为 `RV_fromzero_…` / `RV_frompeak_…` |
| [ftj_RV_stepwise.py](ftj_RV_stepwise.py) | from_peak 路径，预置/写入/读取各自执行，每步保存检查点（数据文件名 `RV_stepwise_…`） |
| [ftj_ISPP_V1.py](ftj_ISPP_V1.py) | 每个电平一个写序列，共用读序列 |
| [ftj_ISPP_V2.py](ftj_ISPP_V2.py) | 每个极性打包完整阶梯 |
| [ftj_Identical_V1.py](ftj_Identical_V1.py) | SARB 内固定幅值重复写读 |
| [ftj_Identical_V2.py](ftj_Identical_V2.py) | 拆分执行，wait_after_* 为主机等待 |
| [ftj_PWM.py](ftj_PWM.py) | write_base_dwell × width_multipliers |
| [ftj_MRD.py](ftj_MRD.py) | 各电平重复 reset/read/write/read |
| [ftj_endurance.py](ftj_endurance.py) | 重复完整目标测试并更新汇总 |

### 设置与执行

base_v 为脉冲间电平，offset_v 平移 RV 写入电平，read_v 也会实际输出。*_rise/fall/dwell/idle 是 SARB 段时间；wait_after_* 是主机等待，包含调度/通信开销。重复次数会消耗段数和采样点预算。

按次覆盖与预览见[公共参数接口](../README.md#独立运行与工作流配置)，模式/量程限制见[参数速查](../../../reference/manuals/PARAMETER_LIMITS.md)。

Identical V2 每步及失败/中断时保存检查点。不采集的写入允许零点；读取缺少任一通道会停止。保存工作簿会增加主机开销。

### Endurance 与输出

TARGET_MODULE_NAME 选择 RV（ftj_RV）、Identical V1 或 V2。TARGET_PARAM_OVERRIDES={} 继承目标默认值，覆盖只影响本次调用。LOOP_COUNT 统计完整测试次数；内部 sequence_cycle_count（V1）、plan_repeat_count（V2）及每极性重复仍然生效。外层明确用 preview_only=False 实测。SAVE_EVERY_RUN=False 仍保留汇总，但不保存每轮完整目标结果。

每次调用更新一个记录状态/时间的 Excel 汇总。文件名先电压后时间：Identical/PWM 用正负设置值，ISPP 用扫描终点，RV 用 offset_v +/- abs(vp)，MRD 保留写入范围/参考值。即使偏置使两端同号，Vp/Vn 仍表示两个端点。两位小数标签仅供显示，完整参数保存在 Parameters。图片共用表格主名和预留编号。


### RV stepwise: pulse-by-pulse RV / 逐脉冲 RV

`ftj_RV_stepwise.py` uses the from_peak path: one preset at `offset_v - vp`, then
`offset_v + vp -> offset_v - vp -> offset_v + vp`, repeated by `scan_cycles`.
Each write and read executes separately, using local sequence 1 after INIT.
Set `wait_after_prepost_s`, `wait_after_write_s`, and `wait_after_read_s` for
host waits with outputs off. SARB `*_idle` still applies inside each pulse;
communication, readout and saving add overhead to the host waits.

`PREVIEW_ONLY` and `SAVE_DIR` are set at the top of the file. Preview shows the entire commanded pulse order but omits host waits.
Set the local settings and `PREVIEW_ONLY=False` to acquire. A running test does
not pause for keyboard input between pulses.

One workbook is updated after each step: `Summary`, `RawCombined`,
`RV_ReadOnly`, `Plan`, `Parameters`. Read data is checkpointed before shutdown
and before the next INIT. Missing/non-single-point reads stop subsequent writes;
failure/interruption keeps completed results. Successful runs save the two RV
plots. `save_results=False` returns data without files. `plot_channel` selects
the physical channel; `show_plot=True` displays saved plots.

ftj_RV_stepwise 是否只预览由文件顶部的 `PREVIEW_ONLY` 决定；修改参数和保存目录后设为 `False` 即可测量。
扫描路径同 ftj_RV 的 from_peak，每个 write/read 单独执行，不需要逐次手动确认。
三个 `wait_after_*_s` 分别控制预置、写入、读取后的主机等待；等待期间输出关闭，
实际步骤间隔还包含 SARB idle、通信、读数和保存耗时。预览不包含主机等待。
每步更新同一个 Excel；读取后先保存，再关输出、执行下一步。空读取或点数异常会停止；
中断时保留已完成数据，正常结束自动生成两张 RV 图。


### Device area and current density / 器件面积与电流密度

All nine FTJ base entries expose `params["area_cm2"]`, defaulting to a circular
electrode of **15 um diameter**: pi * (15e-4 / 2)^2 = 1.7671458676442586e-6 cm^2.
Set a different area locally or via `params_override={"area_cm2": ...}`.
The value must be finite and positive and is saved in `Parameters`.
Raw currents remain in amperes with their original signs. Added columns store
J = I / area in A/cm^2: `CurrentDensity <channel> (A/cm^2)` in channel/combined
tables, `CurrentDensityI1_A_cm2` / `CurrentDensityI2_A_cm2` in RV/PWM result
tables, and `ReadCurrentDensity_A_cm2` in MRD. Identical PulseResults also carry J.
Split executions checkpoint density alongside current. Existing current-result
plots now show signed current density, with `_current_density_` filenames.
Commanded voltage previews and resistance calculations retain their definitions.
Endurance inherits the selected target's area; use TARGET_PARAM_OVERRIDES to
override it. Older workbooks are not rewritten automatically.

FTJ 默认面积按直径 15 μm 的圆电极计算（半径 7.5 μm），单位 cm²。
原始电流 A 保留，另存电流密度 A/cm²；现有结果图纵轴改为电流密度并标注面积。
不同器件请修改 `area_cm2`，或在按次参数覆盖中指定。面积不会改变施加的脉冲或采集设置。


### RV prepost switch / RV 预置脉冲开关

ftj_RV and ftj_RV_stepwise expose `params["enable_prepost"]` (current default: see `params` in each file).
Set it to `False`, or pass `params_override={"enable_prepost": False}`, to
start directly with the first write/read pair. The scan path, read count and
pulse numbering are unchanged. ftj_RV_stepwise also skips `wait_after_prepost_s`.
Previews, exported waveform tables, and result plots follow the actual plan;
disabled prepost has no pulse trace. The switch is recorded in `Parameters`.

ftj_RV、ftj_RV_stepwise 文件顶部的 `enable_prepost`：`True` 开启，`False` 关闭。
当前默认值以各文件 `params` 为准；关闭后直接执行 write/read，ftj_RV_stepwise 同时跳过预置后的等待。

### Identical V2 / RV stepwise: bipolar waveform reads / 三段双极性读取

These two split-execution entries support `read_mode="spot"` (the existing
plateau read, still the default) and `read_mode="bipolar_waveform"`.
The shared implementation is in `pmu/ftj_readout.py` and `pmu/ftj_split_read.py`.
The existing executor, channel-buffer reader, area normalization and atomic
workbook writer are reused. This mode adds no error-clear or reset commands.

在两个入口顶部 `params` 中设置如下参数即可切换（无需修改执行函数）：

```python
"read_mode": "bipolar_waveform",   # "spot" 切回原来的平台读取
"read_v": -2.0,                   # 有符号；此例 0 -> +2 -> -2 -> 0 V
"read_ramp_in_s": 1e-5,           # 第 1 段：0 -> -Vread
"read_sweep_s": 1e-3,             # 第 2 段：-Vread -> Vread，完整采集
"read_ramp_out_s": 1e-5,          # 第 3 段：Vread -> 0
"read_sample_rate": None,         # None交给仪器；数值为可选请求采样率 samples/s
"read_target_fraction": 0.8,      # 提取 ±0.8 × Vread；此例为 +1.6 / -1.6 V
"read_extract_method": "mean",    # mean / interpolate / nearest
"read_window_v": 0.05,            # 目标电压附近窗口的半宽，单位 V
```

Exactly three continuous segments; there are no endpoint holds or added idle
segments. The command levels use signed `read_v`, never `abs(read_v)`.
Both channels use measurement types `[0, 2, 0]`, start `[0, 0, 0]` and stop
`[0, read_sweep_s, 0]`. The companion channel stays at zero volts.
In waveform mode the old `read_dwell/trf/rise/fall/idle` settings are unused;
`wait_after_read_s` still controls the host wait after output shutdown.
`read_sample_rate=None` is the default: no read-specific SAMPLE:RATE command is
sent, so KXCI adjusts from its INIT default. A numeric read_sample_rate overrides
SEGARB_OPTIONS['SAMPLE_RATE'] for reads only; an explicitly supplied global
SAMPLE_RATE remains usable when read_sample_rate is None. Neither requested rate
is guaranteed to be the actual rate. Long ramps are not rejected based on
requested rate times duration; extraction checks actual returned data/timestamps.

中间段以手册的 **type 2（waveform discrete）** 采集所有返回点；局部平均是在
计算机上后处理，不是 type 3/4 的跨脉冲平均。参见本地 KXCI Rev. D 手册的
7-40、7-42、7-44；采样率/缓存限制见 7-23/24、7-7/8。

Extraction uses **measured device voltage = V(first channel) - V(second channel)**.
Positive/negative sheets are named by physical voltage, independent of sweep
direction. The default `mean` averages all measured current samples inside
`target +/- read_window_v`; e.g. +1.6 V with a 0.05 V half window uses 1.55–1.65 V.
`interpolate` uses two adjacent samples bracketing the target, both within the
window (one sample when exactly on target). `nearest` selects one sample within
the same window. No method extrapolates or silently widens the window.

Each result records target/effective voltage, actual voltage min/max, selected
sample count and first/last zero-based indices, method, signed currents and
current densities `J=I/area_cm2`. Raw status codes are retained, not decoded as
Boolean flags; `valid` means extraction succeeded, not an instrument overrange
assessment. If a target is missing or the window is empty, its result is marked
`valid=False` with a reason and the plot has a gap. Acquisition can continue
because the full CSV is already saved. Missing/truncated channels, misaligned
timestamps, or file-write failures stop further writes.

Output in waveform mode:

- `<stem>_bipolar_rNNN.xlsx`: `Parameters`, `Plan`, `Summary`, `ReadPositive`,
  `ReadNegative`; no raw waveform sheets. Plan includes exact sequence arrays;
  Summary links each read to its CSV and records received/expected counts.
- `<stem>_bipolar_rNNN_reads/read_<pulse>_step_<index>.csv`: one file per read,
  both channels' V/I/time/status and signed current density, 17 significant
  digits. The CSV is flushed and atomically saved before checkpoint/shutdown
  and before the next INIT or EXECUTE can replace the instrument buffer.
- `<stem>_bipolar_rNNN_read_positive.png` and `_read_negative.png`: current
  density versus write pulse number, with commanded write voltage on the right
  axis. ftj_RV_stepwise additionally shows current density versus commanded write voltage
  in acquisition order. `plot_channel` defaults to the second channel, retaining
  its original current sign. These are write-voltage steps, not the read ramp.

每次 read 保存完整中段 CSV；Excel 每步更新，只有参数、计划、索引和正负提取结果。
CSV 与工作簿需一起移动。若 Excel 写入失败，本次已完成的 CSV 仍保留，后续测试停止；
工作簿可能仍是上一个检查点，可由 CSV 文件名的 pulse/step 找回该次数据。
不在内存累计全部波形；`save_results=False` 不写文件，也不保留原始波形，返回正负摘要。
波形模式返回 `positive_df`, `negative_df`, `summary_df`, `plan_df`, `csv_dir`,
`output_path`, `plot_paths`；原 spot 模式的返回接口保持不变。

To change extraction settings after acquisition, reprocess the saved CSVs
without connecting to the instrument (creates a new workbook and plots):

```python
from keithley4200.pmu.ftj_split_read import reprocess_waveform_run

result = reprocess_waveform_run(
    r"C:\path\Identical2_bipolar_r001.xlsx",
    target_fraction=0.8, window_v=0.05, method="mean",
)
```

The original workbook and CSVs are not overwritten. An incomplete CSV is
rejected rather than silently turned into a successful read. A ramp-derived
current is the measured current during that ramp; no DC-resistance or
capacitance correction is applied.


Identical V2 / ftj_RV_stepwise 双极读取的原始 CSV 使用荷兰格式：分号分列、小数逗号、UTF-8 BOM编码，保留17位有效数字。reprocess_waveform_run自动识别此格式与旧逗号分列/小数点格式。已有文件不自动转换，采集和Excel保存流程不变。
