"""Analytic FORC density and offline export tests."""
from pathlib import Path
import sys
import tempfile
import unittest
import matplotlib
matplotlib.use("Agg")
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from keithley4200.pmu.forc_distribution import calculate_forc_density, save_forc_density, validate_density_parameters


PARAMS = dict(Vbase=5., offset=.2, full_sweep_time=.01, area_cm2=1e-4,
              film_thickness_nm=20., density_grid_points=101, density_smoothing_radius=2)


def analytic_data():
    frames = []
    # j/(dV/dt) in uC/cm2/V = 8*V - 6*Vr, so rho = +3 everywhere.
    for i, reversal in enumerate((-4., -2.5, -1., 0., 1.5, 3.)):
        v = np.linspace(reversal + PARAMS["offset"], 5.2, 151)
        current = (8*v-6*(reversal+PARAMS["offset"])) * 1e-6 * PARAMS["area_cm2"] * 1000
        frames.append(pd.DataFrame(dict(Branch="Return", CurveIndex=i,
                         ReversalVoltage=reversal, Voltage=v, CurrentI2=current)))
    return pd.concat(frames, ignore_index=True)


class DensityTests(unittest.TestCase):
    def test_analytic_sign_scale_nonuniform_reversals_and_mask(self):
        result = calculate_forc_density(analytic_data(), PARAMS)
        valid = result[result.Valid]
        self.assertGreater(len(valid), 100)
        np.testing.assert_allclose(valid.Rho_uC_cm2_V2, 3, atol=1e-12)
        np.testing.assert_allclose(valid.Rho_uC_cm2_per_MVcm2, 12, atol=1e-11)
        np.testing.assert_allclose(result.E_MV_cm, result.Voltage_V*.5)
        np.testing.assert_allclose(result.Er_MV_cm, result.ReversalVoltage_V*.5)
        self.assertTrue((valid.Voltage_V >= valid.ReversalVoltage_V).all())
        for edge in (result.ReversalVoltage_V.min(), result.ReversalVoltage_V.max()):
            self.assertFalse(result.loc[result.ReversalVoltage_V == edge, "Valid"].any())

    def test_negative_return_uses_opposite_triangle_and_signed_sweep_rate(self):
        data = analytic_data()
        data["Voltage"] *= -1
        data["ReversalVoltage"] *= -1
        # Analytic dP/dV = 8V - 6Vr, with dV/dt = -1000 V/s.
        params = dict(PARAMS, Vbase=-5., offset=-PARAMS["offset"])
        data["CurrentI2"] = (8*data.Voltage - 6*(data.ReversalVoltage + params["offset"])) * 1e-6 * params["area_cm2"] * -1000
        result = calculate_forc_density(data, params)
        valid = result[result.Valid]
        self.assertGreater(len(valid), 100)
        self.assertTrue((valid.Voltage_V <= valid.ReversalVoltage_V).all())
        np.testing.assert_allclose(valid.Rho_uC_cm2_V2, 3, atol=1e-12)

    def test_legacy_vmax_and_vbase_give_identical_density(self):
        legacy = dict(PARAMS)
        legacy["Vmax"] = legacy.pop("Vbase")
        pd.testing.assert_frame_equal(calculate_forc_density(analytic_data(), legacy),
                                      calculate_forc_density(analytic_data(), PARAMS))

    def test_order_independence_and_reversal_independent_background_cancels(self):
        data = analytic_data()
        reference = calculate_forc_density(data, PARAMS)
        data["CurrentI2"] += 1e-6 * data.Voltage
        result = calculate_forc_density(data.sample(frac=1, random_state=1), PARAMS)
        np.testing.assert_allclose(result.Rho_uC_cm2_V2, reference.Rho_uC_cm2_V2, atol=1e-12)

    def test_voltage_fallback_and_negative_density_preserved(self):
        data = analytic_data()
        data.CurrentI2 *= -1
        result = calculate_forc_density(data, {**PARAMS, "film_thickness_nm": None})
        self.assertNotIn("E_MV_cm", result)
        np.testing.assert_allclose(result.loc[result.Valid, "Rho_uC_cm2_V2"], -3, atol=1e-12)

    def test_invalid_thickness_and_sparse_family(self):
        for thickness in (0, -5, float("nan")):
            with self.assertRaises(ValueError):
                validate_density_parameters({**PARAMS, "film_thickness_nm": thickness})
        with self.assertRaisesRegex(ValueError, "three"):
            calculate_forc_density(analytic_data().query("CurveIndex < 2"), PARAMS)

    def test_export_preserves_raw_and_adds_density_and_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            stem = Path(tmp)/"forc"
            path = stem.with_suffix(".xlsx")
            pd.DataFrame({"raw": [1, 2]}).to_excel(path, sheet_name="Raw_CH1", index=False)
            image = save_forc_density(analytic_data(), stem, path, PARAMS)
            self.assertTrue(image.is_file())
            sheets = pd.read_excel(path, sheet_name=None)
            self.assertEqual(sheets["Raw_CH1"].raw.tolist(), [1, 2])
            self.assertIn("Density_Settings", sheets)
            self.assertTrue(sheets["FORC_Density"].Valid.any())
            image = save_forc_density(analytic_data().query("CurveIndex < 2"), stem, path, PARAMS)
            self.assertIsNone(image)
            with pd.ExcelFile(path) as workbook:
                self.assertIn("Raw_CH1", workbook.sheet_names)


if __name__ == "__main__":
    unittest.main()
