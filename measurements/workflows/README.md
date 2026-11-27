# Measurement workflows

[English](#english) | [中文](#中文)

## English

`retention_map.py` calls the existing `retentionPV` and `retentionPUND` readers. The loop order is voltage -> test type (PV, then PUND) -> timing case. `VP_VALUES`, `RUN_PV` / `RUN_PUND` and the independent `PV_DELAY_VALUES_S` control the outer plan. PUND defaults to `PUND_DELAY_MODE="linked"`; edit only the selected mode's settings:

| PUND mode | Active settings | Expansion |
|---|---|---|
| `linked` | `PUND_DELAY_VALUES_S` | Each t becomes `(preset_delay=t, interval=t)` |
| `pairs` | `PUND_DELAY_PAIRS_S` | Each explicit `(preset_delay, interval)` row is one test |
| `grid` | `PUND_PRESET_DELAY_VALUES_S`, `PUND_INTERVAL_VALUES_S` | Cartesian product; preset outer, interval inner |

Order and duplicate cases are preserved. Inactive file settings are ignored. Seven linked values produce seven PUND tests, whereas two seven-value grid axes produce 49. PV points are never repeated for PUND cases. Preview and the summary include `timing_mode`, `timing_case_index`, both requested delays and total test count. `PV_BASE_PARAMS` / `PUND_BASE_PARAMS` retain ramp times, area and current ranges. `Vp` sets both preset and read amplitude; negative `Vp` reverses the protocol, and the preset remains present.

For explicit calls, `run_map(pund_delay_mode="linked", pund_delays=[.001, .1, 1])` selects equal delays; `run_map(pund_delay_mode="pairs", pund_delay_pairs=[(1, .001), (10, .001)])` selects rows. `grid` uses the existing `pund_preset_delays` / `pund_intervals` arguments. Omitting the mode while supplying exactly one argument family selects that family (legacy axes still select grid). Mixing argument families or contradicting an explicit mode raises an error before acquisition. With no timing overrides, the file's mode and lists apply. Low-level `build_plan` retains grid as its compatibility default; pass `pund_delay_mode` for other modes.

Retention PV's delay is preset-end to the first PV loop; the two read loops are continuous. PUND's preset wait is independent of its P/U/N/D spacing. Zero holds are omitted; the existing readers use driven-zero hardware holds below 0.5 s and output-off host waits at or above 0.5 s. A long PUND internal gap splits every pulse, so even a short preset wait then becomes host timed. These estimates include transfer/configuration overhead; inspect each workbook's `ExecutionTiming` and `overrun_s`. `SETTLE_TIME_S` is only an extra wait between complete tests. These settings do not erase the device's earlier history.

The summary distinguishes requested and applied current ranges. Applied ranges are left blank if a point fails before returning its result. If `STOP_ON_ERROR=False`, the next point starts from the last successfully returned ranges and runs preset range checks again when enabled.

Set the retention map to `PREVIEW_ONLY=True` for an offline preview: it validates and prints the entire plan, then previews one waveform per reader/execution mode without connecting or saving. Set it to `False` for acquisition. Each reader keeps its raw data, parameters, timing, integrated loops and PNG; the workflow checkpoints one Excel summary containing order, parameters and status, with no output paths. `AUTO_RANGE_PRESET=True` adds preset-only range probes before **each** formal point, followed by a fresh formal preset. Accepted ranges carry forward separately for PV/PUND and update this workflow's defaults as well as the reader's defaults. Set it to `False` for fixed ranges without extra probes. Formal reads are not automatically replayed; their range check is saved by the reader. Invalid settings are rejected before acquisition; failures stop by default and Ctrl+C preserves the summary.

IVPolarityHistory plots current density: signed `-I2 / area` and logarithmic `|I2| / area`, in A/cm². Set `DEVICE_AREA_CM2` at the top for new measurements. Offline processing reads the area from each source workbook's Parameters (never from current defaults), and saves it in both Data and Runs together with the derived density columns. Missing/invalid areas raise an error instead of silently changing normalization.

IVPolarityHistory now writes `*_summary.xlsx`: `Data` combines every scan's measured points (Step, TargetVoltage, Point, both-channel PlotData, differential voltage and signed/absolute I2); `Runs` keeps stage settings, times and status. It updates after each scan and retains completed data if a later scan fails. This workbook replaces the former status-only CSV; four individual workbooks are still kept.

IVPolarityHistory disables segmented IV's per-run PNGs. Its own `process_results(output_paths, peak_voltages, output_stem)` reads the four saved workbooks in the supplied order and saves two overlays: signed I2–V (`_iv.png`) and absolute I2 on a logarithmic current axis (`_log.png`). Zero/nonfinite currents are masked on the log plot without changing saved data. The function is in the workflow file and can be called offline to replot existing data; no separate processing file is required.

`unipolar_amplitude_sequence.py` calls `normaltriangle` or `halfpund` in explicit PEAK_VOLTAGES order, without an implicit PV/preset. Select fixed rise time or fixed slew rate (V/s). AUTO_RANGE defaults to False; possible clipping stops the sequence after saving the affected acquisition. Opting into auto mode replays whole reads and saves all attempts; accepted ranges update only this workflow's params and carry forward to the next amplitude. Two overlay plots show I2 current and integrated response. A single CSV summary records step, time, settings and pulse/execution counts without paths.

`iv_polarity_history.py` calls segmented SMU IV separately for `[0,+5]`, `[0,-5]`, `[0,-5]`, `[0,+5]` by default. No sampled return ramp is appended. Existing standby/shutdown still causes an unsampled endpoint transition; it is NOT a voltage hold or verified floating state. WAIT_S adds host waiting after each saved acquisition, so the electrical gap also includes transfer/configuration time. Each ramp is saved separately, with one CSV summary and one I2 overlay. SMU auto measurement range does not use the PMU whole-waveform retry helper. Both new workflows default to PREVIEW_ONLY=True and expose instrument/wiring/output settings at the top.

Workflows define batch settings and call the experiment entries. Keep waveforms in their owning experiments.

| Entry | Plan |
|---|---|
| [FEcap_history.py](FEcap_history.py) | One pad / one history protocol; geometry-aware fixed-reference reads |
| [pv_and_pund.py](../pmu/fe_cap/pv_and_pund.py) (in pmu/fe_cap) | PV2 followed by triangular PUND |
| [pv2_pund_map.py](pv2_pund_map.py) | Amplitude × triangular frequency × delay |
| [retention_map.py](retention_map.py) | Voltage × PV waits / linked, paired or grid PUND timing |
| [FEcap_package1.py](FEcap_package1.py) | RUN_ORDER combines PV/PUND, parameter mapping and segmented SMU I-V |
| [ftj_package1.py](ftj_package1.py) | RUN_ORDER combines RV/PWM/Identical/MRD |

Edit workflow tables for batch runs. STOP_ON_ERROR controls whether later stages run after failure; SETTLE_TIME_S adds a host wait between stages, not a pulse segment.

In `pv_and_pund.py`, set `ENABLE_PREPOST = False` to zero both the PV2 conditioning and PUND Preset amplitudes while retaining their timing, sampling and offset. Default is `True`. For per-test control, set `enable_prepost` separately in `PV2_PARAMS` / `PUND_PARAMS`, or pass it in `pv2_params` / `pund_params` to acquisition or preview. Other callers can pass the same key through the existing measurement parameter dictionaries; it is recorded in each measurement's Parameters sheet.

pv_and_pund, FEcap_package1 and ftj_package1 check PREVIEW_ONLY in main; their run_* functions acquire directly. pv2_pund_map has no preview switch. The FEcap I-V stage explicitly requests acquisition even if the standalone segmented script is set to preview.

The map uses rise_time=1/(4f); added delays/conditioning increase total duration beyond the nominal triangular period. Accepted PV/PUND ranges can be written back to the active workflow and leaf defaults; other overrides are not persisted this way. See the [parameter API](../pmu/README.md#standalone-and-workflow-configuration).

The HZO history workflow also honors PREVIEW_ONLY inside run_workflow, saves data directly in each device folder and appends per-call events to measurement_log.csv beside the device folders, and stops on failure. Automatic range changes are recorded and the workflow continues from the accepted ranges.

The other workflows reserve their own Excel summary for each invocation and updates it after stages and at completion. It records status/time without duplicate CSV or output-path columns; return values may still contain paths. Run numbers distinguish output groups. Workflows require the source checkout, including measurements.

## 中文

`retention_map.py` 调用现有 `retentionPV` 和 `retentionPUND`，循环顺序为：**电压 → 测试类型（先 PV 后 PUND）→ 时间组合**。`VP_VALUES` 设置电压，`RUN_PV` / `RUN_PUND` 开关测试，PV 仍单独使用 `PV_DELAY_VALUES_S`。

PUND 默认 `PUND_DELAY_MODE="linked"`，只需维护所选模式的参数组：

```python
# 同步模式：一个列表，每次 preset_delay 和 interval 都等于 t。
PUND_DELAY_MODE = "linked"
PUND_DELAY_VALUES_S = [1e-3, 1e-2, 0.1, 0.5, 1, 10, 100]

# 指定组合：切换到 pairs 时，每行就是一次测试，单位 s。
PUND_DELAY_PAIRS_S = [
    # preset_delay, interval
    (0.001,        0.001),
    (0.1,          0.001),
    (1.0,          0.001),
    (10.0,         0.001),
]

# 交叉扫描：切换到 grid 时，使用原来的两个独立列表。
# PUND_PRESET_DELAY_VALUES_S × PUND_INTERVAL_VALUES_S
```

只有当前模式对应的参数参与计划，其他组保留供切换使用。列表顺序和重复项均保留；`pairs` 按行执行，`grid` 是 preset 外层、interval 内层。7 个同步值生成 7 次 PUND，7×7 交叉扫描生成 49 次；不会因此重复 PV。预览及 Excel 汇总增加 `timing_mode` 和 `timing_case_index`，同时列出两个请求时间及测试总数。

函数调用可使用 `pund_delay_mode` 配合 `pund_delays`（linked）、`pund_delay_pairs`（pairs），或原有 `pund_preset_delays` / `pund_intervals`（grid）。省略模式但明确传入一类时间参数时，按该类选择模式，旧的双轴调用仍为 grid；同时混用多类参数会报错，避免悄悄忽略设置。不传时间参数则使用文件顶部设置。`PV_BASE_PARAMS` / `PUND_BASE_PARAMS` 仍设置斜坡时间、面积和量程；`Vp` 同时决定 preset 与 read 幅值，preset 始终存在，负 `Vp` 整体反转极性。

Retention PV 的 delay 指 preset 结束到第一圈 PV 的等待，两圈读取连续；PUND 的 preset 等待与 P/U/N/D 内部间隔独立。零等待不生成 segment；沿用原接口，低于 0.5 s 为硬件保持 0 V，大于等于 0.5 s 为关闭输出后软件等待。若 PUND 内部间隔达到 0.5 s，全部脉冲都会拆开，即使 preset 等待很短，也会成为软件计时。软件计时包含传输和配置开销，应查看原始工作簿的 `ExecutionTiming` 与 `overrun_s`。`SETTLE_TIME_S` 只是完整测试之间的额外等待。这些参数不会消除器件此前的历史。

汇总区分 requested 与 applied 电流量程，若某点失败、未返回结果，applied 留空。设成 `STOP_ON_ERROR=False` 时，下一个点从最后一次成功返回的量程开始；若启用自动量程，会重新做 preset 检查。

设置 `PREVIEW_ONLY=True` 会校验并打印全部计划、每类执行模式各预览一张波形，不连接仪器或保存；改成 `False` 开始实测。单次 reader 保留原始数据、参数、计时、积分回线和 PNG，workflow 逐点更新一个 Excel 汇总，记录顺序、参数及状态，不保存输出路径。`AUTO_RANGE_PRESET=True` 会在**每个**正式点之前额外发送 preset 探测量程，然后重新开始正式 preset；接受的量程分别沿用到后续 PV/PUND，并写回本 workflow 和 reader 的默认值。设成 `False` 则固定量程、无额外探测。正式读取不会自动重放，量程检查由 reader 保存。非法参数在采集前拒绝，错误默认停止，Ctrl+C 保留汇总。

IVPolarityHistory 两张图均使用电流密度：带符号 `-I2 / 面积` 和对数坐标 `|I2| / 面积`，单位 A/cm²。新测试在前部设置 `DEVICE_AREA_CM2`；离线处理从各原始文件 Parameters 读取面积，不套用当前默认值。Data、Runs 均保存面积，Data 增加电流密度列；面积缺失或无效时报错，不静默改变归一化。

IVPolarityHistory 现在保存 `*_summary.xlsx`：`Data` 汇总每次扫描的全部采样点（扫描编号、目标电压、点序号、双通道 PlotData、器件电压及带符号/绝对值 I2）；`Runs` 保留阶段参数、时间和状态。每次扫描后更新，后续失败时已完成数据仍保留。此工作簿替代原先仅记录状态的 CSV，四个独立数据文件仍保存。

IVPolarityHistory 关闭 segmented IV 的单次 PNG；由本文件中的 `process_results(output_paths, peak_voltages, output_stem)` 在采集完成后按传入顺序读取四个 Excel，统一保存带符号 I2–V（`_iv.png`）和绝对值电流对数坐标（`_log.png`）两张叠加图。log 图屏蔽零电流和非有限值，原始数据不变。可单独调用这个函数对已有数据重画，不另建数据处理文件。

`unipolar_amplitude_sequence.py` 按 PEAK_VOLTAGES 的明确顺序调用 normaltriangle 或 halfpund，不额外插入 PV 或 preset。可选固定上升时间或固定扫描斜率（V/s）。AUTO_RANGE 默认 False，疑似削顶时先保存该次数据再停止。显式开启自动量程会重放整个读取、逐次保存原始数据；接受的量程只回写当前工作流 params，并传给下一幅值。最终两张叠加图显示 I2 电流和积分响应；仅一个 CSV 汇总记录步骤、时间、参数和实际执行/脉冲次数，不保存路径。

`iv_polarity_history.py` 默认分次调用 segmented SMU IV，执行 `[0,+5]`、`[0,-5]`、`[0,-5]`、`[0,+5]`，不追加被采样的回扫。已有 standby/shutdown 仍会引起未采样的端点电压变化，不等于保持峰值或已验证浮空。WAIT_S 是保存后的额外软件等待，真实电学间隔还包括传输和重新配置时间。逐次保存扫描结果，另有一个 CSV 汇总及 I2 叠加图。SMU 自动测量量程不经过 PMU 整波形重试函数。两个新工作流默认 PREVIEW_ONLY=True，仪器、接线、保存位置等均在前部设置。

工作流定义批量配置并调用实验入口，波形仍保留在所属实验中。

| 入口 | 执行计划 |
|---|---|
| [FEcap_history.py](FEcap_history.py) | 单器件单组历史实验；按形状算面积、固定条件回读 |
| [pv_and_pund.py](../pmu/fe_cap/pv_and_pund.py)（在 pmu/fe_cap） | PV2 后执行三角 PUND |
| [pv2_pund_map.py](pv2_pund_map.py) | 幅值 × 三角频率 × 等待时间 |
| [retention_map.py](retention_map.py) | 电压 × PV 等待 / PUND 同步、指定或交叉时间组合 |
| [FEcap_package1.py](FEcap_package1.py) | RUN_ORDER 组合 PV/PUND、参数扫描、分段 SMU I-V |
| [ftj_package1.py](ftj_package1.py) | RUN_ORDER 组合 RV/PWM/Identical/MRD |

批量运行时修改工作流参数表。STOP_ON_ERROR 控制失败后是否继续后续阶段；SETTLE_TIME_S 是阶段间的软件等待，不是脉冲段。

`pv_and_pund.py` 中设 `ENABLE_PREPOST = False`，即可同时将 PV2 预处理及 PUND Preset 幅值归零，保留时序、采样和 offset，默认是 `True`。也可分别修改 `PV2_PARAMS` / `PUND_PARAMS` 的 `enable_prepost`，或通过实测/预览的 `pv2_params` / `pund_params` 传入。其他调用者可在现有测量参数字典中传递同名参数，实际值会保存到测量文件的 Parameters 表。

pv_and_pund、FEcap_package1、ftj_package1 在 main 检查 PREVIEW_ONLY，run_* 函数直接实测。pv2_pund_map 没有预览开关。FEcap 的 I-V 阶段明确请求实测，不受独立分段脚本预览默认值影响。

参数图使用 rise_time=1/(4f)，附加等待和预处理使总时长超过名义三角周期。接受的 PV/PUND 量程可以回写当前工作流及底层入口默认值；其他覆盖参数不会这样持久化。详见[参数接口](../pmu/README.md#独立运行与工作流配置)。

HZO history 工作流在 run_workflow 内也遵守 PREVIEW_ONLY；数据直接放在器件目录，逐次事件追加到器件同级的 measurement_log.csv，遇到失败则停止；自动换量程会记录并继续，后续沿用接受的量程。

其他工作流每次调用预留自己的 Excel 汇总表，在各阶段后和结束时更新；记录状态、时间，不再重复输出 CSV 或路径列，函数返回值仍可包含路径。运行编号区分输出组。工作流需要包含 measurements 的源码仓库。
