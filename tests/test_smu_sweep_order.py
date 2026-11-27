# Copyright (c) 2026 ssme / Haoran Yu.
"""Verify scan-order annotations against commanded paths and filtered readings."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import matplotlib
matplotlib.use("Agg")
import pandas as pd
from matplotlib.figure import Figure
from keithley4200.smu.plotting import _sweep_segment_ranges, save_current_density_plots


class SweepOrderTests(unittest.TestCase):
    def test_explicit_turns_split_even_without_a_direction_change(self):
        self.assertEqual(
            _sweep_segment_ranges([0, 1, 2, 1, 0, -1, -2, -1, 0],
                                  [0, 2, 0, -2, 0]),
            [(1, 0, 2), (2, 2, 4), (3, 4, 6), (4, 6, 8)],
        )
        self.assertEqual(
            _sweep_segment_ranges([0, 1, 0], [0, 0, 1, 0]),
            [(2, 0, 1), (3, 1, 2)],
        )
        with self.assertRaises(ValueError):
            _sweep_segment_ranges([0, 1, 0], [0, 2, 0])

    def test_filtered_readings_keep_original_segment_numbers_on_both_scales(self):
        data = pd.DataFrame({
            "CommandedVoltage": [0, 1, 2, 1, 0, -1, -2, -1, 0],
            "V": [0, 1.1, 1.9, 0.9, 0, -1.1, -1.9, -0.9, 0],
            "J": [0, float("nan"), 2, 1, 0, -1, -2, float("inf"), 0],
        }, index=range(20, 29))
        figures = []
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(Figure, "savefig", lambda fig, *a, **k: figures.append(fig)):
                save_current_density_plots(data, Path(directory) / "iv.xlsx",
                                           voltage_column="V", current_density_column="J",
                                           turning_points=[0, 2, 0, -2, 0])
        self.assertEqual(len(figures), 2)
        for figure in figures:
            labels = [t for t in figure.axes[0].texts if t.get_text()]
            self.assertEqual([t.get_text() for t in labels], ["1", "2", "3", "4"])
            self.assertTrue(all(t.xy[0] <= 0 for t in labels[2:]))
        self.assertTrue(all(t.xy[1] > 0 for t in figures[1].axes[0].texts if t.get_text()))


    def test_repeated_same_side_branches_have_distinct_nonoverlapping_labels(self):
        import numpy as np
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from keithley4200.smu.points import build_segmented_voltage_path

        turns = [0, 5, 0, -5, 0, 5, 0, -5, 0, 5, 0, -5, 0]
        voltage = np.array(build_segmented_voltage_path(turns, 0.1))
        data = pd.DataFrame({"CommandedVoltage": voltage, "V": voltage,
                             "J": np.exp(abs(voltage)) * 1e-6})
        figures = []
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(Figure, "savefig", lambda fig, *a, **k: figures.append(fig)):
                save_current_density_plots(data, Path(directory) / "iv.xlsx",
                                           voltage_column="V", current_density_column="J",
                                           turning_points=turns)
        for figure in figures:
            # A plain Figure() has no renderer; an Agg canvas is attached to measure text boxes.
            canvas = FigureCanvasAgg(figure)
            canvas.draw()
            renderer = canvas.get_renderer()
            labels = [text for text in figure.axes[0].texts if text.get_text()]
            self.assertEqual([text.get_text() for text in labels],
                             [str(number) for number in range(1, 13)])
            for side in (-1, 1):
                anchors = [text.xy[0] for text in labels if text.xy[0] * side > 0]
                self.assertEqual(len(set(anchors)), 6)
            boxes = [text.get_bbox_patch().get_window_extent(renderer) for text in labels]
            self.assertFalse(any(box.overlaps(other)
                                 for i, box in enumerate(boxes) for other in boxes[i+1:]))
            from matplotlib.colors import to_rgba
            axis = figure.axes[0]
            lines = axis.lines
            arrows = [text for text in axis.texts if not text.get_text()]
            self.assertEqual(len(lines), 12)
            self.assertEqual(len({to_rgba(line.get_color()) for line in lines}), 12)
            ranges = _sweep_segment_ranges(voltage, turns)
            for line, label, arrow, (_, start, end) in zip(lines, labels, arrows, ranges):
                self.assertEqual(list(line.get_xdata()), list(voltage[start:end+1]))
                self.assertLessEqual(line.get_markersize(), 3)
                self.assertEqual(to_rgba(line.get_color()), to_rgba(label.get_color()))
                self.assertEqual(to_rgba(line.get_color()), to_rgba(arrow.arrowprops["color"]))
                tip = axis.transData.transform(arrow.xy)
                tail = axis.transData.transform(arrow.xyann)
                center = axis.transData.transform(label.xy)
                np.testing.assert_allclose((tip + tail) / 2, center, atol=1e-8)
                self.assertAlmostEqual(np.linalg.norm(tip - tail) * 72 / figure.dpi, 26)
                self.assertEqual(np.sign(tip[0] - tail[0]),
                                 np.sign(voltage[end] - voltage[start]))
        self.assertEqual([to_rgba(line.get_color()) for line in figures[0].axes[0].lines],
                         [to_rgba(line.get_color()) for line in figures[1].axes[0].lines])


if __name__ == "__main__":
    unittest.main()
