# Software voltage calibration / 软件电压校准

## English

`voltage_calibration.py` is an independent, opt-in helper. It does not send
commands, change LOAD, enable instrument LLEC, or modify any existing test.
It calibrates measured terminal voltage, not the voltage inside the YHO layer.

### Adapter contract

Like `acquire_with_auto_current_range`, the helper accepts an acquisition
callback and an extractor. A future PV/PUND adapter must:

1. Keep CH2 at 0 V. Apply `gain * nominal_voltage + offset_v` to CH1 segment
   endpoints. This includes the waveform's original bias. The added offset
   also changes nominal zero-level holds; it is not a change to device data.
   Supply **all** nominal endpoints (including unmeasured preset/prepost) as
   `nominal_levels`, and explicit programmed-voltage limits.
2. Hold LOAD (suggested starting value: 1e6 ohm), current ranges, wiring,
   pulse timing and measurement windows constant during calibration. Disable
   built-in LLEC. Finish autorange first; do not hide autorange repetitions
   inside each calibration acquisition. Fixed LOAD still affects the actual
   output, so voltage_limits are not limits on the internal generator voltage.
3. Return original target voltage and measured V1-V2 at the **same sample
   times**, with matched channel timestamps. Preserve rising/falling branches
   and all read pulses. Do not sort by voltage, independently normalize time,
   select only maxima, or interpolate across missing segments to force a fit.
   Targets must be recalculated at actual timestamps if sampling changes.
4. Reject invalid measurement status, clipping, missing segments, inadequate
   time resolution, and channel misalignment in the extractor. Supply
   `segment_ids` to enforce at least `min_points` samples in each supplied
   segment. The helper cannot discover a completely missing segment or decode
   PMU status flags from arrays alone. Twenty points is a software default,
   not proof of sufficient resolution for a particular frequency.
5. Use the existing session/try-finally and ABORT handling. The helper never
   suppresses KeyboardInterrupt or performs instrument cleanup itself.

The update fits `measured = slope * original_target + bias`, then adjusts the
drive gain and offset. Each gain step is at most 0.1; each offset step is at
most 0.2 V by default. Absolute gain/offset and programmed-voltage limits are
checked before acquisition. Waveform shape residuals and **every sample's**
voltage error must pass tolerance; rounded high-frequency waveforms cannot be
accepted simply because their peaks match. A single affine correction may not
fit history-dependent pulses; failure is an expected possible outcome.

### Proposed test-level settings

```python
ENABLE_AUTO_VOLTAGE_CALIBRATION = False
VOLTAGE_CALIBRATION_MAX_ATTEMPTS = 4  # total acquisitions, not extra retries
VOLTAGE_CALIBRATION_ATOL_V = 0.05
VOLTAGE_CALIBRATION_RTOL = 0.01
# voltage_limits must be chosen for the actual experiment and source range.
```

These are proposed adapter settings, not newly connected workflow parameters.

```python
result, applied_drive, report = acquire_with_auto_voltage_calibration(
    acquire_once,             # receives {"gain": ..., "offset_v": ...}
    voltage_extractor,        # returns target_voltage, measured_voltage,
                              # and optional segment_ids
    nominal_levels=all_original_segment_endpoints,
    voltage_limits=(-6.0, 6.0),  # example only: explicitly choose for experiment
    enabled=ENABLE_AUTO_VOLTAGE_CALIBRATION,
    max_attempts=VOLTAGE_CALIBRATION_MAX_ATTEMPTS,
    atol_v=VOLTAGE_CALIBRATION_ATOL_V,
    rtol=VOLTAGE_CALIBRATION_RTOL,
    on_acquired=save_attempt,  # (attempt, drive, raw_result); save BEFORE assessment
)
```

Disabled mode runs once without assessing or adjusting. Enabled mode returns
the accepted calibration acquisition; it does not append a formal read. If a
protocol needs a new preset and formal measurement, its adapter must perform
and record those explicitly. Each acquisition changes the device's history.
Do not compare an enabled run to a pristine first pulse without accounting for
these additional pulses.

`report` contains status, convergence, total attempts and each applied drive
and assessment. `on_acquired` permits immediate raw-data persistence; without
it, the module writes no files. Assessment/limit/nonconvergence failures raise
`VoltageCalibrationError` with `history` and `last_result`. An acquisition or
KeyboardInterrupt propagates directly; the session remains responsible for
shutdown and any partial-data handling. A failed calibration must not silently
continue as a calibrated measurement.

### Instrument distinction

