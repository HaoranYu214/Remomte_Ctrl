"""Eight triangles, analyzed as overlapping PUND / NDPU / PUND windows."""
from pathlib import Path
import sys

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
for root in (REPO_ROOT, REPO_ROOT / "src"):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from measurements.pmu.fe_cap import halfpund
from keithley4200.measurement_parameters import merge_parameters
from keithley4200.analysis.fecap import allocate_segment_slices
from keithley4200.output import measurement_name, reserve_output_stem, time_tag
from keithley4200.parameter_defaults import remember_current_ranges
from keithley4200.pmu.pmu_tests import validate_segment_arb_configs
from keithley4200.pmu.preview import preview_sequence_configs
from keithley4200.pmu.session import PMUSession
from keithley4200.pmu.recorded_acquisition import acquire_recorded_waveform, consolidate_attempts

# Edit these settings for standalone runs; run_test accepts explicit overrides.
INST = "TCPIP0::192.0.2.1::1225::SOCKET"  # Instrument VISA address: public placeholder, set your own before measuring
CH1, CH2 = 1, 2
params = dict(Vp = 6.0, 
              rise_time = 2.5e-4,  # Ramp time from offset to the peak, s
              delay_time = 1e-3,  # Wait at offset between pulses, s
              offset = 0.0,  # DC offset added to the whole waveform, V
              offset_ramp_time = 100e-6,  # Ramp time from 0 V to offset, s
              enable_prepost = False,  # False: preconditioning/preset pulses get zero amplitude, timing is kept
              area_cm2 = 3.1416*(20e-4)**2,  # Electrode area, cm², for current/polarization density
              Irange1 = 1e-05, Irange2 = 1e-05)
SEGARB_OPTIONS = dict(ENABLE_CONNECTION_COMP = False, 
                      ENABLE_LOAD_CONFIG = True,
                      LOAD_RESISTANCE = 1e6, 
                      ENABLE_LLEC = False)
SAVE_DIR = Path("data/fe_cap/PUNDPUND")
PREVIEW_ONLY = False
AUTO_RANGE = True  # True repeats all 8 (+ optional 2) pulses, saving EVERY attempt.
PERSIST_RANGES = True  # Accepted auto ranges belong to this file, not PUND_tri.


def make_sequence_configs(*, parameters=None, channels=None):
    p = params if parameters is None else parameters
    channels = (CH1, CH2) if channels is None else tuple(channels)
    # Reuse scalar and channel validation from the existing same-side reader.
    halfpund.make_sequence_configs(parameters=p, channels=channels)
    if not isinstance(p["enable_prepost"], bool) or p["Vp"] == 0:
        raise ValueError("enable_prepost must be bool and Vp must be nonzero.")
    base, vp = p["offset"], p["Vp"]
    start, stop, times, modes = [0.0], [base], [p["offset_ramp_time"]], [0]

    def wait():
        if p["delay_time"] > 0:
            start.append(base); stop.append(base)
            times.append(p["delay_time"]); modes.append(0)

    def pulse(amplitude, measured):
        start.extend([base, base + amplitude]); stop.extend([base + amplitude, base])
        times.extend([p["rise_time"]]*2); modes.extend([2 if measured else 0]*2)
        wait()

    wait()
    # Optional outer preparation/restoration only; no pulses between windows.
    if p["enable_prepost"]:
        pulse(-vp, False)
    for sign in (1, 1, -1, -1, 1, 1, -1, -1):
        pulse(sign*vp, True)
    if p["enable_prepost"]:
        pulse(vp, False)
    configs = {channels[0]: [(1, start, stop, times, modes)],
               channels[1]: [(1, [0.0]*len(times), [0.0]*len(times), times.copy(), modes.copy())]}
    validate_segment_arb_configs(configs)
    return configs


