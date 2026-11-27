# Volatile memristor: four-bit word response

## English

Current response after writing four-bit words. The word experiments (systematic / mixed / relaxation / param_sweep) and the two pulse-history experiments (experiments 2 and 3) share one waveform definition, execution path and data processing; the shared code is in `src/keithley4200/pmu/volatile*.py`. Instrument address, ranges, output folder and all parameters are at the top of each entry file.

With `PREVIEW_ONLY=True` the waveform is only shown in a window: no instrument connection, no output folder, no files. Use the figure window's save button to keep a picture.

### Where to start

| Entry | Purpose | Default plan |
|---|---|---|
| [systematic.py](systematic.py) | Repeat words one by one | Each word in `BLOCKS` repeated consecutively the given number of times |
| [mixed.py](mixed.py) | Mixed words | `WORDS` shuffled every round for `ROUNDS` rounds; or free combinations with `BLOCKS` |
| [relaxation.py](relaxation.py) | Relaxation read after a word | Write one word, then read `params['read_count']` times |
| [param_sweep.py](param_sweep.py) | Parameter sweep: find the parameters that best separate the 16 words | Baseline + one parameter changed at a time, `PASSES` passes |
| [history_overwrite.py](history_overwrite.py) | Experiment 2: old pulses -> wait -> new pulses -> consecutive reads | See "Experiments 2 and 3" below |
| [matched_current_decay.py](matched_current_decay.py) | Experiment 3: reads after fast write / slow write / write plus wait | See "Experiments 2 and 3" below |

With `REFERENCE_BEFORE_EACH=True` in systematic and mixed, a complete `0000` reference trial is added before every target word; with False the given words are repeated directly. **A real `0000` word and a reference trial are told apart by the role column.** The relaxation entry adds no references; with more repeats the word is written again to start each new relaxation curve.

### Single or separate execution

Every entry has:

```python
EXECUTION = 'single'       # The whole selected plan runs in one :PMU:EXECUTE.
# EXECUTION = 'separate'   # Each trial runs in its own EXECUTE; reference trials too.
PREVIEW_ONLY = True        # Check the preview/plan, then set False to measure.
```

For example, `0101` ×10 and `1001` ×10 without references: single is 1 EXECUTE, separate is 20. With a reference before each word: 1 and 40.

In single mode, after the last read pulse of a trial the PMU outputs `rest_s` of 0 V and goes straight to the next trial. This interval contains no Python, download or Excel time. Trials with different toff have different durations and start spacing; what is guaranteed is the programmed hardware timing, not equal start spacing across different conditions.

In separate mode the write and all reads of a trial are still in one EXECUTE, without the rest. After download, saving and switching the outputs off, the PC waits `rest_s` before configuring the next one; there is no wait after the last. Two EXECUTEs are also separated by communication and saving time, and the PMU is not guaranteed to drive 0 V while the PC waits. Host times are stored in the Execution sheet and are not exact hardware delays. Single downloads only after the whole plan, so an interruption can leave an incomplete acquisition; use separate when every trial must be on disk.

Before running, the program checks conditions, stored segment counts, spot point counts, and whether the shortest measurement window fits the 65536-point buffer. Waveforms that the instrument can slow down automatically are not rejected from requested rate × duration; only hard limits such as no feasible sample rate raise an error. Nothing is split, the acquisition mode is not changed and ranges are not replayed automatically. Repeated read pulses and identical sequence definitions are reused. Long sequence lists are sent in parts with the manual's `SEQ:LIST:ADD`.

### Free combinations in mixed

At the top of `mixed.py`:

```python
BLOCKS = [('1111', '0000', 10), ('1001', 5), ('0101', '0011', '1110', 2)]
```

The last item of each tuple is the block repeat count; any number of four-bit words can precede it. The example runs `(1111 -> 0000) ×10`, `1001 ×5`, `(0101 -> 0011 -> 1110) ×2`. Every word keeps its own complete write, reads and rest; words are never joined into 8- or 12-bit words. Repeated words are allowed, e.g. `('1111', '1111', '0000', 10)`.

`BLOCKS=None` uses the `WORDS + ROUNDS` mode; with BLOCKS set, WORDS/ROUNDS in the file are not used. From code: `mixed.run_test(blocks=[('1111', '0000', 10), ('1001', 5)])`; passing `words` or `blocks=None` uses WORDS + ROUNDS, and passing blocks together with words/rounds raises an error.

`SHUFFLE=False` keeps the given order exactly; True shuffles only the words inside each block, keeps the given order in the first round of each block and never mixes across blocks. TOFF_VALUES_S cycles by cumulative round (not reset between blocks); all words of one round use the same toff. Plan/orders record the block, cumulative round and repeat within the block. The preview shows representative waveforms per block and word; the plan table holds the actual order.

`SHUFFLE_FIRST_ROUND=True` also shuffles the first round (by default shuffling starts from round 2). With `RANDOM_SEED=None` a seed is generated and printed for each run; the seed used is saved in Parameters (metadata.seed). An integer reproduces the same order.

`SAVE_EACH_ROUND=True` saves every round separately: `SAVE_DIR/mixed_<time>[_seed<seed>]/round_001/run_r001.xlsx` plus that round's figures. Between rounds (separate mode) the program waits `rest_s`; at the end it writes `all_rounds.xlsx` and `all_rounds_*` summary figures.

### Parameter sweep (param_sweep.py)

Purpose: compare how well the 16 words can be told apart in a single read under different write/read parameters.

- **Condition**: a complete parameter set. With `MODE='one_at_a_time'`: the baseline plus each value in `SWEEP` changed alone (the rest stay at baseline); with `MODE='grid'`: every combination. `EXTRA_CONDITIONS` adds hand-written combinations (e.g. the same total write time split differently). Identical parameter sets run once.
- **Pass**: every condition once, in a new random order each pass (controlled by `RANDOM_SEED`; a generated seed is written into the folder name). `PASSES` passes, so slow drift is spread over all conditions.
- **One condition in one pass**: each word in `WORDS` once, shuffled, each preceded by a 0000 reference. It is an ordinary `run_plan` in its own folder.
- Default `WORDS` = `1000/0100/0010/0001/1111`: the four single-bit words give the four bit weights and 1111 checks additivity. The weights and the single-trial noise sigma predict the single-shot accuracy for all 16 words, `predicted_acc_16` (Gaussian, nearest level; chance is 6.25 %). One condition per pass takes only 10 trials, three times faster than all 16 words. With `list(ALL_16[1:])` all 15 non-zero words are measured and the measured leave-one-pass-out accuracy `decoded_acc_16` is added.
- `PREVIEW_ONLY=True` lists the conditions (bit duration, word duration, time per pass) and estimates the total time without connecting.

Output `SAVE_DIR/sweep_<time>_seed<seed>/`:

| File | Content |
|---|---|
| `pass_01/c03/run_r001.xlsx` … | Raw data per condition and pass, same format as systematic/mixed |
| `sweep_settings.json`, `pieces.json` | All condition parameters, execution order and the location of each piece |
| `sweep_summary.xlsx` | Ranking (by `predicted_acc_16`, with weights, sigma, ±SE), Conditions, Weights, WordStats, Deltas (every ΔI and whether it was flagged), Pieces |
| `sweep_ranking.png` | 16-word accuracy per condition (± leave-one-pass-out SE) |
| `sweep_weights.png` | The four bit weights and the single-trial noise sigma per condition |
| `sweep_by_parameter.png` | one_at_a_time: one column per parameter, its values on the x axis (grey line = baseline) |
| `sweep_drift.png` | Reference current over time, to check drift |

The summary is rewritten after every pass, so a stopped sweep still has usable results; `param_sweep.analyze_results(folder)` rebuilds it from the piece files. ΔI values more than 5×MAD from the median of the same condition and word (usually a bad reference read) are excluded from the statistics but kept in the Deltas sheet.

Suggested workflow: coarse sweep with the default five words, then a `grid` sweep of the one or two most influential parameters, then confirm the chosen condition with a full random 16-word run in `mixed.py`.

### Waveform and timing of one word

`0101` is four fixed-length bit slots executed left to right. A 1 outputs `write_v`; a 0 holds 0 V for the whole slot and is never skipped. Each slot lasts `rise_s + dwell_s + fall_s`, where `dwell_s` is the plateau only. The first three slot gaps use `toff_s`; from the end of slot 4's fall to the start of the first read rise uses the separate `read_delay_s`.

Each 1 slot is 0 -> write_v -> write_v -> 0, with rise `rise_s`, fall `fall_s` and plateau `dwell_s`, **excluding the edges**. The defaults (100 µs plateau, 100 ns edges) give 100.2 µs per slot; a 0 slot keeps the same length. Preconditioning write pulses use the same definition.