The KXCI manual (Rev. D, May 2024, pp. 7-10/7-11) documents LLEC and LOAD.
The PMU user manual (Rev. C, May 2024, p. 2-23) describes built-in LLEC for
standard two-level pulses. This software helper makes no claim that built-in
LLEC works in Segment Arb mode; its feedback loop is implemented in Python.

Offline verification: `python -m unittest discover -s tests -p test_voltage_calibration.py`.

## 中文

`voltage_calibration.py` 是独立、需要显式启用的辅助模块。它不发送指令、不修改 LOAD、不启用仪器 LLEC，也不改动任何现有测试。
它校准的是测得的端口电压，而不是 YHO 层内部的电压。

### 适配器约定

与 `acquire_with_auto_current_range` 一样，本模块接收一个采集回调和一个提取函数。今后的 PV/PUND 适配器必须：

1. CH2 保持 0 V。对 CH1 各段端点施加 `gain * nominal_voltage + offset_v`，包括波形原有的偏置。
   附加的 offset 也会改变名义 0 V 保持段；这不是对器件数据的修改。
   以 `nominal_levels` 提供**全部**名义端点（包括不测量的 preset/prepost），并明确给出编程电压限制。
2. 校准期间保持 LOAD（建议起始值 1e6 Ω）、电流量程、接线、脉冲时序和测量窗口不变。关闭内置 LLEC。
   先完成自动量程，不要把量程重测藏在每次校准采集里。固定的 LOAD 仍会影响实际输出，
   因此 voltage_limits 不是内部发生器电压的限制。
3. 在**相同采样时刻**返回原始目标电压和测得的 V1-V2，两通道时间戳对齐。保留上升/下降分支和所有读取脉冲。
   不要按电压排序、单独归一化时间、只挑峰值，或跨缺失段插值来强行拟合。采样改变时，目标值必须按实际时间戳重新计算。
4. 在提取函数中拒绝无效测量状态、削波、缺失段、时间分辨率不足和通道错位。提供 `segment_ids`
   时，每个给出的段至少要有 `min_points` 个采样点。仅凭数组，本模块无法发现完全缺失的段，也无法解码 PMU 状态位。
   20 点只是软件默认值，不能证明对某个频率分辨率足够。
5. 使用现有的会话/try-finally 与 ABORT 处理。本模块从不吞掉 KeyboardInterrupt，也不自行做仪器清理。

更新步骤拟合 `measured = slope * original_target + bias`，再调整驱动 gain 和 offset。默认每步 gain
最多变化 0.1，offset 最多变化 0.2 V。采集前检查 gain/offset 绝对值和编程电压限制。波形形状残差和**每个采样点**的电压误差都必须在容差内；
高频下被圆滑的波形不能仅因峰值吻合就被接受。单一仿射校正可能无法拟合依赖历史的脉冲；失败是预期中可能出现的结果。

### 建议的测试级设置

```python
ENABLE_AUTO_VOLTAGE_CALIBRATION = False
VOLTAGE_CALIBRATION_MAX_ATTEMPTS = 4  # total acquisitions, not extra retries
VOLTAGE_CALIBRATION_ATOL_V = 0.05
VOLTAGE_CALIBRATION_RTOL = 0.01
# voltage_limits must be chosen for the actual experiment and source range.
```

这些是建议的适配器设置，并不是已经接入流程的参数。调用方式见英文部分的示例代码。

关闭时只采集一次，不评估也不调整。启用时返回被接受的那次校准采集，不会额外追加一次正式读取。
如果流程需要重新 preset 再正式测量，必须由适配器显式执行并记录。每次采集都会改变器件历史；
将启用校准的结果与未受扰动的首个脉冲比较时，必须考虑这些额外脉冲。

`report` 包含状态、是否收敛、总采集次数以及每次施加的驱动和评估结果。`on_acquired` 可用于立即保存原始数据；
不提供时本模块不写任何文件。评估失败、超出限制或不收敛时抛出 `VoltageCalibrationError`，附带 `history` 和 `last_result`。
采集本身的异常或 KeyboardInterrupt 直接向上传递；会话负责关断和部分数据的处理。校准失败不能悄悄当作已校准的测量继续。

### 与仪器功能的区别

KXCI 手册（Rev. D，2024 年 5 月，7-10/7-11 页）记载了 LLEC 和 LOAD。PMU 用户手册（Rev. C，2024 年 5 月，2-23 页）
说明内置 LLEC 用于标准两电平脉冲。本软件辅助模块不声称内置 LLEC 可用于 Segment Arb 模式；它的反馈回路由 Python 实现。

离线验证：`python -m unittest discover -s tests -p test_voltage_calibration.py`。