def analyze_pundpund(df_ch1, df_ch2, *, parameters=None, channels=None):
    p = params if parameters is None else parameters
    channels = (CH1, CH2) if channels is None else tuple(channels)
    config = make_sequence_configs(parameters=p, channels=channels)[channels[0]][0]
    if len(df_ch1) != len(df_ch2) or df_ch1.empty:
        raise ValueError("Empty or unequal channel sample counts.")
    measured = [i for i, mode in enumerate(config[4]) if mode]
    slices, counts = allocate_segment_slices(
        len(df_ch1), measured, [config[3][i] for i in measured])
    if min(counts) < 2:
        raise ValueError("Fewer than two samples per edge; raw data remain saved.")
    pairs = []
    for pair in range(4):
        edges = measured[pair*4:pair*4+4]
        a, b = slices[edges[0]].start, slices[edges[-1]].stop
        pair_params = {**p, "Vp": p["Vp"] * (1 if pair % 2 == 0 else -1)}
        # Same branch matching and timestamp integration as standalone HalfPUND.
        result = halfpund.analyze_triangle(df_ch1.iloc[a:b].reset_index(drop=True),
            df_ch2.iloc[a:b].reset_index(drop=True), parameters=pair_params, channels=channels,
            edge_slices=[slice(slices[e].start-a, slices[e].stop-a) for e in edges])
        frame = result["analysis"].copy()
        frame["Pair"] = f"{pair*2+1}-{pair*2+2}"
        frame["Segment"] = "P-U" if pair % 2 == 0 else "N-D"
        pairs.append(frame)
    windows = []
    for index, name in enumerate(("PUND_1", "NDPU_2", "PUND_3")):
        first, second = pairs[index].copy(), pairs[index+1].copy()
        for col in ("Charge", "ChargeI1", "Time"):
            second[col] += first[col].iloc[-1]
        joined = pd.concat([first, second], ignore_index=True)
        # Center at the midpoint of the FIRST pair's charge, regardless of polarity.
        for charge, polar in (("Charge", "Polarization"), ("ChargeI1", "PolarizationI1")):
            center = (first[charge].iloc[0] + first[charge].iloc[-1])/2
            joined[polar] = (joined[charge]-center)/p["area_cm2"]*1e6
        joined["Window"] = name
        windows.append(joined)
    total = pd.DataFrame({"Time": df_ch1[f"Timestamp {channels[0]}"],
        "Voltage": df_ch1[f"Voltage {channels[0]}"]-df_ch2[f"Voltage {channels[1]}"],
        "CurrentI1": df_ch1[f"Current {channels[0]}"], "CurrentI2": -df_ch2[f"Current {channels[1]}"]})
    return dict(df_total=total, analysis=pd.concat(windows, ignore_index=True),
                pairs=pd.concat(pairs, ignore_index=True))


def run_test(params_override=None, *, channels=None, inst=None, preview_only=None,
             save_dir=None, segarb_options=None, auto_range=None, persist_ranges=None):
    p = merge_parameters(params, params_override)
    channels = (CH1, CH2) if channels is None else tuple(channels)
    options = {**SEGARB_OPTIONS, **(segarb_options or {})}
    configs = make_sequence_configs(parameters=p, channels=channels)
    preview = PREVIEW_ONLY if preview_only is None else preview_only
    if preview:
        return {"preview": preview_sequence_configs(configs[channels[0]], title_prefix="PUNDPUND"),
                "output_path": None, "params": p}
    auto = AUTO_RANGE if auto_range is None else auto_range
    persist = PERSIST_RANGES if persist_ranges is None else persist_ranges
    stem = reserve_output_stem(SAVE_DIR if save_dir is None else save_dir,
        measurement_name("PUNDPUND", p["Vp"], "tr"+time_tag(p["rise_time"]), "td"+time_tag(p["delay_time"])))
    with PMUSession(INST if inst is None else inst, channels=channels) as session:
        frames, ranges, records, assessments = acquire_recorded_waveform(session.query,
            configs, p, channels, options, stem, auto_range=auto,
            pulses_per_execution=8+2*int(p["enable_prepost"]))
    p.update(ranges)
    p.update(execution_count=len(records), auto_range=auto, range_assessments=assessments,
             total_pulses=records[-1]["cumulative_pulses"], window_indices=((1,4),(3,6),(5,8)),
             prepost_definition="optional -Vp preset and +Vp post pulse, outside eight measured pulses")
    if auto and persist:
        remember_current_ranges(params, ranges, __file__)
    data = analyze_pundpund(*frames, parameters=p, channels=channels)
    path = halfpund.save_workbook(f"{stem}.xlsx", *frames, data, parameters=p,
        channels=channels, inst=INST if inst is None else inst, segarb_options=options)
    consolidate_attempts(path, stem, records)
    for column, ylabel, suffix in (("Polarization", "Polarization (uC/cm^2)", "loop_i2diff"),
                                  ("DiffCurrent", "Differential current I2 (A)", "diff_iv")):
        fig, ax = plt.subplots(figsize=(7,5))
        for (name, group), style in zip(data["analysis"].groupby("Window", sort=False), ("-", "--", ":")):
            for part, (_, branch) in enumerate(group.groupby("Pair", sort=False)):
                ax.plot(branch.Voltage, branch[column], linestyle=style,
                        color=f"C{list(data['analysis'].Window.unique()).index(name)}",
                        label=name if part == 0 else "_nolegend_")
        ax.set(xlabel="Voltage (V)", ylabel=ylabel, title="PUNDPUND overlapping windows")
        ax.legend(); ax.grid(alpha=.3); fig.tight_layout()
        fig.savefig(f"{stem}_{suffix}.png", dpi=200); plt.close(fig)
    return dict(output_path=path, params=p, accepted_current_ranges=ranges, assessments=assessments)


if __name__ == "__main__":
    run_test()