**A "1" made of several pulses (`pulse_count`, `pulse_gap_s`)**: rise -> plateau -> fall -> 0 V wait of `pulse_gap_s` is one unit; each bit repeats the unit `pulse_count` times, including the wait of the last unit. A "0" uses the same unit and count at 0 V, so every slot lasts `pulse_count × (rise_s + dwell_s + fall_s + pulse_gap_s)` and the bits of different words start at the same times. `toff_s` only appears between adjacent bits; `read_delay_s` counts from the end of bit 4 (including its last `pulse_gap_s`). `write_measure_type` applies to every unit: with type 1 each bit returns `pulse_count` points. The defaults `pulse_count=1`, `pulse_gap_s=0` give one pulse per bit. The first `pulse_count−1` units run as a hardware loop and the last unit shares a sequence with the following gap, so stored segments barely grow with `pulse_count`; in single mode, however, the execution list grows (about 960 entries for 16 words × 3 rounds with `pulse_count>1`). The manual gives no list-length limit, so check large single plans on the instrument first, or use separate. The pulse-history experiments (2 and 3) still set pulse counts with `prep_pulses`/`new_pulses` and reject `pulse_count>1`.

Then `read_count` read pulses follow, with plateau `read_dwell_s` and their own edges `read_rise_s`, `read_fall_s`; the total width is the sum of the three. `read_gap_s` is the gap from the end of one read pulse to the start of the next; the start spacing is `read_rise_s + read_dwell_s + read_fall_s + read_gap_s`. The rest only sits between complete trials, never between reads: a hardware 0 V segment after the reads in single mode, a PC wait after download and saving in separate mode.

Read voltage and count follow each entry's settings; library defaults are a 100 µs plateau and 100 ns edges. Each pulse is averaged over 20%–80% of the read plateau: `read_window_start_fraction=0.2`, `read_window_stop_fraction=0.8`. With a 100 µs plateau that is 20–80 µs after the plateau starts, or 20.1–80.1 µs from the start of the read pulse with a 100 ns rise. With a 200 µs plateau the window becomes 40–160 µs automatically. For Segment Arb the fractions are converted to seconds inside the plateau segment; post-processing timestamps add the read rise offset. Write edges do not change read edges. The first read is the word response; all reads form the relaxation curve. Relaxation times are the actual sample timestamps minus the end of slot 4; software waits are not counted as in-pulse timing.

### The intervals and what they control

- `pulse_gap_s`: inside a "1" (or "0"), the 0 V wait after each unit's fall; usually 0 with `pulse_count=1`.
- `toff_s`: 0 V gap between adjacent write pulses/bit slots.
- `read_delay_s`: 0 V wait from the end of the last write pulse/bit slot to the first read. Changing TOFF_VALUES_S in mixed changes only the bit gaps, not this wait.
- `read_gap_s`: 0 V gap between adjacent read pulses.
- `rest_s`: in single mode a hardware 0 V wait after the last read pulse (kept for the last trial too); in separate mode no rest sequence is generated, the PC waits after download, saving and switching the outputs off, and there is no wait after the last trial.

Experiments 2 and 3 also set read_delay_s in params; a positive wait_s of recipe A still sets the whole wait between write and read, and read-only references start reading immediately.

Plans and statistics record read_delay_s so data with different read delays are never treated as one condition. For older word data without this field the offline analysis uses each row's toff as the read delay; older experiment 2/3 data keep the delay recorded in their plan. Existing data are not rewritten.

KXCI requires at least 3 segments per sequence (-958). The shared word builder splits stand-alone unmeasured 0 V waits evenly into at least 3 segments, keeping the total time, the 10 ns grid and the 20 ns–1 s per-segment limits; this covers the preconditioning recovery and the stand-alone waits of experiments 2/3. A stand-alone wait shorter than 60 ns cannot form 3 segments and is reported when the plan is built; 20 ns gaps or rests that are part of an existing word/read sequence are not affected. Separate executes the whole "write -> read delay -> all reads" each time and never splits it at internal sequences; the rest is timed by the PC after the execution. settings records rest_timing; older data without it are rebuilt offline with the hardware rest timing.

In single mode the rest is appended to the sequence of the last read pulse instead of a separate rest sequence. The first read_count-1 reads use a "read + read_gap" loop and the last read uses "read + rest" once, so the rest is not repeated with every read. A 2 s rest is still split into two segments (KXCI allows at most 1 s per segment), inside the same sequence as the three segments of the last read. Separate never puts the rest into the waveform; the PC waits between executions.

### Capacity of one execution

Each channel stores at most 2048 segments and 512 sequences; KXCI sequence loops range from 1 to 1e12. Stored segments are summed over defined sequences; repeated calls of the same sequence and hardware loops reuse storage, so the execution-list length is not the number of distinct sequences. KXCI manual pages 7-56/7-57 give no separate limit for the total number of list entries; 512 is not a list-length limit, and LIST:ADD does not extend hardware storage.

The 65536-point return buffer per channel is a separate limit. Spot returns one point per read, so without write sampling a plan returns about trials × read_count points (reference trials included); with write_measure_type=1 add one point per write plateau. Waveform capture is limited by the measured duration and the shortest window together; automatic rate adjustment cannot make arbitrarily long plans fit.

Before the preview and before connecting for a measurement, the maximum stored segments, sequence definitions, list entries and returned points per channel and EXECUTE are printed (no fixed point count is invented for waveform). An oversized single plan raises an error; shorten it or choose separate. Separate must still fit each word with all its reads in one execution. When the timing does not allow software gaps, shorten the single plan instead of letting an automatic split pretend to be continuous.

