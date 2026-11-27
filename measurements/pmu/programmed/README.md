# FORC and NLS sweeps

[English](#english) | [中文](#中文)

## English

These entries define their own waveforms and sweep plans, sharing PMU execution/analysis.

| Entry | Plan |
|---|---|
| [FORC.py](FORC.py) | One execution per reversal voltage; checkpoint one cumulative raw workbook |
| [FORC_data.py](FORC_data.py) | Offline processing of separately executed curves |
| [FORC_1excute.py](FORC_1excute.py) | Multiple reversal curves in one SARB execution; save raw data only |
| [FORC_1excute_data.py](FORC_1excute_data.py) | Offline splitting, integration and plots for saved single-execution data |
| [NLS_1C_switch_data.py](NLS_1C_switch_data.py) | Offline NLS differential integration and plots |
| [NLS_1C_switch.py](NLS_1C_switch.py) | Single NLS write/read and preview |
| [NLS_1C_switch_map.py](NLS_1C_switch_map.py) | Dwell_list × Vsquare_list through the single entry |

`Vbase` replaces the old name `Vmax`; old raw workbooks remain readable. `REVERSAL_START`, `REVERSAL_STOP` and `REVERSAL_COUNT` define an inclusive linear list of Vr values. Both Vbase and Vr are relative to offset. Signed `Vbase` selects starting saturation for both FORC entries: positive uses `Vbase -> Vr -> Vbase` with `Vr < Vbase`; negative uses the same path with `Vr > Vbase`. Asymmetric excursions beyond the opposite value of Vbase are allowed. `full_sweep_time` remains the reference time for a span of `2*abs(Vbase)`; longer excursions take proportionally longer. Density retains the signed return rate and uses the matching measured triangle. The legacy `Descending` branch label means the outward branch, even when it rises from negative saturation.

Edit each entry's top settings and check its preview behavior before running. NLS Dwell is a plateau duration; Vsquare is the write level.

### FORC density output

Raw names include the base and farthest reversal (relative to offset), e.g. `FORC_04.00V_to_-07.00V_r001.xlsx` or `FORCsingle_04.00V_to_-07.00V_r001.xlsx`. Processed files and plots inherit the raw stem.

`FORC.py` saves raw data only, updating one cumulative workbook after every readout. Each curve has its own timestamp origin and measured segment windows. A completed temporary workbook replaces the previous checkpoint; an acquisition failure leaves earlier saved curves available. Run `FORC_data.py` separately with `RAW_FILE` and optional `OUTPUT_DIR`. It uses saved parameters and each execution's actual timestamps, so different sample rates and unequal branch counts are supported. Invalid/sparse curves are reported in ProcessingSummary and retained in raw tables. The output is a separate `_processed.xlsx` plus figures. This reader expects the new RunConfig/MeasuredSegments format. Processing prints stage/curve progress and streams all result sheets into one temporary workbook before replacing the output, avoiding repeated full-workbook rewrites.

Combined FORC postprocessing now assigns samples by absolute channel timestamps and saved segment windows, rather than distributing total counts proportionally. Older raw workbooks reconstruct those windows from saved settings with segment consistency checks. Integration uses observed timestamps and does not extend the endpoints. Curves with fewer than three samples on either branch remain in raw tables, are listed in ProcessingSummary, and are excluded from polarization/density analysis; other curves continue. `process_saved_forc(path, output_dir=...)` can place results elsewhere without modifying the source file.

`FORC_1excute.py` only acquires and saves the unmodified channel buffers in a raw `.xlsx`, including Parameters, RunConfig and MeasuredSegments. Run `FORC_1excute_data.py` separately: set `RAW_FILE` to that workbook and optionally `OUTPUT_DIR` (None saves beside the raw file). It uses saved settings to split and integrate data, and writes a separate `_processed.xlsx` plus figures without modifying the raw workbook. The callable offline entry point is `FORC_1excute_data.process_saved_forc(path, output_dir=None)`.

Both offline processing entries retain raw data, generate polarization/current plots and add a signed density map. Set `film_thickness_nm` in `PARAMS` to the actual film thickness: axes become E and Er in MV/cm using E=10*V/thickness_nm. `None` uses V–Vr axes. This assumes all measured DUT voltage drops across the film. `FORC_Density` and `Density_Settings` are appended to the same workbook; the image ends in `_density_E_Er.png` or `_density_V_Vr.png`.

Using return CurrentI2=-I(CH2), measured voltage and the programmed constant sweep rate s=2*Vbase/full_sweep_time, this implementation explicitly defines rho=-0.5/(area*s)*dI/dVr. Added positive switching current at a more negative reversal voltage therefore gives positive density. This is a signed convention; compare polarization/current and derivative signs before comparing literature color scales. Voltage density units are uC/cm²/V²; field density is divided by (10/thickness_nm)². Vr includes the programmed offset. Reversal-independent background cancels in the derivative, but history-dependent leakage may remain.

`density_grid_points=201` sets the common measured-voltage interpolation grid. `density_smoothing_radius=2` fits local lines across up to five neighboring reversal curves (1 uses up to three); larger windows reduce noise and broaden features. No extrapolation, absolute-value rectification or zero filling is used. At least three usable curves, with neighbors on both sides of the fitted reversal coordinate, are required; outer rows and unsupported regions remain blank. Insufficient data skip the map and record a status without discarding raw results. The map is postprocessing only and does not alter acquisition.

NLS acquisition checkpoints a raw workbook before automatically calling `NLS_1C_switch_data.py`. Set `RAW_FILE` and optional `OUTPUT_DIR` in that file to reprocess independently. A separately numbered processed workbook retains raw channels, parameters, segment windows and both I1/I2 analysis; only I2 differential current and polarization are plotted against V1−V2. Actual execution timestamps locate read edges, including when MeasureSquare=True. HalfPUND aligns corresponding edges by normalized time and integrates actual sampled intervals, without extrapolating missing endpoints or integrating across waits. Sparse/incompatible timestamps raise an error; raw data remain available. Legacy files reconstruct windows from saved parameters (no padding if TotalDelay is absent). No current-range retries are introduced. Batch `DeltaP_I2_uC_cm2` replaces the misleading CH1 `Pr` field. Delaytime=0 omits the baseline wait segments. LOAD_RESISTANCE and configured ranges remain user settings.

For a complete NLS map, set `DATA_DIR` in `NLS_1C_switch_data.py` and run once. It reprocesses raw workbooks in that directory (not subdirectories), skips processed duplicates, and saves a map PNG plus Points/Statistics/Errors sheets. The x-axis is logarithmic Dwell in seconds; each Vsquare amplitude has one curve. The main y-axis is the mean 0 V control at identical Dwell minus the signed read delta-P from I2. Points retains DeltaP_I2_uC_cm2 and adds Baseline_I2_uC_cm2 and SwitchedDeltaP_I2_uC_cm2; Statistics contains both read and corrected statistics. The original read map is saved as _remaining.png. No division by two, absolute value or clipping is applied. Missing controls leave corrected values blank; with no controls only the read map is saved. Repeats remain visible; lines connect their means. Different read, timing, area or load settings produce separate maps. `RAW_FILE` still processes one file when DATA_DIR is empty. The batch entry is now `NLS_1C_switch_map.py` and automatically saves the aggregate map after acquisition or a normal Ctrl+C interruption.

### NLS timing

New single/map runs use `Protocol="back_switch"`: +preset -> negative disturb -> two positive reads. `Vsquare` is signed. Timing now matches the legacy map: `TotalDelay=0.11` s fixes preset fall end to first read rise start; `Delaytime=500 us`, `Rt_s=100 ns`, and 31 log-spaced dwell points from 100 ns to 100 ms. An unmeasured baseline segment fills `TotalDelay - 2*Delaytime - 2*Rt_s - Dwell`. Thus disturb-to-read time decreases as dwell increases. Zero padding is omitted; insufficient total time is rejected before acquisition. Parameters and summaries save actual waits and padding. Historical back-switch files without TotalDelay keep their saved PresetDelay/ReadDelay timing; do not mix the two parameter styles. No extra autorange trials are introduced.

For back_switch data, the primary map is the signed raw read differential integral. A separate `_corrected.png` uses read minus the same-Dwell zero-disturb control, retained in the Excel calculation column. This measures the state remaining at read time, not necessarily pure ferroelectric switching. Old and new protocols/timing settings are grouped separately.

The following TotalDelay rule applies to both current back-switch runs and legacy remaining-read runs:

NLS offline processing accepts legacy `np.float64(...)` parameter text using literal parsing. If KXCI timestamps repeat on a consistent quantized clock, samples in each timestamp bin are averaged for analysis only; ambiguous bins within half a timestamp tick of segment boundaries are omitted. The raw sheets remain unchanged. The inferred timestamp tick, raw/analysis point counts and omitted-bin count are recorded in processing/map output. This cannot recover sub-tick timing; nonmonotonic or mismatched channel timestamps still fail explicitly. New map acquisitions save Dwell/Vsquare as ordinary Python floats.

TotalDelay runs from the end of the preset/prepost falling edge to the first half-PUND read rising edge. Dwell is the disturb plateau. Add an unmeasured baseline hold:

~~~text
PaddingDelay = TotalDelay - 2*Delaytime - 2*Rt_s - Dwell
~~~

Both waits and disturb edges count; the wait between half-PUND reads remains unchanged. Reject insufficient time before acquisition. Omit zero padding; nonzero padding must meet the configured segment limits (default 10 V: 20 ns to 1 s, with 10 ns hardware resolution). Save TotalDelay/PaddingDelay in parameters and batch summaries. This fixes time since preset; disturb-to-read time still varies with pulse width.

MeasureSquare=False disables acquisition of the square segment, not the applied pulse.

See the [manual reference](../../../reference/manuals/PARAMETER_LIMITS.md) for mode and timing limits.

## 中文

NLS 离线处理兼容旧参数中的 `np.float64(...)` 文本，只解析字面量、不执行表达式。KXCI 返回一致量化时钟上的重复时间戳时，仅在分析中将同一时间点的样本平均，并排除距分段边界半个时间刻度以内、归属不明确的时间点。原始工作表保持不变；处理结果和 map 表记录时间刻度、原始及分析点数、排除的边界点数。这不能恢复刻度以下的时间信息；时间倒退或双通道不对齐仍会报错。新的 map 采集将 Dwell/Vsquare 保存为普通浮点数。

这些入口自己定义波形与扫描计划，共用 PMU 执行/分析。

| 入口 | 计划 |
|---|---|
| [FORC.py](FORC.py) | 每个反转电压单独执行，逐条更新同一个原始工作簿 |
| [FORC_data.py](FORC_data.py) | 分次执行曲线的离线处理 |
| [FORC_1excute.py](FORC_1excute.py) | 多条反转曲线合并一次 SARB，仅保存原始数据 |
| [FORC_1excute_data.py](FORC_1excute_data.py) | 单次执行数据的离线分段、积分和绘图 |
| [NLS_1C_switch_data.py](NLS_1C_switch_data.py) | NLS 原始数据的离线差分积分和绘图 |
| [NLS_1C_switch.py](NLS_1C_switch.py) | 单次 NLS 写读及预览 |
| [NLS_1C_switch_map.py](NLS_1C_switch_map.py) | 调用单次入口扫描 Dwell_list × Vsquare_list |

`Vbase` 替代旧名 `Vmax`，旧原始工作簿仍可读取。`REVERSAL_START`、`REVERSAL_STOP`、`REVERSAL_COUNT` 定义包含首尾值的等间距反转电压列表；Vbase 与 Vr 都相对 offset。两个 FORC 测试入口均支持带符号的 `Vbase`：正值从正饱和出发，负值从负饱和出发，路径都是 `Vbase → Vr → Vbase`。正值时要求 `Vr < Vbase`，负值时要求 `Vr > Vbase`，允许超过另一侧的等幅电压。`full_sweep_time` 仍表示 `2*abs(Vbase)` 跨度的参考时间，更大跨度按比例延长，不改变扫速。等高线使用对应的测量区域和带符号返回斜率。兼容旧数据的 `Descending` 标签表示出发支，负饱和出发时实际为上升支。

运行前修改顶部设置并确认各入口预览行为。NLS 的 Dwell 是平台时间，Vsquare 是写入电平。

### FORC 密度图输出

原始文件名包含基准和最远反转电压（均相对 offset），例如 `FORC_04.00V_to_-07.00V_r001.xlsx` 或 `FORCsingle_04.00V_to_-07.00V_r001.xlsx`。处理结果与图片沿用原始文件名前缀。

`FORC.py` 只采集保存，每次读回后更新同一个累计原始工作簿，记录每条曲线独立的时间原点和测量段窗口。临时工作簿写完后再替换上一份；后续采集失败仍保留此前保存的曲线。另行运行 `FORC_data.py`，设置 `RAW_FILE` 和可选 `OUTPUT_DIR`。处理使用保存参数及每次执行的实测时间戳，支持不同采样率和不相等的往返支点数。异常或稀疏曲线写入 ProcessingSummary，原始数据保留。结果另存 `_processed.xlsx` 和图片。该读取器要求新的 RunConfig/MeasuredSegments 格式。处理会输出阶段和曲线进度，并将全部结果表流式写入一个临时工作簿后替换输出，避免反复整本重写。

单次 FORC 后处理按两通道的绝对时间戳和保存的段时间窗口分点，不再按总点数比例分配。旧版原始文件从保存参数重建时间窗口，并校验分段信息一致。积分使用实测时间戳，不外推补齐端点。任一分支不足三点的曲线保留在原始表，写入 ProcessingSummary，并排除出极化/密度分析，其余曲线继续处理。可用 `process_saved_forc(path, output_dir=...)` 把结果写到其他目录，不修改来源文件。

`FORC_1excute.py` 只测试并保存未修改的两通道原始数据，以及 Parameters、RunConfig 和 MeasuredSegments。另行运行 `FORC_1excute_data.py`：将 `RAW_FILE` 设为原始工作簿路径，按需设置 `OUTPUT_DIR`（None 表示保存到原始文件旁）。处理程序使用文件内的参数分段、积分和画图，另存 `_processed.xlsx` 与图片，不修改原始工作簿。离线函数入口为 `FORC_1excute_data.process_saved_forc(path, output_dir=None)`。

两个离线处理入口保留原始数据，生成极化/电流曲线及有正负号的二维密度图。在 `PARAMS` 中设置实际 `film_thickness_nm`，按 E=10*V/thickness_nm 换算为 MV/cm 的 E–Er 坐标；`None` 时输出 V–Vr。该换算假定实测器件电压全部降在铁电层上。同一工作簿新增 `FORC_Density` 和 `Density_Settings`，图片后缀为 `_density_E_Er.png` 或 `_density_V_Vr.png`。

使用返回支 CurrentI2=-I(CH2)、实测电压及设定的恒定扫速 s=2*Vbase/full_sweep_time，明确采用 rho=-0.5/(area*s)*dI/dVr：反转电压更负时增加的正向翻转电流对应正密度。与文献色标比较前应核对极化、电流和导数的符号约定。电压密度单位为 uC/cm²/V²，电场密度还需除以 (10/thickness_nm)²；反转电压包含设定的 offset。与反转电压无关的背景在求导中抵消，但历史相关漏电仍可能保留。

`density_grid_points=201` 控制共同实测电压插值网格；`density_smoothing_radius=2` 在最多五条相邻反转曲线间拟合局部直线，1 对应最多三条。窗口越大越平滑，也会展宽特征。不外推、不取绝对值、不把缺失点补零；至少需要三条可用曲线且拟合位置两侧都有邻居，最外行和覆盖不足处留白。数据不足时记录原因并跳过密度图，保留原始结果。此功能只做后处理，不改变采集波形。

### NLS 时间定义

新的单次和 map 入口仍使用 `Protocol="back_switch"`：正 preset → 负 disturb → 两个正 read。时序恢复旧 map 设置：`TotalDelay=0.11 s` 固定 preset 下降沿结束到首个 read 上升沿开始；`Delaytime=500 μs`、`Rt_s=100 ns`，dwell 为 100 ns 至 100 ms 的 31 个对数点。补零电平段 `TotalDelay - 2*Delaytime - 2*Rt_s - Dwell`，因此扰动后等待随脉宽增加而缩短。零补齐直接省略，总时间不足会在采集前拒绝。参数及汇总保存补齐和实际间隔。历史 back-switch 文件没有 TotalDelay 时仍按已保存的 PresetDelay/ReadDelay 重建；两种参数方式不能混用。不增加自动量程试测。

新协议主图直接画带符号的读取差分积分；另存 `_corrected.png`，计算读取值减去同 Dwell 的零扰动对照，并保留 Excel 计算列。它反映读取时尚保留的状态变化，不自动等同于纯铁电翻转。新旧协议和不同时序分别出图。

下面的 TotalDelay 规则同时适用于当前 back-switch 和旧版 remaining-read；“基准减读取值”仍仅适用于 remaining-read。

TotalDelay 从 preset/prepost 下降沿结束计时，到第一个 half-PUND 读取上升沿开始。Dwell 为扰动平台时间，额外加入不采集的基线保持：

~~~text
PaddingDelay = TotalDelay - 2*Delaytime - 2*Rt_s - Dwell
~~~

两段等待及扰动边沿均计入，half-PUND 两次读取间等待不变。总时间不足会在采集前拒绝；补齐为零时省略，非零时需符合所用段长限制（默认 10 V 档为 20 ns 到 1 s，硬件分辨率 10 ns）。参数和批量汇总保存 TotalDelay/PaddingDelay。固定的是 preset 后经过时间，扰动结束至读取的时间仍随脉宽变化。

MeasureSquare=False 只关闭方形段采集，不取消实际脉冲。

模式和时间限制见[手册速查](../../../reference/manuals/PARAMETER_LIMITS.md)。


NLS 采集后先保存原始工作簿，再自动调用 `NLS_1C_switch_data.py`。也可在该文件顶部设置 `RAW_FILE` 和 `OUTPUT_DIR` 独立重新处理。处理结果单独编号，保留原始双通道、参数、分段窗口和 I1/I2 分析；图片只画 I2 的差分电流和极化，横轴为 V1−V2。读取边沿按实际执行时间戳定位，兼容 MeasureSquare=True；调用 HalfPUND 按边沿归一化时间对齐，使用实际采样时间积分，不跨等待段积分、不外推端点。数据不足或时间戳不匹配时明确报错，原始数据仍保留。旧文件根据已保存参数重建窗口，缺少 TotalDelay 时按旧版无补偿段处理。保持固定量程，不增加自动重测；批量汇总改为 `DeltaP_I2_uC_cm2`，不再将 CH1 差分积分称作 Pr。Delaytime=0 时省略等待段。负载补偿和量程数值保持用户原设置。

完整 NLS map：在 `NLS_1C_switch_data.py` 顶部设置 `DATA_DIR` 后运行，直接重新处理目录内原始文件（不递归子目录），跳过重复的 processed 文件。横轴为 Dwell（秒）的对数刻度，每个 Vsquare 幅值一条曲线；主图纵轴为同一 Dwell 下 0 V 对照均值减去 I2 读取差分积分 ΔP；Points 保留原值，并新增 Baseline_I2_uC_cm2 和 SwitchedDeltaP_I2_uC_cm2，Statistics 同时保留两种统计值。原读取图另存为 _remaining.png。不除以二、不取绝对值、不截断负值。缺少基准则计算列留空；完全没有基准时只画原读取图。重复测量保留散点，连线连接其均值。读出、时序、面积或负载条件不同则分别出图。输出 map PNG 和包含 Points/Statistics/Errors 的汇总表。DATA_DIR 留空时，RAW_FILE 仍支持单文件处理。批量入口改名为 `NLS_1C_switch_map.py`，采集结束或正常 Ctrl+C 中断后会自动汇总画图。
