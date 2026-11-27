# Ferroelectric capacitor experiments

[English](#english) | [中文](#中文)

## English

`retentionPUNDPUND.py` adds a required negative preset followed by eight `++--++--` triangles (no final post pulse). `preset_delay` controls only preset-to-readout waiting; `delay_time` controls internal pulse spacing. Both are saved and included as `tp`/`td` in filenames. A preset delay below 0.5 s uses a programmed zero-voltage segment; at or above 0.5 s, preset and readout execute separately with output-off host timing and recorded overruns. Internal delay must be below 0.5 s in this entry. Zero waits are omitted. Preset-only autorange probes precede a fresh formal preset; formal readout is never retried. Raw I1/I2 and execution timing are checkpointed before analysis. Three overlapping windows share pulse pairs and are plotted as I2 differential I–V and P–V.

`retentionPUND.py` now also has independent `preset_delay` and `delay_time`. Explicit `preset_delay=None` retains the old equal-delay behavior. A long preset wait with short internal delays produces two executions, keeping P/U/N/D together. Explicit long internal delays retain per-pulse split execution.

New history-sensitive entries (all default to preview):

- `PUNDPUND.py`: eight measured triangles `++--++--`, analyzed through windows 1–4, 3–6, 5–8. Shared pairs are calculated once. Each window is centered using its first pair, including NDPU. Signed Vp reverses all polarities; window names describe order relative to Vp. `enable_prepost=True` adds an unmeasured -Vp preset and +Vp post pulse outside the eight pulses; False omits both. This explicit outer-pair convention differs from the legacy PUND_tri single preset. Plot I2 differential I–V and P–V only; retain both raw currents.
- `unipolar_cycle.py`: signed Vp, rise_time, delay_time and N_CYCLES define unmeasured same-side triangles. One triangle counts as one cycle. No automatic readback/range probes. The JSON run record preserves settings and reports unknown completion after failure; do not restart a failed block assuming zero pulses were applied.

PUNDPUND defaults to fixed range. AUTO_RANGE explicitly allows whole-sequence retries; every execution saves an `_attemptNNN.xlsx` before analysis, with an `_attempts.csv` log. Accepted auto ranges persist only to the owning entry. These extra pulses alter history. `normaltriangle.run_test` and `halfpund.run_test` accept `auto_range=False`, `persist_ranges=False`, and `record_attempts=True` for workflows; their existing standalone defaults remain unchanged. A clipped fixed-range run is saved and flagged, not silently repeated. Optional zero delays are omitted from all new waveforms. Raw segmentation still uses duration-based point allocation, as in HalfPUND; very short edges or sparse acquisition need inspection of the raw timestamps.

Edit the top parameters and hardware/output settings, then preview the local waveform before acquisition. See the [run_test API](../README.md#standalone-and-workflow-configuration) for per-run overrides.

| Entry | Measurement |
|---|---|
| [PV2.py](PV2.py) | Conditioning followed by two triangular P-V loops |
| [pv_and_pund.py](pv_and_pund.py) | PV2 followed by triangular PUND, shared save folder |
| [PUND_tri.py](PUND_tri.py) | Triangular P/U/N/D subtraction |
| [halfpund.py](halfpund.py) | Two same-direction triangles; integrate first minus second |
| [normaltriangle.py](normaltriangle.py) | One triangle; directly integrate its current |
| [PUND_Squr.py](PUND_Squr.py) | Square/trapezoidal PUND with dwell plateau |
| [NLS_manually.py](NLS_manually.py) | Square disturb and triangular readout |
| [retentionPV.py](retentionPV.py) | One execution below 0.5 s delay; separate preset and PV otherwise |
| [retentionPUND.py](retentionPUND.py) | Independent preset/internal waits; continuous P/U/N/D for short internal spacing |
| [endurance.py](endurance.py) | Fatigue blocks and PV2/PUND readback at cumulative milestones |

### Ranges, timing and analysis

Standalone PV2 and triangular/square PUND can retry the entire waveform at another fixed range. Irange1/2 are starting ranges; accepted ranges are saved and may be persisted to defaults. Default candidates target a 10 V RPM.

Some PV2 segments last 2*rise_time; the 1 s segment ceiling therefore limits rise_time to 0.5 s. PUND dwell is a plateau, not standard Pulse width. area_cm2 controls charge/polarization conversion, not output. Polarization figures show I2 only; raw I1/I2 and both analysis tables remain saved.

### Retention preset range search

`retentionPV` and `retentionPUND` default to `AUTO_RANGE_PRESET=True`; `run_test(auto_range=False)` disables the search. Each probe samples only the first preset triangle's two slopes and adds a 20 ns unmeasured zero tail. No retention delay is included. Both channels use the shared range criteria (up to eight attempts); accepted ranges are written back to that entry's defaults. Every attempt saves separate `_rangeNN.xlsx` raw data and timing. The formal acquisition then restarts its own preset and delay with fresh timing and data buffers. Its Parameters records the accepted ranges and search setting. Formal `RangeCheck` reports utilization and warns about possible clipping without retrying any formal pulse. Preset acceptance does not guarantee that subsequent opposite-polarity/switching peaks fit. Range probes affect device history; their samples are excluded from formal integration. Preview shows the formal waveform only and does not run range probes.

### PV2 / triangular PUND conditioning

PV2, triangular PUND and their endurance readbacks accept `delay_time=0`: only the optional wait segments are omitted; measured slopes remain. PUND analysis derives pulse indices from the resulting measured-segment order. Negative or nonfinite delays are rejected.

The `halfpund` and `normaltriangle` entries use the same editable `params` and `run_test(params_override=..., channels=..., inst=..., save_dir=..., segarb_options=...)` interface. They add no preset pulse. Each triangle is `offset → offset+Vp → offset`; signed `Vp` selects direction, `rise_time` is the duration of each slope, and `delay_time` is an unmeasured baseline hold before the first triangle and after each triangle (zero omits holds). CH2 stays at 0 V. Both default to `PREVIEW_ONLY=True`; set it to `False` for acquisition and choose `SAVE_DIR` and the device area.

Half-PUND subtracts the second pulse current from the first at matching normalized edge times and integrates the difference; the single triangle integrates current directly, including capacitive/leakage contributions. Both integrate measured timestamps within slopes, excluding waits, and save zero-referenced charge/polarization change ΔP without centering a full loop. These are not absolute Pr measurements. Workbooks retain both raw channels, combined data, analysis for I1 and −I2, and parameters/time; plots show I2 ΔP and the two current signals. Unique output stems include voltage, slope time and delay. Automatic range retries repeat the whole sequence and can change the initial device state; accepted ranges follow the existing default-persistence behavior.

PV2 and PUND_tri accept `enable_prepost=True` in `params` / `params_override`. Set it to `False` to make the initial negative conditioning/Preset amplitude zero relative to `offset`. Segment durations, acquisition flags, delays and the main PV/P/U/N/D voltages stay the same; PUND still acquires the flat Preset slots so sample allocation is unchanged. Preview, automatic range retries and saved Parameters use the same setting. Endurance accepts this flag independently in `params_pv2` and `params_pund` (or their overrides); fatigue cycling is unchanged. Without the conditioning pulse, the first read reflects the preceding device state. The default remains `True`.

### NLS timing

TotalDelay runs from the end of the preset/prepost falling edge to the first half-PUND read rising edge. Dwell is the disturb plateau. Add an unmeasured baseline hold:

~~~text
PaddingDelay = TotalDelay - 2*Delaytime - 2*Rt_s - Dwell
~~~

Both waits and disturb edges count; the wait between half-PUND reads remains unchanged. Reject insufficient time before acquisition. Omit zero padding; nonzero padding must meet the configured segment limits (default 10 V: 20 ns to 1 s, with 10 ns hardware resolution). Save TotalDelay/PaddingDelay in parameters and batch summaries. This fixes time since preset; disturb-to-read time still varies with pulse width.

MeasureSquare=False disables acquisition of the square segment, not the applied pulse.

### Retention

Retention entries select the execution mode from delay_time: below 0.5 s, the full waveform runs in one EXECUTE with unmeasured 0 V waits programmed into the sequence; at or above 0.5 s, PUND uses five executions and PV uses two, with host-side output-off waits. A zero delay omits the corresponding hardware hold segments. Ranges are selected on isolated preset probes before restarting the complete formal protocol; the formal run uses fixed ranges without retry, and offset must be zero. Short and long waits have different electrical boundary conditions: output-off is neither a guaranteed 0 V drive nor verified SSR isolation. Waveforms remain local; [_retention.py](_retention.py) supplies the shared threshold and timing/execution/checkpoint support. PREVIEW_ONLY previews the selected mode.

Each measured stage is downloaded immediately after completion, before output shutdown or the next INIT/EXECUTE. Outputs are then switched off and the accumulated local data/timing are checkpointed to Excel before proceeding. The console reports each stage's point counts; the final analysis combines local frames without another instrument read. Failure/interruption retains the data already retrieved.

In split mode, retention PUND uses five EXECUTEs: Preset, P, U, N and D. KXCI requires at least three segments per sequence (-958), so each isolated triangle contains its two measured slopes followed by an unmeasured 20 ns hold at 0 V. Both channels use the same timing; the tail contributes no samples to the PUND integral. Plans with fewer than three segments are rejected before connection. In single mode, all five pulses are acquired together; only their measured slopes are separated and integrated, never the waiting intervals. Parameters and ExecutionTiming record the selected execution_mode and wait_state.

In split mode, deadlines use the previous EXECUTE send time plus programmed duration. Transfer, checkpoint saving and configuration consume the wait budget. Readout occurs before output-off, so the entire inter-pulse gap is not an output-off interval. estimated_delay_s and EstimatedGlobalTime_s are host estimates; overrun_s records known lateness. readout_complete_s and outputs_off_command_return_s record the readout and shutdown command boundaries. Raw timestamps and Stage/Execution labels are preserved. PUND pairs branches and interpolates unequal counts in normalized time; PV retains PV2 integration.

### Endurance

Three dictionaries configure params_cycle, params_pv2 and params_pund. Each uses Vp, offset, rise_time, delay_time and Irange1/2; readback also uses area_cm2 and triangular PUND uses offset_ramp_time.

Select `params_cycle['waveform']`: `full_triangle`, `half_triangle`, `half_square`, or `full_square`. A half cycle is one pulse `offset → offset+Vp → offset`; a full cycle contains two pulses, first to `offset-Vp`, then to `offset+Vp`. Signed fatigue `Vp` chooses polarity/order. Square pulses have finite rising/falling edges (`rise_time` each) and a `pulse_width` flat top at each peak. `delay_time` holds the baseline after each pulse. CH2 remains 0 V and fatigue is unmeasured.

For `tr=rise_time`, `tw=pulse_width`, `td=delay_time`, full-triangle period is `4tr+2td`, half-triangle is `2tr+td`, full-square is `4tr+2tw+2td`, and half-square is `2tr+tw+td`. A half triangle with zero delay additionally gets a **20 ns baseline tail**, satisfying the KXCI minimum of three segments per sequence (-958). The tail does not add a cycle. Preview and saved metadata report the actual period including this tail. Square dwell must be positive; all actual segments must fit 20 ns–1 s and endpoints ±10 V. These are programmed durations, subject to instrument timing resolution.

The configured default is a positive half triangle `0 → +6 → 0 V`. Use `Vp=-6` for `0 → -6 → 0 V`, with `offset=0`. Do not emulate a half wave by setting `Vp=3, offset=3`: in full-triangle mode this produces `3 → 0 → 3 → 6 → 3 V`. **PV2/PUND readback Vp may also be negative**: `VP_SWEEP` selects their signed amplitude independently of fatigue `params_cycle['Vp']`. All three Vp values must be finite and nonzero. PV2 locates its two return branches in the programmed sweep direction when centering polarization; recorded voltage and current retain their measured signs. PUND pair names P-U/N-D follow acquisition order relative to signed Vp. With negative Vp, P-U is the negative-voltage pair and N-D the positive-voltage pair. Endurance summary Pr_positive/Pr_negative always use physical voltage polarity.

With the retained 25 µs edges and zero delay, the half-triangle period is 50.02 µs (about 20 kHz). To use 10 kHz with those edges, set `delay_time=50e-6`, giving a 100 µs period without an extra tail. The manually chosen `SAVE_DIR` name does not control frequency; update its label when changing timing.

`cycle_counts` is cumulative: [1, 10, 100] executes blocks of 1, 9, 90. One full cycle counts a bipolar pulse pair; one half cycle counts a single pulse. Thus equal counts in full/half modes do not mean equal pulse counts or elapsed time. PV/PUND conditioning/readout also affects the device but is excluded from that count. Saved Parameters and cycle summary rows record waveform, actual period, pulses per cycle, and the minimum-segment tail.

中文配置示例：在 `params_cycle` 中设置 `waveform="half_triangle", Vp=6, offset=0`，得到 `0→+6→0 V`；`Vp=-6` 得到负向半波。四种模式分别为 `full_triangle`（全三角）、`half_triangle`（半三角）、`half_square`（半方波）、`full_square`（全方波）。方波的 `pulse_width` 仅指顶部平台宽度，`rise_time` 是每条边沿的时长，`delay_time` 是每个脉冲后的基线等待。半三角零等待时自动加 20 ns 基线尾段，避免只有两段触发 -958。全波一次计正负一对，半波一次计单个脉冲。`VP_SWEEP=-6` 可独立反转 PV2/PUND 读回；疲劳方向仍由 `params_cycle['Vp']` 设置。负读回下 P-U 对应负向脉冲、N-D 对应正向脉冲，汇总的 Pr 正负列按实际电压方向提取，原始电流和电压不改符号。

PREVIEW_ONLY previews one cycle and both readback waveforms. AUTO_RANGE_READBACK=True runs the shared automatic range search on endurance's own PV2/PUND readback waveforms at each readback, keeping accepted ranges for subsequent reads. Retries repeat only the readback, not the fatigue block; accepted ranges are written back to `params_pv2` / `params_pund` in endurance.py (not to PV2.py or PUND_tri.py). Set auto_range_readback=False for a single-pass fixed-range read. No long-delay retention split is used. run_test accepts cycle_params_override, pv2_params_override, pund_params_override, cycle_targets, save_dir, preview_only and auto_range_readback. Validate the 10 V plan before fatigue starts.

Each readback saves raw/processed tables, Waveform and Parameters; raw data is checkpointed before analysis. One summary updates after stages and at completion; failure stops later stages. Filenames include cumulative cycles and run number. A combined three-panel figure overlays completed PV2 delayed/no-delay and PUND curves.

Summary Pr values are signed I2 remanent polarization on return branches at 0 V, not peak polarization or values at offset. Bracketing samples interpolate linearly. If a branch ends exactly at zero but misses that sample, at most one voltage interval may be extrapolated from the last two points; otherwise leave missing. Parameters records the convention.

See the [manual reference](../../../reference/manuals/PARAMETER_LIMITS.md) for parameter limits.

## 中文

`retentionPUNDPUND.py`：必需的负向 preset 后读取八个 `++--++--` 三角波，不添加末尾 post。`preset_delay` 只控制 preset 到第一次读取的等待，`delay_time` 控制内部间隔；文件名用 `tp`、`td` 分别记录。preset 等待小于 0.5 s 时使用硬件零电平段，否则拆成两次执行，关闭输出后按主机计时，保存超时估计。内部间隔须小于 0.5 s，零等待不生成 segment。自动量程只探测 preset，再重新执行正式 preset；正式读取不重跑。先保存原始 I1/I2 和执行计时，再处理三组共享脉冲的窗口并画 I2 差分 I–V、P–V。

`retentionPUND.py` 同样拆分这两个参数。显式设置 `preset_delay=None` 可恢复原先共用 delay 的行为。长 preset 等待、短内部间隔时只执行两次，P/U/N/D 连续执行；显式长内部间隔仍按脉冲拆分。

新增历史相关测试，均默认只预览：

- `PUNDPUND.py`：一次执行八个被测三角波 `++--++--`，取 1–4、3–6、5–8 三个重叠窗口，共用差分只算一次。每个窗口按自身第一对脉冲居中，包括 NDPU。Vp 可带符号，窗口名表示相对于 Vp 的顺序。`enable_prepost=True` 在整个八脉冲前后添加不采样的 -Vp preset 与 +Vp post；False 则省略。这一明确的前后双脉冲定义与旧 PUND_tri 的单 preset 有区别。仅画 I2 差分 I–V 和 P–V，原始双通道均保存。
- `unipolar_cycle.py`：在前部设置带符号 Vp、rise_time、delay_time、N_CYCLES；一个同侧三角波算一圈，不采样、不自动回读、不探测量程。JSON 记录参数和执行状态；失败后已执行圈数记为未知，不能假定没打过脉冲。

PUNDPUND 默认固定量程。显式开启 AUTO_RANGE 才会重放整个序列，每次执行在分析之前保存 `_attemptNNN.xlsx`，另有 `_attempts.csv` 执行日志；接受的自动量程只回写本测试文件。额外脉冲会改变历史。工作流调用 normaltriangle / halfpund 时可传 `auto_range=False`、`persist_ranges=False`、`record_attempts=True`；原有独立运行默认不变。固定量程削顶时保存并标记，不暗中重测。新波形的零 delay 自动省略。数据切段沿用 HalfPUND 按时长分配采样点的方式，短边沿或稀疏采样仍需检查原始时间戳。

先修改顶部参数及硬件/输出设置，再预览本地波形。按次覆盖见 [run_test 接口](../README.md#独立运行与工作流配置)。

| 入口 | 测量 |
|---|---|
| [PV2.py](PV2.py) | 预处理后两圈三角 P-V |
| [pv_and_pund.py](pv_and_pund.py) | PV2 后接三角 PUND，保存在同一目录 |
| [PUND_tri.py](PUND_tri.py) | 三角 P/U/N/D 差分 |
| [halfpund.py](halfpund.py) | 两个同向三角波；积分第一次减第二次的电流 |
| [normaltriangle.py](normaltriangle.py) | 一个三角波；直接积分电流 |
| [PUND_Squr.py](PUND_Squr.py) | 含 dwell 平台的方波/梯形 PUND |
| [NLS_manually.py](NLS_manually.py) | 方形扰动加三角读取 |
| [retentionPV.py](retentionPV.py) | delay < 0.5 s 单次执行；否则分别执行 Preset 与 PV |
| [retentionPUND.py](retentionPUND.py) | delay < 0.5 s 单次执行；否则分别执行 Preset/P/U/N/D |
| [endurance.py](endurance.py) | 疲劳块及累计节点的 PV2/PUND 读回 |

### 量程、时间与分析

独立 PV2、三角/方波 PUND 可换固定档重放整个波形。Irange1/2 是起始档，接受档位保存并可能回写默认值。默认候选针对 10 V RPM。

PV2 部分段长为 2*rise_time，受单段 1 s 上限影响，rise_time 最多 0.5 s。PUND dwell 是平台，不是普通 Pulse 的 width。area_cm2 影响电荷/极化换算，不影响输出。极化图只画 I2；I1/I2 原始数据及两路分析表仍保存。

### Retention Preset 自动量程

`retentionPV`、`retentionPUND` 默认 `AUTO_RANGE_PRESET=True`；可通过 `run_test(auto_range=False)` 关闭。每次试测只采集首个 Preset 三角的两条斜坡，末尾补 20 ns 不采样零电平段，不包含 retention delay。两通道沿用已有选档判据，最多尝试八次，接受后回写对应入口的默认量程。每次试测单独保存 `_rangeNN.xlsx` 原始数据和时序。正式测试重新执行自己的 Preset 和 delay，计时与数据缓冲均重新开始；Parameters 保存接受的量程和开关。正式数据的 `RangeCheck` 记录量程利用情况，疑似削顶时提示但不重试正式脉冲。Preset 合适不保证后续反向或翻转电流也合适；试测会影响器件历史，但其数据不进入正式积分。预览仅显示正式波形，不执行量程试测。

### PV2 / 三角 PUND 预处理

PV2、三角 PUND 及 endurance 对应读回支持 `delay_time=0`：仅省略可选等待段，保留测量斜坡；PUND 按生成后的测量段顺序识别脉冲。负值及非有限 delay 会报错。

`halfpund`、`normaltriangle` 沿用可直接编辑的 `params`，以及 `run_test(params_override=..., channels=..., inst=..., save_dir=..., segarb_options=...)` 接口，不加预处理脉冲。每个三角为 `offset → offset+Vp → offset`；`Vp` 正负控制方向，`rise_time` 为每条斜坡的时长，`delay_time` 为首个三角之前及每个三角之后不采样的基线等待，零值省略等待。CH2 保持 0 V。默认 `PREVIEW_ONLY=True`；实测时改为 `False`，并设置保存目录和器件面积。

Half-PUND 按归一化斜坡时间对齐，第一次电流减第二次后积分；单三角直接积分，因此包含充电和漏电贡献。两者均按斜坡内实测时间积分，跳过等待，以零为起点保存电荷/极化变化量 ΔP，不做完整回线居中，也不表示绝对 Pr。工作簿保留两通道原始数据、合并数据、I1 和 −I2 的分析及参数/时间；图片保存 I2 的 ΔP 和两路电流。文件名包含电压、斜坡时间、delay，并自动避重名。自动换量程会重放整套脉冲，可能改变器件初态；接受的量程沿用现有回写默认值机制。

PV2、PUND_tri 的 `params` / `params_override` 支持 `enable_prepost=True`。设为 `False` 后，仅将开头负向预处理/Preset 相对 `offset` 的幅值设为零；段时长、采样标志、等待及主 PV/P/U/N/D 电压不变。PUND 仍采集变成平段的 Preset，避免后续分段错位。预览、自动量程重试及保存的 Parameters 使用同一开关。Endurance 的 `params_pv2`、`params_pund`（及对应 override）可分别传入，疲劳循环不变。关闭预处理后，首次读取会受器件此前状态影响。默认仍为 `True`。

### NLS 时间定义

TotalDelay 从 preset/prepost 下降沿结束计时，到第一个 half-PUND 读取上升沿开始。Dwell 为扰动平台时间，额外加入不采集的基线保持：

~~~text
PaddingDelay = TotalDelay - 2*Delaytime - 2*Rt_s - Dwell
~~~

两段等待及扰动边沿均计入，half-PUND 两次读取间等待不变。总时间不足会在采集前拒绝；补齐为零时省略，非零时需符合所用段长限制（默认 10 V 档为 20 ns 到 1 s，硬件分辨率 10 ns）。参数和批量汇总保存 TotalDelay/PaddingDelay。固定的是 preset 后经过时间，扰动结束至读取的时间仍随脉宽变化。

MeasureSquare=False 只关闭方形段采集，不取消实际脉冲。

### Retention

Retention 根据 delay_time 自动选择模式：小于 0.5 s 时，整套波形只执行一次 EXECUTE，等待由仪器内不采样的 0 V 段实现；大于等于 0.5 s 时，PUND 分五次、PV 分两次执行，由电脑计时并关闭输出等待。delay 为零时省去相应硬件保持段。先用独立 Preset 试测选档，再从头执行完整正式流程；正式流程使用固定量程且不重试，要求零 offset。两种等待的电学边界条件不同：关闭输出不保证强制 0 V，也不代表已验证的 SSR 隔离。波形留在本地，[_retention.py](_retention.py) 提供共同阈值及时间、执行、检查点支持。PREVIEW_ONLY 预览实际选中的模式。

每个开启采集的阶段结束后，立即读取该段数据，再关闭输出；下一次 INIT/EXECUTE 前，将累计的本地数据和时间记录保存到 Excel。控制台逐段显示采样点数，最终分析只合并本地数据，不再次从仪器读取。失败或中断时保留已经读到的数据。

分段模式下，Retention PUND 分五次 EXECUTE：Preset、P、U、N、D。KXCI 要求每个 sequence 至少三段（-958），因此每个独立三角脉冲包含两段采样斜坡，末尾再加一段不采样的 20 ns、0 V 保持。两通道时序相同，尾段不参与 PUND 积分；不足三段的计划会在连接仪器前被拒绝。单次模式下，五个脉冲一起采集，分析仅拆分、积分采样斜坡，不积分等待间隔。Parameters 和 ExecutionTiming 均记录实际 execution_mode 与 wait_state。

分段模式下，截止时间由上次 EXECUTE 发送时刻加编程时长得到，传输、保存和配置均消耗等待预算。读取发生在关闭输出之前，因此整个脉冲间隔并非始终处于输出关闭状态。estimated_delay_s、EstimatedGlobalTime_s 为主机估算，overrun_s 记录已知超时；readout_complete_s 和 outputs_off_command_return_s 分别记录读取完成及关断命令返回时刻。保留原始时间及 Stage/Execution 标签。PUND 配对分支并按归一化时间插值不同点数；PV 沿用 PV2 积分。

### Endurance

params_cycle、params_pv2、params_pund 三个字典独立配置，均使用 Vp、offset、rise_time、delay_time、Irange1/2；读回还含 area_cm2，三角 PUND 含 offset_ramp_time。

一个疲劳周期为 offset → offset-Vp → offset → offset+Vp → offset。每个斜坡持续 rise_time，每个三角后保持基线；周期=4*rise_time+2*delay_time。疲劳不采集。cycle_counts 是累计值：[1, 10, 100] 实际执行 1、9、90 个周期。PV/PUND 的预处理和读取同样影响器件，但不计入疲劳数。

PREVIEW_ONLY 预览一个疲劳周期和两种读回波形。AUTO_RANGE_READBACK=True 时，各节点用 endurance 自己的 PV2/PUND 回读波形调用公共的自动找量程函数，后续回读沿用接受量程。重试只重放回读，不重跑疲劳循环；接受的量程写回 endurance.py 里的 `params_pv2` / `params_pund`，不再改 PV2.py、PUND_tri.py。auto_range_readback=False 可选择固定档单次回读。不启用长等待 retention 拆分。run_test 接收 cycle_params_override、pv2_params_override、pund_params_override、cycle_targets、save_dir、preview_only、auto_range_readback，疲劳前校验 10 V 计划。

各次读回保存原始/分析表、Waveform、Parameters，分析前先存原始检查点。一个汇总表在阶段后和结束时更新，失败停止后续阶段。文件名包含累计周期和运行号。三联图叠加已完成的 PV2 延迟/无延迟及 PUND 曲线。

汇总 Pr 是 I2 在返回分支 0 V 处的有符号剩余极化，不是峰值或 offset 处的值。跨零样本线性插值；若分支恰好结束于零却漏采端点，允许最后两点在一个电压间隔内外推，否则留空。Parameters 记录约定。

参数限制见[手册速查](../../../reference/manuals/PARAMETER_LIMITS.md)。

### Endurance current plots / Endurance 电流图

At completion (or interruption after usable readbacks), one additional `endurance_summary*_currents.png` compares PV2 delay/no-delay I2–V and PUND P−U/N−D differential currents across cumulative cycles. No per-readback current images are created. Columns show these three signals; rows use linear and signed-log axes (fixed ±0.01 µA linear core). Colors identify cycles; PUND outbound/return branches use solid/dashed lines and remain separate. Current follows −I(CH2), plotted against measured V(CH1)−V(CH2). PV2 current includes charging and switching contributions and is not pure leakage. Fatigue pulses remain unmeasured.

整轮结束后只额外保存一张 `endurance_summary*_currents.png`，对比各累计周期的 PV2 延迟/无延迟 I2–V 和 PUND P−U/N−D 差分电流，不生成逐次回读电流图。三列对应三种信号，上排线性、下排保留正负号的 log（±0.01 µA 内线性），颜色表示周期。PUND 去程用实线、回程用虚线，分开连接。沿用符号 −I(CH2)，横轴为实测 V(CH1)−V(CH2)。PV2 电流含充电及翻转贡献，不等同于纯漏电。疲劳脉冲仍不采集；中断时也会尝试用已取得的回读生成汇总图。

### PV2 I2–V output / PV2 电流–电压输出

PV2 run_test also saves a companion _i2_v.png, overlaying Delay and No delay in acquisition order. X is measured V(CH1) − V(CH2); Y is −I(CH2), matching the polarity used for polarization analysis. The returned i2_iv_plot_path points to this figure. Workflows calling PV2.run_test receive the same output.

PV2 的 run_test 还会保存配套 _i2_v.png，按采集顺序叠加 Delay 和 No delay 两圈。横轴是实测 V(CH1) − V(CH2)，纵轴是 −I(CH2)，与极化分析的电流符号一致。返回值 i2_iv_plot_path 为图片路径；调用 PV2.run_test 的工作流同样会生成此图。