Hardware storage source: [Tektronix 4200A-SCS datasheet, Segment ARB and timing](https://www.tek.com.cn/datasheet/4200a-scs-parameter-analyzer). KXCI command/buffer sources: the [parameter reference](../../../reference/manuals/PARAMETER_LIMITS.md) and manual pages 7-7, 7-24, 7-48, 7-56/7-57.

### Acquisition is independent of execution

```python
params['capture'] = 'spot'      # MEAS:TYPE=1: each read window returns one mean.
# params['capture'] = 'waveform' # MEAS:TYPE=2: full V/I/t of read pulses and read gaps; write segments follow write_measure_type.
```

The three word entries default to spot, suitable for whole-plan checks and many reads. Spot never averages across reads (types 3/4 are not used). Waveform averages the same 20%–80% read plateau window in post-processing; the trailing 2 s of 0 V is not sampled. Full waveforms are expensive and usually used for short plans or separate mode. The default `sample_rate=None` sends no `SAMPLE:RATE`, leaving the instrument to adjust from its INIT default; a number sends that request, which the instrument may still adjust. No fixed waveform point count is assumed before running; post-processing uses the actual timestamps and returned points. All parameters are listed in each entry's `params`; per-call overrides take precedence.

Raw currents keep the instrument sign and each channel is plotted separately; the grounded channel's current is usually opposite to the driven channel. Status codes are saved as returned; `near_range` is only a near-range hint, not a full hardware status decode. Choose the fixed current range for the device; it is a measurement range, not a compliance. These entries use the two channels of PMU1 with the 10 V source range/RPM, so endpoints are limited to ±10 V; the 40 V range is never selected automatically.

`params['read_measure_type']` sets read acquisition (0 not sampled but read pulses still applied, 1 window mean, 2 full waveform); write acquisition is set by `params['write_measure_type']` (0 not sampled, 1 plateau mean, 2 waveform with edges). A call can override it once with `params_override={'read_measure_type': 2}`. Full waveform data are saved in Raw; read currents and ΔI still come from the configured plateau window. Read mode 0 produces no Reads / ΔI results or read plots; raw write data are still saved if write acquisition is on. Both waveform acquisitions share the 65536-point budget per channel, and sampled 100 ns edges set a minimum sample rate. When the limit is exceeded, reduce the trials per execution or choose `EXECUTION='separate'` explicitly; separate turns the rest into a PC wait and no longer keeps continuous hardware timing for the whole plan. The code never splits plans or changes pulse parameters automatically.

#### Write-segment acquisition (independent of reads)

The params of the five entries provide `write_measure_type`, default 0: 0 does not sample write segments; 1 uses type 1 on each write plateau segment and saves the spot mean of the whole plateau (four write points per four-bit word); 2 uses type 2 on the write rise, plateau and fall and saves the full pulse waveform. 0 bits are sampled over the same duration at 0 V; toff gaps, the read delay and the rest are outside this setting. Experiments 2/3 use the same setting for their write trains. Explicit preconditioning is never sampled.

`capture` still controls the following reads: for example `write_measure_type=1, capture='spot'` saves four write plateau means and every read mean; `write_measure_type=2, capture='spot'` saves the write waveform and every read mean. All raw points are saved with the same execution, keeping both channels' V/I/t/status and trial numbers; Excel Reads and statistics still use only the read windows. The write acquisition settings are recorded in settings and the Excel parameter sheet. KXCI manual 7-44 allows a different measurement type per segment.

### Saving data

Every entry defaults to `raw_storage='excel', save_plots=True`: one workbook per run, saved directly in `SAVE_DIR`. Example:

`run_r001.xlsx`

Files are named `run_r001.xlsx`, `run_r002.xlsx`, numbered automatically so nothing is overwritten. The experiment name and detailed parameters are in Parameters; scan order, words and repeats are in Plan. Raw (split into Raw_2 etc. beyond the Excel row limit) holds the raw data of every EXECUTE, distinguished by the execute column; the other sheets hold parameters, plan, extracted results, execution log and state. Raw data are written atomically before extraction and before the next INIT; after an interruption the last successful workbook remains. Excel mode rewrites the accumulated data at every checkpoint; long waveform measurements can use the CSV compatibility mode instead. When another program (virus scanner, indexer, Excel) holds the workbook, saving retries for about 15 s; if it is still locked the measurement continues with the data in memory and the next save rewrites the whole workbook; if the final save still fails, the data go to `run_rNNN_saved_<time>.xlsx`. Other disk errors stop immediately, before the next EXECUTE.

Figures are saved automatically after the measurement, next to the workbook with the same `run_rNNN` prefix. With paired references `run_rNNN_deltaI_CH1.png` is also saved: x is the measurement trial number, y is the first-read current minus the first-read current of the paired reference (µA). Records without a reference get no ΔI; neighbouring measurements are never used as references. For Excel only, call `run_test(..., save_plots=False)`. `analyze(r"full workbook path.xlsx")` rebuilds the analysis and returns the path of the `..._analysis.xlsx` next to it, with analysis-prefixed figures; the raw workbook is not overwritten. `raw_storage='csv'` uses the CSV compatibility mode below; CSV folders can also be passed to `analyze`. Preconditioning is saved as `run_rNNN.xlsx` in the same folder, sharing the numbering; its settings are in Preparation. Previews still save nothing and never connect.

#### Figures and statistics

- `response_CH*.png`: first-read current per trial, and the mean ± sample SD of each word. With `read_count>1` the right panel averages each read index separately (read 1, 2, 3… as offset groups); reference subtraction uses the n-th read of the reference for the n-th read.
- With `read_count>1` CorrectedReads (per-read reference subtraction) and ReadStatistics (n, mean, SD and mean read time per condition × read index) are added. Corrected, Statistics, BlockStatistics and the deltaI plot still use the first read only.
- `PLOT_CHANNELS` at the top of each entry selects the plotted currents: `(1,)` I1 only (default); `(1, 2)` adds `_CH2` versions of the response, relaxation, deltaI and block-mean plots. Both channels are always saved; the setting is recorded in Parameters and reused by offline analysis, or set once with `analyze(path, plot_channels=(1, 2))`.
- `relaxation_CH*.png`: time–current curve after the word; repeated trials of the same word and condition are averaged by read index, single reads are in the Reads sheet.

The block summary plot averages the first-read current of each block's measurements over the repeats: left mean(abs(I)), right mean(I - paired reference), error bars = sample SD. BlockStatistics holds the values; without references no ΔI is invented.

Corrected value = first read of the target word − first read of the reference just before it. Without a reference the raw value is saved/plotted and the corrected column is empty. Statistics are grouped by word, write voltage, slot width and toff so conditions are never mixed; SD uses ddof=1 and is empty for a single value. Incomplete downloads, misaligned timing or read windows without valid data stop the run instead of producing an empty "successful" result.

#### CSV compatibility mode

These files are written only with `raw_storage='csv'`, one folder per measurement:

- `orders.csv`: exact order, word, reference/word role, pair and conditions. Read word as a string so leading zeros are kept.
- `settings.json`: full configuration, execution mode, acquisition mode, instrument ranges and metadata.
- `execute_0001.csv` etc.: raw two-channel V/I/t/status of each EXECUTE, expected point counts and per-channel trial numbers. One file for single, one per trial for separate. Raw samples are not repeated in Excel.
- `summary.xlsx`: Parameters, Plan, Trials, Reads, Corrected, Statistics, Execution, State. Updated after each EXECUTE; the next one starts only after the raw data are on disk.

Offline reprocessing of a CSV folder: `systematic.analyze("run folder")` (the other entries have the same function), or `python -m keithley4200.pmu.volatile_results "run folder"` where the library is importable. Results go to the folder's `analysis` subfolder without overwriting raw data; only the continuous prefix of saved executions is processed and marked complete or not.

CSV files use the European format: semicolon separators, decimal commas and a UTF-8 BOM, so Excel with semicolon-separated regional settings opens them directly. orders.csv matches execute_*.csv; numbers keep 17 significant digits. Offline analyze also reads the older comma-separated/decimal-point format. Existing files are not rewritten.

### Calling from code

From the repository root (as for the other experiments, `src/keithley4200` must be importable):

```python
from measurements.pmu.volatile_memristor import systematic, mixed, relaxation

# One plan: 0101 ×10, then 1001 ×10, with fixed hardware spacing.
systematic.run_test([('0101', 10), ('1001', 10)], execution='single', preview_only=True)

# The same plan in separate mode with full waveforms.
systematic.run_test([('0101', 10), ('1001', 10)],
                    execution='separate', params_override={'read_measure_type': 2},
                    preview_only=True)

# Reusable single-word calls; two calls are two independent runs without exact spacing.
systematic.run_code('0101', repeats=10, execution='single',
                    params_override={'capture': 'spot'}, preview_only=True)
systematic.run_code('1001', repeats=10, execution='single',
                    params_override={'capture': 'spot'}, preview_only=True)

# The mixed order is given explicitly; shuffling is optional.
mixed.run_test(['0101', '1001', '0001'], rounds=10,
               toffs=[1e-6], shuffle=False, preview_only=True)

# Write once, then read every 1 ms (end to start).
relaxation.run_test('0101', params_override={'read_count': 1000, 'read_gap_s': 1e-3},
                    preview_only=True)
```

All examples are previews; set `preview_only=False` to measure and check `inst`, `channels`, `current_ranges` and `save_dir`. The entry scripts can also be run directly after editing their top settings. Read pulses may disturb the device, so this measures relaxation under repeated reads; compare by lowering `read_v` or changing `read_gap_s`.

### Experiment 1 full protocol (960 trials)

In the experiment 1 protocol A/B/C/D are steps of one experiment; here they are separate callable entries. The `exp1_orders.csv` referenced by the protocol is not in the repository, so the original random order of the last 29 rounds cannot be restored; the first round keeps the documented order of the 16 words and later rounds can be regenerated with a fixed seed:

```python
from keithley4200.pmu.volatile_protocol import FIRST_ROUND
mixed.run_test(list(FIRST_ROUND), rounds=30, toffs=[1e-6, 10e-6, 100e-6],
               reference=True, shuffle=True, seed=20261104,
               execution='single', params_override={'capture': 'spot',
               'read_window_start_fraction': 0.6, 'read_window_stop_fraction': 0.9}, preview_only=True)
```

This keeps the documented word order and uses the plateau convention: 60%–90% of the read plateau. To reproduce the original 100 µs total width with a 60–90 µs window from the pulse start exactly, set `read_dwell_s = 100e-6 - read_rise_s - read_fall_s` and the fractions to `(60e-6 - read_rise_s) / read_dwell_s` and `(90e-6 - read_rise_s) / read_dwell_s`; the library default window is 20%–80% of the plateau. Each round has 32 trials, 960 in 30 rounds, 10 rounds per toff. The seed only sets the word order of each round and **never changes the bit order inside 0101**. With `shuffle=False` every round uses the given order. Only measurements save the complete `orders.csv`; previews write nothing. The measurement runs the compiled plan, nothing is randomised during the run. A saved plan can be read (`volatile_results.read_saved_csv(path, dtype={'word': str})`, with volatile_results imported from keithley4200.pmu; both formats are recognised) and replayed unchanged with `keithley4200.pmu.volatile.run_plan`; word must stay a four-character string.

For the documented preconditioning, bring the external temperature controller to 373 K first, then call `run_preparation(preview_only=False)` of any entry, e.g. `systematic.run_preparation(preview_only=False)`; its settings are in that file's `PREPARATION`. It waits 20 min in software, outputs 200 write pulses of 7 V with a 100 µs plateau (1 µs apart) in one EXECUTE, then 600 s of 0 V recovery in hardware. Other entries never repeat these steps automatically, do not control the temperature controller and do not claim 373 K was measured. There is manual/software time between preconditioning and the main test.

### Experiments 2 and 3: pulse-history entries

- `history_overwrite.py`: experiment 2, P old pulses -> wait W -> n new pulses -> consecutive reads. Edit PREP_COUNTS, WAIT_VALUES_S, NEW_COUNTS at the top or write CONDITIONS directly. ESSENTIAL_ONLY=True selects the four key conditions P=0/20, W=1 ms, n=0/10.
- `matched_current_decay.py`: experiment 3, F fast write, S slow write, A write plus wait, then consecutive reads. RECIPES at the top set pulse count, in-train toff and post-write wait independently. Start with rounds=2 and adjust the pulse counts by hand until the first-read currents are close, then run the full repeats; the program does not calibrate or replay writes automatically.

Both default to PREVIEW_ONLY=True, EXECUTION='single', ENABLE_REFERENCE=False and 100 spot reads, with 7 V write / 2 V read, 100 µs plateau, 100 ns edges, 1 µs read gap and a 2 s final rest. The default read window is 60%–90% of the plateau, 60.1–90.1 µs from the pulse start; it follows the plateau convention and can be changed to 20%–80%. Their parameters are independent of systematic/mixed/relaxation.

In experiment 2, W lies strictly between the end of the old train and the start of the new train: with P=0 the wait W still happens, and with n=0 the read delay follows W directly. params['read_delay_s'] (default 1 µs) lies between the end of the new train (or W) and the first read. In experiment 3, F/S use params['read_delay_s']; a positive wait_s of A replaces this delay, by default exactly 100 ms after the last write pulse. Waits inside write/read are part of the hardware waveform; separate splits only between complete trials, and the rest between trials is timed by the PC. With references on, each reference trial is its own separate execution too.

A `0000` word differs from a read-only reference: 0000 keeps four 0 V bit slots and their gaps, while the reference here starts reading immediately, without four empty slots, and does not reset the device. ENABLE_REFERENCE=False saves raw values and leaves the corrected values empty; True adds a read-only reference with the same reads before each measurement and subtracts it read by read, instead of subtracting one first-read value from the whole curve. The reference is a background comparison and cannot replace a reset.

The default ORDER_CSV=None repeats the conditions/recipes at the top ROUNDS times, without shuffling. Set ORDER_CSV to exp2_orders.csv or exp3_orders.csv from the protocol design to use an existing order. The CSV sets write voltage, write plateau, in-train toff, write pulse count, wait and n_reads per row; read voltage, edges, window, read gap and rest still come from params. ENABLE_REFERENCE selects whether paired references are kept; ROUNDS selects the first rounds, and ESSENTIAL_ONLY in experiment 2 filters the key conditions and their references. The source file is not changed; the chosen order is recorded in the run's orders.csv and Plan sheet, and source_trial keeps the trial number within the source round.

```python
from measurements.pmu.volatile_memristor import history_overwrite, matched_current_decay

history_overwrite.run_test([(20, 1e-3, 10), (0, 1e-3, 10)], rounds=2,
                           reference=False, preview_only=True)
matched_current_decay.run_test(rounds=2, reference=True, preview_only=True)

# Original random order table with references; set preview_only=False to measure.
history_overwrite.run_test(order_csv="data/volatile_memristor/exp2_orders.csv",
                           reference=True, rounds=10, preview_only=True)
```

They reuse raw-first saving, Excel checkpoints, two-channel reads, single/separate execution and the preview window. Waveform building and history analysis are in src/keithley4200/pmu/volatile_history.py; batching reuses volatile_protocol and execution reuses volatile.run_plan.

Extra Excel sheets: CorrectedReads holds per-read reference subtraction; CurveStatistics the mean and sample SD per condition and read index; Comparison records, for each experiment 2 round, (P20,n10)-(P20,n0), (P0,n10)-(P0,n0) and their difference, summarised over rounds in ComparisonStatistics; DecayMetrics records experiment 3 first-read current, read50/read1 and the first read index that reaches half of the first read, summarised by recipe and parameters in DecayStatistics. Without all key conditions the four-condition comparison is not computed; ratios stay empty with fewer than 50 reads or a zero first read, and the half-time stays empty if the current never drops to half.

Figures show the first-read response per condition and the consecutive read curves (mean ± SD), net values with references and raw values without. Read pulses themselves can affect the response, so the curves describe change under repeated reads. Each entry's analyze(run folder) rebuilds the same tables and figures from the raw data.

### Shared code and verification

The entries reuse PMUSession, execute_segARB_test, two-channel buffered reads, output shutdown, waveform preview, atomic saving and file-name reservation. Setup errors are checked with `:ERROR:LAST:GET` before EXECUTE; current ranges are never changed and waveforms are never replayed automatically. Long `SEQ:LIST` lists are sent in parts; short lists of other experiments are sent unchanged, and the offline DryRun supports LIST:ADD.

Manual sources are in the [parameter reference](../../../reference/manuals/PARAMETER_LIMITS.md): MEAS:TYPE on 7-44, TIME on 7-52, LIST and LIST:ADD on 7-56/7-57. Tests use a simulator to check timing, execution counts, extraction, saving order and failure paths; real device responses and instrument timing must be checked on the instrument.

Library roles:

- `volatile_protocol.py`: the word encoder, parameter checks, plan generation and single/separate compilation shared by the experiments.
- `volatile.py`: execution, download, per-execution saving, preview and optional preconditioning.
- `volatile_results.py`: read-window extraction, reference subtraction, statistics, plots and offline reanalysis.

Library modules never import `measurements`. Each entry's `build_waveform()` calls the shared encoder with that file's parameters; `run_test()` chooses the words and repetition of the experiment.

Older data: offline analysis still reads files saved with `slot_s` (total slot width) and converts them to the plateau `dwell_s` by subtracting the original rise/fall times, without changing the raw time axis. New configurations, order tables and statistics use `dwell_s`; reads use the plateau `read_dwell_s` with separate `read_rise_s` / `read_fall_s`.

The block-by-block test prepares one preview window per block and shows them together; `1111 ×10` and `1001 ×10` give two windows. Each window shows one example trial with the repeat count in the title, at most the first 10 reads, and the trailing 0 V wait omitted (noted in the title). Mixed/relaxation previews merge identical examples by word, role and waveform parameters instead of opening a window per repeat; the 0000 reference is labelled separately. The upper blue line is the programmed write/read voltage of the first channel, the lower red line the 0 V setpoint of the second channel, with the actual channel numbers in the title; neither is a measured current. The measurement keeps every repeat, read and wait. `run_preparation(preview_only=True)` likewise shows one preconditioning pulse without saving or waiting. Measurements never produce preview figures; raw data and result figures are saved as described above.

In older data the total width `read_width_s` is converted to the read plateau by subtracting the shared rise/fall; older absolute windows and total-width fraction windows are first turned back into absolute offsets and then into plateau fractions, so the waveform and sampling times are unchanged. New configurations and settings store the plateau time, separate read edges and plateau fractions; the Reads sheet still records the converted seconds.

Each entry provides `SEGARB_OPTIONS` at the top: default `ENABLE_CONNECTION_COMP=False`, `ENABLE_LOAD_CONFIG=False`, `LOAD_RESISTANCE=1e6`, `ENABLE_LLEC=False`. It is used by that entry's `run_test()` / `run_code()` and an explicitly called `run_preparation()`; `segarb_options={...}` overrides some options once without changing the file. The effective configuration is recorded in the parameter sheet.

With `ENABLE_LOAD_CONFIG=False` no LOAD command is sent and `LOAD_RESISTANCE` is only a stored value; it is sent once enabled. Connection compensation and LLEC use the existing library implementation. No sample rate is set by default; an explicit SAMPLE_RATE in segarb_options is also sent as a manual request; a non-None sample_rate in params takes precedence.

## 中文

四位编码写入后读取电流响应。编码实验（systematic / mixed / relaxation / param_sweep）和两个脉冲历史实验（实验二、三）共用同一套波形定义、执行和数据处理，公共代码在 `src/keithley4200/pmu/volatile*.py`。仪器地址、量程、保存路径和全部参数都在各入口文件顶部。

`PREVIEW_ONLY=True` 时只弹窗显示波形，不连接仪器、不创建输出目录、不保存文件；需要留图时用图窗的保存按钮。

### 从哪里开始

| 入口 | 用途 | 默认计划 |
|---|---|---|
| [systematic.py](systematic.py) | 逐编码重复 | `BLOCKS` 里每个编码按给定次数连续重复 |
| [mixed.py](mixed.py) | 混合编码 | `WORDS` 每轮打乱顺序，共 `ROUNDS` 轮；也可用 `BLOCKS` 自由组合 |
| [relaxation.py](relaxation.py) | 编码后连续读取弛豫 | 写一次编码，之后连读 `params['read_count']` 次 |
| [param_sweep.py](param_sweep.py) | 参数扫描：找让16个编码最好区分的参数 | 基准 + 每次只改一个参数，共 `PASSES` 遍 |
| [history_overwrite.py](history_overwrite.py) | 实验二：旧脉冲 → 等待 → 新脉冲 → 连读 | 见下文“实验二、三” |
| [matched_current_decay.py](matched_current_decay.py) | 实验三：快写/慢写/写后等待后连读 | 见下文“实验二、三” |

systematic 和 mixed 的 `REFERENCE_BEFORE_EACH=True` 时，每次目标编码前增加一个完整的 `0000` 参考 trial；关闭时直接重复指定编码。**真正的 `0000` 编码和参考 trial 用 role 字段区分。** 弛豫入口不添加参考；重复次数增加时，才重新写编码开始下一条弛豫曲线。

### 整组/分次切换

所有实验入口都有：

```python
EXECUTION = 'single'       # 整个选定计划只执行一次 :PMU:EXECUTE。
# EXECUTION = 'separate'   # 每个 trial 单独 EXECUTE；参考 trial 也单独执行。
PREVIEW_ONLY = True        # 检查预览/计划后，改 False 才实测。
```

例如不加参考时，`0101` ×10、`1001` ×10：single 是1次 EXECUTE；separate 是20次。开启每次参考后，分别是1次和40次。

single 下，每个 trial 最后一个读取脉冲结束后，PMU输出 `rest_s` 的0 V，然后直接开始下一个 trial。这段间隔没有 Python、下载和Excel保存耗时。若不同 trial 的 toff 不同，其总时长和起点间隔也不同；保证的是设定的硬件时序，并非强行令所有不同条件的起点间隔相同。

separate 下，写入和全部读取仍在同一次EXECUTE中；波形不含rest。完成下载、保存和关输出后，由PC等待 `rest_s` 再配置下一次；最后一次完成后不额外等待。两次EXECUTE之间还包含通信和保存耗时，PC等待期间不保证PMU驱动0 V。主机耗时存入 Execution 表，不能当作精确的硬件延时。single 只在整组完成后下载，运行中断可能留下不完整采集；需要逐次落盘时选 separate。

程序先校验条件、存储段数、spot返回点数以及最短测量窗口与65536点缓存是否能同时满足。不会按请求采样率×时长提前拒绝可自动降速的波形；仅无可行采样率等硬约束直接报错，不自动拆组、不自动换采集模式、不换量程重放。重复的读脉冲和相同序列定义会复用。共享库对长序列列表使用手册的 `SEQ:LIST:ADD` 分段下发。

### Mixed 自由组合

在 `mixed.py` 顶部设置：

```python
BLOCKS = [('1111', '0000', 10), ('1001', 5), ('0101', '0011', '1110', 2)]
```

每个tuple最后是整组重复次数，前面可以放任意多个四位编码。上例依次执行 `(1111 → 0000) ×10`、`1001 ×5`、`(0101 → 0011 → 1110) ×2`。每个编码都单独包含完整的编码、读取和rest，不会拼接成8位/12位编码。重复编码也允许，例如 `('1111', '1111', '0000', 10)`。

`BLOCKS=None` 使用 `WORDS + ROUNDS` 模式；设置BLOCKS后，文件中的WORDS/ROUNDS不参与计划。函数调用用 `mixed.run_test(blocks=[('1111', '0000', 10), ('1001', 5)])`；显式传 `words` 或 `blocks=None` 使用 WORDS + ROUNDS 模式，同时显式传blocks与words/rounds会报错。

`SHUFFLE=False` 严格按给定顺序；True只打乱各block内部的编码顺序，每个block首轮保持给定顺序，不跨block混洗。TOFF_VALUES_S按累计轮次循环（跨block不重置），同一轮内所有编码使用相同toff。Plan/orders保存block、累计round和block内repeat。预览按block和编码显示代表波形，实际顺序以计划表为准。

`SHUFFLE_FIRST_ROUND=True` 时第一轮也打乱（默认只打乱第2轮起）。`RANDOM_SEED=None` 时每次运行自动生成一个种子并打印，实际种子写进 Parameters 的 metadata.seed；填整数可复现同一顺序。

`SAVE_EACH_ROUND=True` 时每轮单独保存：`SAVE_DIR/mixed_<时间>[_seed<种子>]/round_001/run_r001.xlsx` 和该轮的图，轮与轮之间（separate 模式）按 `rest_s` 等待；全部结束后另存 `all_rounds.xlsx` 和 `all_rounds_*` 汇总图。

### 参数扫描（param_sweep.py）

目的：比较不同写入/读取参数下，16 个编码单次读出能分对多少。

- **条件**：一套完整参数。`MODE='one_at_a_time'` 时 = 基准 + `SWEEP` 里每个参数单独换值（其余保持基准）；`MODE='grid'` 时 = 所有组合。`EXTRA_CONDITIONS` 可手写任意组合（例如总写入时间相同、拆法不同）。完全相同的参数只测一次。
- **遍**：所有条件各测一次，条件顺序每遍重新打乱（`RANDOM_SEED` 控制，自动生成时写进文件夹名）。共 `PASSES` 遍，慢漂移因此平均分到所有条件上。
- **一个条件的一遍**：`WORDS` 里每个编码各一次、顺序打乱、每个前面有 0000 参考，就是一次普通的 `run_plan`，单独一个文件夹。
- 默认 `WORDS` = `1000/0100/0010/0001/1111`：4 个单 bit 编码直接给出 4 个 bit 的权重，1111 检查可加性。用权重和单次噪声 sigma 推算全部 16 个编码的单次准确率 `predicted_acc_16`（高斯、最近电平；随机猜 6.25 %）。一个条件一遍只要 10 次 trial，比测全部 16 个快 3 倍。换成 `list(ALL_16[1:])` 则直接测 15 个非零编码，并额外给出实测的留一遍解码准确率 `decoded_acc_16`。
- `PREVIEW_ONLY=True` 只列条件表（每位时长、编码总时长、每遍耗时）并估算总时间，不连接仪器。

输出 `SAVE_DIR/sweep_<时间>_seed<种子>/`：

| 文件 | 内容 |
|---|---|
| `pass_01/c03/run_r001.xlsx` … | 每个条件每遍的原始数据，格式同 systematic/mixed |
| `sweep_settings.json`、`pieces.json` | 全部条件参数、执行顺序和每段文件位置 |
| `sweep_summary.xlsx` | Ranking（按 `predicted_acc_16` 排序，含权重、sigma、±SE）、Conditions、Weights、WordStats、Deltas（每次 ΔI 和是否被判为异常）、Pieces |
| `sweep_ranking.png` | 各条件的 16 编码准确率（± 留一遍 SE） |
| `sweep_weights.png` | 各条件 4 个 bit 的权重和单次噪声 sigma |
| `sweep_by_parameter.png` | one_at_a_time：每个参数一列，横轴为取值（灰线 = 基准） |
| `sweep_drift.png` | 参考电流随时间，检查漂移 |

每测完一遍就重写一次汇总，中途停掉也有可用结果；`param_sweep.analyze_results(文件夹)` 可从各段文件重新汇总。ΔI 偏离同条件同编码中位数超过 5×MAD 的点（通常是读坏的参考）不参与计算，但保留在 Deltas 表里。

建议流程：先用默认 5 个编码粗扫 → 对影响最大的 1–2 个参数用 `grid` 细扫 → 选出的条件用 `mixed.py` 跑完整随机 16 编码确认。

### 单个编码的波形与时间定义

`0101` 为4个固定长度时间格，按字符串从左到右执行。1输出 `write_v`，0在整个时间格保持0 V，绝不会省略0格。每格总长度为 `rise_s + dwell_s + fall_s`，其中 `dwell_s` 只表示平台时长；前三个格间使用 `toff_s`；第4格下降沿结束到第1次读取上升沿开始使用独立的 `read_delay_s`。

每个1格：0 → write_v → write_v → 0；上升 `rise_s`、下降 `fall_s`，平台为 `dwell_s`，**不包含上升沿和下降沿**。默认平台100 µs、边沿各100 ns，因此每格总长100.2 µs；0格也保留相同总时长。预处理写脉冲采用相同定义。

**一个"1"由多个脉冲组成（`pulse_count`、`pulse_gap_s`）**：上升沿 → 平台 → 下降沿 → `pulse_gap_s` 的0 V等待，构成一个单元；每一位完整重复 `pulse_count` 次，最后一个单元的等待也执行。"0"用完全相同的单元和次数、只是电压为0，所以每格总长都是 `pulse_count × (rise_s + dwell_s + fall_s + pulse_gap_s)`，不同编码的各位起始时刻一致。`toff_s` 只出现在相邻两位之间，`read_delay_s` 从第4位结束（含其最后的 `pulse_gap_s`）算起。`write_measure_type` 对每个单元都生效：type 1 时每一位返回 `pulse_count` 个点。默认 `pulse_count=1`、`pulse_gap_s=0`，即每位一个脉冲。前 `pulse_count−1` 个单元用硬件循环执行，最后一个单元和后面的间隔放在同一个序列里，所以存储段数基本不随 `pulse_count` 增长；但single模式下执行列表条目会变多（16个编码×3轮、`pulse_count>1` 时约960条）。手册未写列表长度上限，single 下大计划请先在实机确认，或使用 separate。脉冲历史实验（实验二/三）仍用 `prep_pulses`/`new_pulses` 控制脉冲数，不接受 `pulse_count>1`。

随后输出 `read_count` 个读脉冲，平台为 `read_dwell_s`，独立边沿为 `read_rise_s`、`read_fall_s`，总宽为三者之和。`read_gap_s` 是前一个读脉冲结束到下一个开始的间隔；起点间距为 `read_rise_s + read_dwell_s + read_fall_s + read_gap_s`。rest只位于完整trial之间，不在每个读之间插入：single为读完后的硬件0 V段，separate为下载保存后的PC等待。

读取电压和次数以各入口当前配置为准；默认平台100 µs、独立边沿各100 ns。每个脉冲取读取平台20%–80%窗口内的电流：`read_window_start_fraction=0.2`、`read_window_stop_fraction=0.8`。100 µs平台对应平台开始后的20–80 µs；若上升沿为100 ns，相对整个读脉冲开始则为20.1–80.1 µs。改为200 µs平台后窗口自动变为平台内40–160 µs。下发Segment Arb时转换成平台段内的秒数，后处理时间戳再加上读取上升沿偏移。修改写入边沿不会再改变读取边沿。第1个读值用于编码响应；全部读值用于弛豫。弛豫图时间来自实际采样时间戳减去第4格结束时间，不把软件等待算作脉冲内时序。

### 四种间隔各管哪里

- `pulse_gap_s`：一个"1"（或"0"）内部，每个单元下降沿之后的0 V等待；`pulse_count=1` 时一般为0。
- `toff_s`：相邻写脉冲/编码格之间的0 V间隔。
- `read_delay_s`：最后一个写脉冲/编码格结束到首次读开始的0 V等待。mixed改变TOFF_VALUES_S只改变编码格间隔，不改变读前等待。
- `read_gap_s`：相邻两个读脉冲之间的0 V间隔。
- `rest_s`：single中是最后一个读脉冲之后的硬件0 V等待（最后一个trial也保留）；separate中不生成rest sequence，下载保存并关输出后由PC等待，再开始下一次，最后一次不等待。

实验二、三同样在params中设置read_delay_s；A配方正wait_s仍直接指定完整的写后读前等待，纯读取参考立即开始读。

新计划与统计记录read_delay_s，避免把不同读前延迟的数据混为同一条件。旧编码数据缺少此字段时，离线分析按每行原toff恢复读前等待；旧实验二/三继续使用原计划记录的读前等待。现有数据不改写。

KXCI要求每个sequence至少3个segment（-958）。公共编码构建器会把独立的未测量0 V等待重新等时分成至少3段，总时间、10ns网格和每段20ns–1s限制保持不变，包括预处理恢复和实验二/三独立等待。独立等待不足60ns时无法独立构成3段，构建时报出该限制；拼在已有编码/读脉冲sequence中的20ns间隔或rest不受此限制。separate每次执行完整的“编码/写入 → 读前等待 → 全部读取”，不会按内部sequence拆成多次EXECUTE；rest在此次执行后的PC端计时。settings记录rest_timing，旧数据没有该字段时，离线重分析仍按旧的硬件rest时序重建。

single的rest直接追加在最后一个读脉冲的sequence末尾，不再另建rest sequence。前read_count-1个读使用“read + read_gap”循环，最后一个读使用“read + rest”且只执行一次，因此rest不会随每个读脉冲重复。2s rest仍按KXCI单段最大1s拆成两段，但与最后一个read的三段放在同一sequence内。separate仍不在波形里生成rest，由PC在两次执行之间等待。

### 单次执行的容量

每通道最多存储2048个segment、512个sequence；KXCI序列loop范围1–1e12。存储段数按已定义序列求和，相同序列反复调用和硬件loop复用存储；执行列表长度不等于不同sequence的数量。KXCI手册7-56/7-57未列出执行列表总条目数的独立上限，不能把512误当作列表长度，LIST:ADD也不扩展硬件存储容量。

每通道的返回数据缓存上限65536点是另一项约束。spot每次读取返回一个点，所以未采集写入时整次计划点数约为trial数×read_count（参考trial也计算）；write_measure_type=1时还需计入每个写入平台的1个点。waveform由测量时长和最短窗口共同约束，仪器自动调整采样率也不能保证任意长计划可行。

预览及实测连接前打印每通道、每次EXECUTE的最大存储段数、序列定义数、执行列表条目数和返回点数（waveform不虚构固定点数）。single超限会直接报错，需自行减少计划或选separate；separate也必须确保每个编码及其全部读取单次能放下。时序要求不允许软件间隔时，应缩短single计划，不能用自动拆分冒充连续执行。

硬件存储依据：[Tektronix 4200A-SCS技术资料，Segment ARB与定时](https://www.tek.com.cn/datasheet/4200a-scs-parameter-analyzer)。KXCI命令/缓存依据见仓库参数速查和本地手册7-7、7-24、7-48、7-56/7-57。

### 采集方式独立于执行方式

```python
params['capture'] = 'spot'      # MEAS:TYPE=1，每个读窗口独立返回一个平均值。
# params['capture'] = 'waveform' # MEAS:TYPE=2，采集读脉冲及读间隔的完整V/I/t；写入段由write_measure_type控制。
```

三个入口默认spot，适合整组检查和大量读取。spot不会跨多次读合并平均（没有使用type3/4）。waveform则在后处理时对同样的20%–80%读取平台窗口取平均；2秒末尾零电压段不采集。完整波形开销较大，通常用于短计划或separate模式。默认 `sample_rate=None`，不发送 `SAMPLE:RATE`，由仪器在INIT默认值基础上自动调整；填写数值则发送请求值，但仪器仍可能调整。waveform点数执行前不填固定估算值，后处理以实际时间戳和返回点数为准。参数完整列在各入口的 `params` 中；单次调用的覆盖项优先。

原始电流保留仪器符号，两个通道各自绘图；接地通道电流通常与驱动通道相反。状态码原样保存，`near_range` 只是接近量程的提示，不等同于完整硬件状态解码。默认1 mA固定档需要根据器件选择；它是测量量程，不是限流。此入口使用PMU1两通道及10 V源档/RPM，端点限制在±10 V；不自动切换40 V。

`params['read_measure_type']` 控制读取采集（0 不采集但仍输出读脉冲、1 窗口均值、2 完整波形），写入采集由
`params['write_measure_type']` 控制（0 不采集、1 平台均值、2 含边沿的波形）。
函数调用也可用 `params_override={'read_measure_type': 2}` 单次覆盖。
waveform 的完整数据保存在 Raw；读取电流和 ΔI 仍从设置的读取平台窗口提取。
读取模式 0 不生成 Reads / ΔI 结果或读取图；若开启写入采集，写入原始数据仍保存。
两种波形采集共享每通道 65536 点预算，100 ns 的已采集边沿会约束最低采样率。
超限时可减少单次试验数量或显式选 `EXECUTION='separate'`，后者将休息改为 PC 等待，
不再保持整组试验的硬件连续时序。代码不会自动拆分或改变脉冲参数。

#### 写入段采集（独立于read）

五个入口的params提供 `write_measure_type`，默认0：0不采集写入段；1只在每个写入平台段使用type 1，保存整个平台的spot mean（四位编码返回4个写入点）；2在写入上升沿、平台、下降沿使用type 2，保存完整脉冲波形。编码的0位也按同样时长采集0 V响应；脉冲之间的toff、读前等待及rest不在这个开关的采集范围内。实验二/三使用同一设置控制各写入脉冲串。显式预处理仍不采集。

`capture`继续控制后续read：例如 `write_measure_type=1, capture='spot'` 保存4个写入平台均值及各read均值；`write_measure_type=2, capture='spot'` 保存写入波形及各read均值。原始点均保存在同一次execute的CSV中，保留双通道V/I/t/status与Trial编号；Excel的Reads及统计仍只取后续read窗口。写入采集配置记录在settings和Excel参数表。KXCI手册7-44说明每个segment可使用不同测量类型。

### 数据保存

各入口默认 `raw_storage='excel', save_plots=True`：直接在 `SAVE_DIR` 保存，每次运行一个工作簿。示例：

`run_r001.xlsx`

文件名统一使用 `run_r001.xlsx`、`run_r002.xlsx`，编号自动递增防覆盖。
实验名称和详细参数保存在 Parameters；扫描顺序、编码和重复次数保存在 Plan。
Raw（超过 Excel 行限制时拆为 Raw_2 等工作表）保存所有 EXECUTE 的原始数据，
通过 execute 列区分；其余工作表保存参数、计划、提取结果、执行日志和状态。
原始数据在提取之前、下一次 INIT 之前原子写盘；中断后保留最后成功的工作簿。
Excel 模式会在每次检查点重写累计数据，长时间 waveform 测量可改用 CSV 兼容模式。
工作簿被其他程序（杀毒、索引、Excel）占用时，保存会重试约 15 s；仍被占用时测量继续，数据留在内存里，下一次保存整份重写；最后一次保存仍失败时另存为 `run_rNNN_saved_<时间>.xlsx`。其他磁盘错误会立即停止，不再开始下一次 EXECUTE。

测量完成后默认自动保存图片，与工作簿同层且共享 `run_rNNN` 文件名前缀。
有配对 reference 时，另存 `run_rNNN_deltaI_CH1.png`：
横轴为正式测量 trial 编号，纵轴为该次首次读取电流减去配对 reference 首次读取电流（µA）。
没有 reference 的记录不画 ΔI，不用相邻正式测量代替参考。
如只需 Excel，可显式调用 `run_test(..., save_plots=False)`。
`analyze(r"完整工作簿路径.xlsx")` 重建分析，返回同层的 `..._analysis.xlsx` 路径，
同时生成带 analysis 前缀的图片，不覆盖原始工作簿。
`raw_storage='csv'` 使用下文的 CSV 兼容模式，CSV 数据目录同样可传给 `analyze`。
预处理同样保存为同层的 `run_rNNN.xlsx`，与测量共用编号；详细设置保存在 Preparation。预览仍不保存数据、不连接仪器。

#### 图和统计表

- `response_CH*.png`：首读电流随trial，以及各编码均值±样本标准差。`read_count>1` 时右图按读序号分别平均（read 1、2、3… 各一组点，横向错开），减参考也是第 n 次读减参考的第 n 次读。
- `read_count>1` 时另存 CorrectedReads（逐次读的参考相减）和 ReadStatistics（每个条件 × 读序号的 n、均值、SD、平均读出时刻）。Corrected、Statistics、BlockStatistics 和 deltaI 图仍只用第1次读。
- 画哪几路电流由各入口文件顶部的 `PLOT_CHANNELS` 决定：`(1,)` 只画 I1（默认）；`(1, 2)` 时 response、relaxation、deltaI、block 均值图都会再出一套 `_CH2` 版本。两路数据无论如何都会保存；这个设置会记进 Parameters，离线重分析时沿用，也可以用 `analyze(path, plot_channels=(1, 2))` 临时指定。
- `relaxation_CH*.png`：编码结束后的时间—电流曲线；相同word及条件的重复试验按read编号求均值，单次读值都在Reads表中。

Block 汇总图对每个 block 的正式测量首次读取电流跨循环求均值：左图 mean(abs(I))，右图 mean(I - 配对 reference)，误差棒为样本标准差。新工作簿的 BlockStatistics 保存数值；无 reference 时不生成虚构 ΔI。

校正值 = 目标编码第1读 − 紧邻前一个参考第1读。没有参考时保存/绘制原始值，校正列留空。统计按word、写电压、格宽、toff分别分组，避免混合条件；标准差用ddof=1，只有一个值时SD为空。原始下载不完整、时间不对齐、读窗口无有效数据会停止，不悄悄生成空白“成功”结果。

#### CSV 兼容模式

以下文件只在 `raw_storage='csv'` 的兼容模式下生成，每次实测一个独立目录：

- `orders.csv`：确切顺序、word、reference/word角色、pair、条件。CSV阅读时必须指定word字符串，防止前导0丢失。
- `settings.json`：完整配置、执行模式、采集模式、仪器量程和元数据。
- `execute_0001.csv` 等：每次EXECUTE的原始双通道V/I/t/status、预期点数、每通道Trial编号。single为整组一份；separate为每trial一份。原始采样不重复写进Excel。
- `summary.xlsx`：Parameters、Plan、Trials、Reads、Corrected、Statistics、Execution、State。每次EXECUTE后更新；只有raw成功落盘才能开始下一次。

CSV 目录的离线重处理：`systematic.analyze("运行输出目录")`（另两个入口也提供同名函数），或在库可导入的环境运行 `python -m keithley4200.pmu.volatile_results "运行输出目录"`。输出到该目录的 `analysis`，不覆盖原始数据；只处理连续已保存的执行前缀，并标记是否完整。

CSV输出采用欧洲格式：分号分列、小数逗号、UTF-8 BOM编码，便于区域设置使用分号分隔的Excel直接打开。orders.csv与execute_*.csv一致；数值保留17位有效数字。离线analyze自动识别新格式和旧逗号分列/小数点格式。已有文件不自动改写。

### 可重复调用

仓库根目录中使用（与现有实验相同，需要可导入 `src/keithley4200`）：

```python
from measurements.pmu.volatile_memristor import systematic, mixed, relaxation

# 一份计划中：0101重复10次，然后1001重复10次；整组固定间隔。
systematic.run_test([('0101', 10), ('1001', 10)], execution='single', preview_only=True)

# 相同计划切换到分次完整波形。
systematic.run_test([('0101', 10), ('1001', 10)],
                    execution='separate', params_override={'read_measure_type': 2},
                    preview_only=True)

# 可复用的单编码调用；两次函数调用是两次独立运行，之间不保证精确间隔。
systematic.run_code('0101', repeats=10, execution='single',
                    params_override={'capture': 'spot'}, preview_only=True)
systematic.run_code('1001', repeats=10, execution='single',
                    params_override={'capture': 'spot'}, preview_only=True)

# 混合顺序由列表明确指定；随机打乱是可选的。
mixed.run_test(['0101', '1001', '0001'], rounds=10,
               toffs=[1e-6], shuffle=False, preview_only=True)

# 只写一次，之后每隔1 ms（结束到开始）读一次。
relaxation.run_test('0101', params_override={'read_count': 1000, 'read_gap_s': 1e-3},
                    preview_only=True)
```

上述示例全部是预览，实测时显式改成 `preview_only=False`，并确认 `inst`、`channels`、`current_ranges`、`save_dir`。可直接运行各入口脚本，在顶部修改参数。弛豫的读取脉冲可能扰动器件，因此这里测量的是反复读取条件下的弛豫；可通过降低 `read_v` 或改变 `read_gap_s` 比较。

### 实验一完整流程（960 trial）

实验一流程文档中 A/B/C/D 是同一实验的不同步骤，这里拆成可单独调用的入口。文档引用的 `exp1_orders.csv` 不在仓库中，后29轮的原始随机顺序无法恢复；第一轮16个编码保留文档顺序，后续轮次可用固定种子重新生成：

```python
from keithley4200.pmu.volatile_protocol import FIRST_ROUND
mixed.run_test(list(FIRST_ROUND), rounds=30, toffs=[1e-6, 10e-6, 100e-6],
               reference=True, shuffle=True, seed=20261104,
               execution='single', params_override={'capture': 'spot',
               'read_window_start_fraction': 0.6, 'read_window_stop_fraction': 0.9}, preview_only=True)
```

以上示例保留PDF编码顺序，并使用当前平台时长约定：60%–90%读取平台。若严格复现原文100 µs总宽、相对脉冲起点60–90 µs窗口，应设置 `read_dwell_s = 100e-6 - read_rise_s - read_fall_s`，起止比例分别为 `(60e-6 - read_rise_s) / read_dwell_s` 和 `(90e-6 - read_rise_s) / read_dwell_s`；公共库默认窗口为平台20%–80%。每轮32 trial，30轮共960 trial；三种toff各10轮。种子只决定各轮的编码测试顺序，**不改变0101内部的位序**。设 `shuffle=False` 则每轮沿用提供的顺序。只有实测才保存完整 `orders.csv`，预览不写文件；实测执行的是已经编译好的计划，不在测量中临时随机。也可读取已保存计划（`volatile_results.read_saved_csv(path, dtype={'word': str})`（从keithley4200.pmu导入volatile_results，自动识别新旧格式）），传给 `keithley4200.pmu.volatile.run_plan` 原样重放；word必须保持四位字符串。

按PDF做预处理时，先在外部控温系统达到373 K，再显式调用任一入口的 `run_preparation(preview_only=False)`，如 `systematic.run_preparation(preview_only=False)`；配置在该文件的 `PREPARATION`。它先软件等待20 min，再用一次EXECUTE输出200个7 V、平台100 µs的写脉冲（间隔1 µs），随后硬件输出600 s的0 V恢复。其他入口不会自动重复这些准备步骤，也不控制温控仪或声称测得373 K。预处理与主测试之间另有人工/软件耗时。

### 实验二、三：独立脉冲历史入口

- `history_overwrite.py`：实验二，P个旧脉冲 → 等W → n个新脉冲 → 连读。顶部修改PREP_COUNTS、WAIT_VALUES_S、NEW_COUNTS或直接写CONDITIONS。ESSENTIAL_ONLY=True选P=0/20、W=1ms、n=0/10四个关键条件。
- `matched_current_decay.py`：实验三，F快写、S慢写、A写后等待，再连续读取。顶部RECIPES独立设置脉冲数、串内toff、写后等待。可以先rounds=2，手动调整脉冲数使首读电流接近，再正式重复；程序不自动校准或重放写入。

两者默认PREVIEW_ONLY=True、EXECUTION='single'、ENABLE_REFERENCE=False、100个spot读取，7V写/2V读、平台100us、边沿各100ns、读取间隔1us、末尾rest=2s。默认读取窗口为平台60%–90%，相对脉冲起点60.1–90.1us；保留项目的平台时长约定，可自行改为20%–80%。这两个入口的参数独立于 systematic/mixed/relaxation。

实验二的W严格位于旧脉冲串结束与新脉冲串开始之间：P=0时仍等待W，n=0时等待W后直接进入读取延迟。params['read_delay_s']默认1us，位于新脉冲串（或W）结束与首读之间。实验三F/S使用params['read_delay_s']；A的正wait_s替代这个延迟，默认最后写脉冲结束后恰好等100ms再读。写读过程内部的等待编入硬件波形；separate只在完整trial之间分次执行，trial间rest由PC计时。参考开启时参考trial也占一次separate执行。

`0000`编码和纯读取参考不同：0000保留四个0V编码格及间隔；这里的参考从第一读直接开始，不插入四个空格，也不是器件复位。ENABLE_REFERENCE=False保存原始值，校正值为空；True在每条测量前加入同样读数的纯读取参考，按read编号逐点相减，不把一个首读值从整条曲线里扣除。参考的作用是背景比较，不能替代复位。

默认ORDER_CSV=None，按顶部条件/配方顺序重复ROUNDS，不随机。将ORDER_CSV设置为Design中的exp2_orders.csv或exp3_orders.csv即可使用已有顺序。CSV控制每行写电压、写平台、串内toff、写入脉冲数、等待及n_reads；读取电压、边沿、取值窗口、读取间隔及rest仍来自params。ENABLE_REFERENCE控制是否保留成对参考；ROUNDS选择前若干轮，实验二ESSENTIAL_ONLY可筛选关键条件及其参考。原始文件不改，选定顺序记录在运行目录的orders.csv与Plan表中，source_trial保留源文件的轮内编号。

```python
from measurements.pmu.volatile_memristor import history_overwrite, matched_current_decay

history_overwrite.run_test([(20, 1e-3, 10), (0, 1e-3, 10)], rounds=2,
                           reference=False, preview_only=True)
matched_current_decay.run_test(rounds=2, reference=True, preview_only=True)

# 使用原始随机顺序表，开启参考；实测时再显式设置preview_only=False。
history_overwrite.run_test(order_csv="data/volatile_memristor/exp2_orders.csv",
                           reference=True, rounds=10, preview_only=True)
```

复用已有raw CSV先落盘、Excel检查点、双通道读取、整次/分次执行及弹窗预览。波形生成和历史数据处理在src/keithley4200/pmu/volatile_history.py，批次合并继续复用volatile_protocol，执行继续复用volatile.run_plan。

新增Excel表：CorrectedReads为逐读参考相减；CurveStatistics为每个条件/读序号的平均和样本SD；Comparison记录实验二每轮的(P20,n10)-(P20,n0)、(P0,n10)-(P0,n0)及两者之差，ComparisonStatistics跨轮汇总；DecayMetrics记录实验三首读电流、read50/read1和首次达到首读一半的read序号，DecayStatistics按配方和参数汇总。缺少关键条件时不计算四条件对比；读数不足50或首读为0时比值留空，未降到一半时也留空。

结果图为各条件首读响应和连续读取曲线（平均±SD）；有参考用净值，没有参考用原始值。读脉冲本身可能影响响应，因此曲线表示连续读取条件下的变化。每个入口都可调用analyze(运行目录)，从原始CSV重建同样的分析表和图。

### 复用与验证范围

使用现有PMUSession、execute_segARB_test、双通道缓冲读取、关输出、波形预览、原子保存和文件名预留。设置错误在 EXECUTE 前用 `:ERROR:LAST:GET` 检查；不自动改变电流档或重放波形。长 `SEQ:LIST` 分段发送，其余实验的短列表指令不变；离线DryRun同步支持LIST:ADD。

手册依据见 [参数速查](../../../reference/manuals/PARAMETER_LIMITS.md)：MEAS:TYPE在7-44，TIME在7-52，LIST及LIST:ADD在7-56/7-57。新增测试使用模拟器验证时序、执行次数、提取、保存顺序及失败路径；真实器件响应和仪器实际时序需上机核对。

公共库分工：

- `volatile_protocol.py`：三个实验复用的编码器、参数校验、计划生成及整组/分次编译。
- `volatile.py`：执行、下载、逐次落盘、预览及可选预处理。
- `volatile_results.py`：读窗口提取、参考相减、统计、绘图及离线重分析。

库模块不依赖或反向导入 `measurements`。实验入口的 `build_waveform()` 使用本文件参数调用公共编码器；`run_test()` 负责选择本实验的编码及循环方式。

旧数据兼容：离线分析仍可读取使用 `slot_s`（编码格总宽）保存的旧文件，自动减去原上升/下降时间转换为平台 `dwell_s`，不改变原始时间轴。新配置、顺序表及统计字段统一使用 `dwell_s`；新读取配置改用平台 `read_dwell_s` 和独立的 `read_rise_s` / `read_fall_s`。

逐编码测试为每个block分别准备预览窗口，再一起显示；例如 `1111 ×10`、`1001 ×10` 会显示两个窗口。每个窗口显示一次trial示例，标题注明重复次数，最多展示前10次读取，末尾0 V等待省略并在标题注明。混合/弛豫测试按编码、角色及波形参数合并相同示例，不为每次重复都开窗；参考0000单独标明。上方蓝线为第一个通道的设定写读电压，下方红线为第二个通道的0 V设定电压，标题标明实际通道号；这两条都不是测量电流。实际执行保留全部重复、读取和等待。`run_preparation(preview_only=True)` 同样只弹窗显示单个预处理脉冲，不保存文件、不等待。实测不自动生成预览图，原始采集和结果图按原有流程保存。

旧数据中的 `read_width_s` 总宽会减去原共享上升/下降沿，得到读取平台；旧绝对时间窗口和旧总宽比例窗口都先恢复绝对偏移，再转换为读取平台比例，保持原波形和取值时间不变。新配置与settings保存平台时长、独立读取边沿和平台比例，Reads表继续记录换算后的秒数。

三个入口顶部均提供 `SEGARB_OPTIONS`：默认 `ENABLE_CONNECTION_COMP=False`、`ENABLE_LOAD_CONFIG=False`、`LOAD_RESISTANCE=1e6`、`ENABLE_LLEC=False`。该配置同时用于本入口的 `run_test()` / `run_code()` 和显式调用的 `run_preparation()`；也可用 `segarb_options={...}` 单次覆盖部分选项，不修改文件默认值。有效配置记录在参数表中。

`ENABLE_LOAD_CONFIG=False` 时不发送LOAD命令，`LOAD_RESISTANCE` 仅作为备用数值；开启后才下发。connection compensation和LLEC沿用现有库实现。默认不设置采样率；若在segarb_options中显式提供SAMPLE_RATE，也会作为手动请求；params中的非None sample_rate优先。
