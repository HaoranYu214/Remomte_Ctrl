"""Record every history-sensitive waveform execution before any range retry.

Range assessments are heuristics, not current compliance. Fixed mode never
replays a waveform. Auto mode uses the existing range policy, but keeps every
attempt (including clipped data) and its exact settings on disk.
"""

from pathlib import Path
import pandas as pd

from keithley4200.output import saved_at, set_workbook_author
from .current_range import acquire_with_auto_current_range, assess_current_range, DEFAULT_CURRENT_RANGES
from .data_processing import read_both_channels
from .pmu_tests import execute_segARB_test, power_off_outputs


def acquire_recorded_waveform(query, configs, parameters, channels, options,
                              stem, *, auto_range=False, pulses_per_execution=1):
    records = []
    channels = tuple(channels)
    keys = ("Irange1", "Irange2")
    if any(parameters[key] not in DEFAULT_CURRENT_RANGES for key in keys):
        raise ValueError("Select an explicit supported current range before acquisition.")

    def once(ranges):
        attempt = len(records) + 1
        record = dict(attempt=attempt, started_at=saved_at(), status="started",
                      pulses_per_execution=pulses_per_execution,
                      cumulative_pulses=attempt * pulses_per_execution, **ranges)
        records.append(record)
        path = Path(f"{stem}_attempt{attempt:03d}.xlsx")
        frames = None
        try:
            execute_segARB_test(query, list(channels), configs,
                                current_ranges={ch: ranges[key] for ch, key in zip(channels, keys)}, options=options)
            frames = read_both_channels(query, *channels)
            if any(frame is None or frame.empty for frame in frames):
                raise ValueError("Empty channel data; no automatic replay is safe.")
            record["status"] = "acquired"
        except Exception as exc:
            record.update(status="failed", error=str(exc))
            raise
        finally:
            try:
                power_off_outputs(query, channels)
            finally:
                record["finished_at"] = saved_at()
                # Raw data survive range non-convergence and later analysis errors.
                with pd.ExcelWriter(path, engine="openpyxl") as writer:
                    set_workbook_author(writer.book)
                    if frames is not None:
                        for index, frame in enumerate(frames, 1):
                            if frame is not None:
                                frame.to_excel(writer, sheet_name=f"Channel_{index}", index=False)
                    metadata = {**parameters, **ranges, **record, "auto_range": auto_range,
                                "channels": channels, "options": options, "sequence": configs}
                    pd.DataFrame([{"name": k, "value": repr(v)} for k, v in metadata.items()]).to_excel(
                        writer, sheet_name="Parameters", index=False)
                pd.DataFrame(records).to_csv(f"{stem}_attempts.csv", index=False)
        for key, ch, frame in zip(keys, channels, frames):
            assessment = assess_current_range(frame[f"Current {ch}"], ranges[key])
            record[key + "_action"] = assessment["action"]
        pd.DataFrame(records).to_csv(f"{stem}_attempts.csv", index=False)
        return frames

    initial = {key: parameters[key] for key in keys}
    if auto_range:
        frames, ranges, assessments = acquire_with_auto_current_range(
            once, initial, {key: (lambda frames, i=i, ch=ch: frames[i][f"Current {ch}"])
                            for i, (key, ch) in enumerate(zip(keys, channels))},
            test_name="Recorded acquisition")
    else:
        frames, ranges = once(initial), initial
        assessments = {key: assess_current_range(frames[i][f"Current {ch}"], ranges[key])
                       for i, (key, ch) in enumerate(zip(keys, channels))}
    return frames, ranges, records, assessments


def consolidate_attempts(path, stem, records):
    """Publish one workbook before removing this run's raw checkpoints.

    Accepted raw channels already live in the main workbook. Earlier attempts
    keep their own sheets; every attempt retains its full parameter snapshot.
    On merge/validation failure all source checkpoints remain available.
    """
    path, stem = Path(path), Path(stem)
    sheets = pd.read_excel(path, sheet_name=None, dtype=object)
    checkpoints = []
    for index, record in enumerate(records):
        attempt = int(record["attempt"])
        checkpoint = Path(f"{stem}_attempt{attempt:03d}.xlsx")
        raw = pd.read_excel(checkpoint, sheet_name=None, dtype=object)
        for name, frame in raw.items():
            if index == len(records) - 1 and name.startswith("Channel_"):
                # Verify duplication before omitting the accepted checkpoint.
                pd.testing.assert_frame_equal(sheets[name], frame)
                continue
            sheets[f"A{attempt:03d}_{name}"] = frame
        checkpoints.append(checkpoint)
    history = pd.DataFrame(records)
    history["accepted"] = [i == len(records) - 1 for i in range(len(records))]
    sheets["ExecutionHistory"] = history
    temporary = path.with_name(path.stem + "_merging.xlsx")
    try:
        with temporary.open("wb") as handle:
            with pd.ExcelWriter(handle, engine="openpyxl") as writer:
                for name, frame in sheets.items():
                    frame.to_excel(writer, sheet_name=name, index=False)
                set_workbook_author(writer.book)
        verified = pd.read_excel(temporary, sheet_name=None, dtype=object)
        if set(verified) != set(sheets):
            raise ValueError("Merged workbook sheet verification failed.")
        for name, frame in sheets.items():
            pd.testing.assert_frame_equal(verified[name], frame, check_dtype=False)
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()
    # Exact, non-recursive paths belonging only to the current reserved run.
    for checkpoint in checkpoints:
        checkpoint.unlink()
    Path(f"{stem}_attempts.csv").unlink(missing_ok=True)
