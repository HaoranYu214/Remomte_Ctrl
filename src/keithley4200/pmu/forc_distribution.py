"""FORC density from constant-rate return currents; no instrument commands.

Use measured DUT voltage and CurrentI2 (already -I(CH2)). With the signed
return ramp rate, rho = -0.5*d2P/(dVr*dV) = -0.5/(A*dV/dt)*dI/dVr.
This sign makes added positive switching current at more negative Vr positive.
It is explicit rather than inferred from the plot or replaced by abs(rho).
Field conversion assumes the measured voltage drops across the stated film.
Reference: Schenk et al., DOI 10.1021/acsami.5b05773 (FORC procedure).
"""
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


def forc_base_voltage(params):
    """Read signed starting/return voltage; accept Vmax from older raw files.

    Voltages are relative to offset. A nonzero value is required because the
    existing sweep-time reference is a span of 2*abs(Vbase).
    """
    value = float(params["Vbase"] if "Vbase" in params else params["Vmax"])
    if "Vbase" in params and "Vmax" in params and float(params["Vmax"]) != value:
        raise ValueError("Conflicting Vbase and legacy Vmax; supply only Vbase.")
    if not np.isfinite(value) or value == 0:
        raise ValueError("Vbase must be finite and nonzero.")
    return value


def validate_density_parameters(params):
    thickness = params.get("film_thickness_nm")
    if thickness is not None and (not np.isfinite(thickness) or thickness <= 0):
        raise ValueError("film_thickness_nm must be positive and finite, or None for voltage axes.")
    for key, default, minimum in (("density_grid_points", 201, 3),
                                  ("density_smoothing_radius", 2, 1)):
        value = params.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < minimum:
            raise ValueError(f"{key} must be an integer >= {minimum}.")


def calculate_forc_density(data, params):
    """Fit local current-vs-Vr lines on a common V grid, without extrapolation.

    Radius r uses at most 2*r+1 neighboring reversal curves. At least three
    valid curves, including both sides of the center Vr, are required. Edge
    rows and unmeasured regions stay NaN. Unequal Vr spacing is supported.
    Repeated measured voltages are averaged before interpolation. Vr includes
    the programmed offset; it is not an inferred measured reversal voltage.
    """
    validate_density_parameters(params)
    curves = []
    for _, curve in data[data.Branch == "Return"].groupby("CurveIndex"):
        vr = float(curve.ReversalVoltage.iloc[0]) + float(params["offset"])
        values = curve[["Voltage", "CurrentI2"]].replace([np.inf, -np.inf], np.nan).dropna()
        values = values.groupby("Voltage", as_index=False).CurrentI2.mean().sort_values("Voltage")
        if len(values) >= 2:
            curves.append((vr, values.Voltage.to_numpy(), values.CurrentI2.to_numpy()))
    curves.sort(key=lambda item: item[0])
    if len(curves) < 3:
        raise ValueError("FORC density requires at least three usable reversal curves.")
    reversal = np.array([item[0] for item in curves])
    if np.any(np.diff(reversal) <= 0):
        raise ValueError("FORC density requires distinct reversal voltages.")
    grid = np.linspace(min(item[1][0] for item in curves),
                       max(item[1][-1] for item in curves), params.get("density_grid_points", 201))
    currents = np.array([np.interp(grid, voltage, current, left=np.nan, right=np.nan)
                         for _, voltage, current in curves])
    # Return toward positive saturation occupies V >= Vr; negative uses V <= Vr.
    direction = np.sign(forc_base_voltage(params))
    currents[direction * (grid[None, :] - reversal[:, None]) < 0] = np.nan
    density = np.full_like(currents, np.nan)
    radius = params.get("density_smoothing_radius", 2)
    slope = 2 * forc_base_voltage(params) / float(params["full_sweep_time"])
    scale = -0.5e6 / (float(params["area_cm2"]) * slope)
    for row in range(1, len(curves)-1):
        indices = np.arange(max(0, row-radius), min(len(curves), row+radius+1))
        for column in np.flatnonzero(np.isfinite(currents[row])):
            valid = indices[np.isfinite(currents[indices, column])]
            if len(valid) < 3 or not (np.any(valid < row) and np.any(valid > row)):
                continue
            x = reversal[valid] - reversal[valid].mean()
            y = currents[valid, column]
            density[row, column] = scale * np.dot(x, y-y.mean()) / np.dot(x, x)
    voltage, vr = np.meshgrid(grid, reversal)
    table = pd.DataFrame({"Voltage_V": voltage.ravel(), "ReversalVoltage_V": vr.ravel(),
                          "CurrentI2_A": currents.ravel(),
                          "Rho_uC_cm2_V2": density.ravel(), "Valid": np.isfinite(density).ravel()})
    thickness = params.get("film_thickness_nm")
    if thickness is not None:
        field_factor = 10.0 / float(thickness)  # V/nm -> MV/cm
        table["E_MV_cm"] = table.Voltage_V * field_factor
        table["Er_MV_cm"] = table.ReversalVoltage_V * field_factor
        table["Rho_uC_cm2_per_MVcm2"] = density.ravel() / field_factor**2
    return table


def prepare_forc_density(data, params):
    """Calculate density and settings without reading or writing a workbook."""
    try:
        table = calculate_forc_density(data, params)
        status = "complete" if table.Valid.any() else "insufficient overlapping return data"
    except ValueError as exc:
        table = pd.DataFrame()
        status = str(exc)
    settings = {
        "status": status, "method": "local linear fit of return CurrentI2 versus Vr at fixed V",
        "definition": "rho = -0.5*d2P/(dVr*dV); CurrentI2 = -I(CH2)",
        "voltage_sweep_rate_V_s": 2*forc_base_voltage(params)/params["full_sweep_time"],
        "film_thickness_nm": params.get("film_thickness_nm"),
        "grid_points": params.get("density_grid_points", 201),
        "smoothing_radius": params.get("density_smoothing_radius", 2),
        "reversal_coordinate": "programmed Vr + offset",
        "field_assumption": "E=measured DUT voltage / film thickness",
        "density_units_voltage": "uC cm^-2 V^-2",
        "density_units_field": "uC cm^-2 (MV/cm)^-2",
    }
    return table, settings


def save_forc_density(data, output_stem, workbook_path, params):
    """Compatibility entry: append density tables and draw the map."""
    table, settings = prepare_forc_density(data, params)
    with pd.ExcelWriter(workbook_path, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
        table.to_excel(writer, sheet_name="FORC_Density", index=False)
        pd.DataFrame([dict(name=k, value=str(v)) for k, v in settings.items()]).to_excel(
            writer, sheet_name="Density_Settings", index=False)
    return plot_forc_density(table, settings, output_stem, params)


def plot_forc_density(table, settings, output_stem, params):
    """Draw an already calculated density table without reopening its workbook."""
    status = settings["status"]
    if status != "complete":
        print(f"FORC density plot skipped: {status}. Raw data remain saved.")
        return None
    field = params.get("film_thickness_nm") is not None
    xkey, ykey, zkey = (("E_MV_cm", "Er_MV_cm", "Rho_uC_cm2_per_MVcm2") if field else
                        ("Voltage_V", "ReversalVoltage_V", "Rho_uC_cm2_V2"))
    matrix = table.pivot(index=ykey, columns=xkey, values=zkey)
    # Keep signed values, including negative regions and the unsampled mask.
    z = np.ma.masked_invalid(matrix.to_numpy())
    limit = max(float(np.max(np.abs(z.compressed()))), 1e-12)
    fig, ax = plt.subplots(figsize=(7, 6))
    try:
        contour = ax.pcolormesh(matrix.columns, matrix.index, z, shading="nearest",
                                cmap="RdBu_r", vmin=-limit, vmax=limit, rasterized=True)
        if np.ptp(z.compressed()) > 1e-12 and np.sum(np.any(~np.ma.getmaskarray(z), axis=1)) >= 2:
            # Omit only the zero contour: tiny interpolation roundoff would
            # otherwise draw many lines on a visually zero background.
            levels = np.linspace(-limit, limit, 13)
            levels = levels[np.abs(levels) > limit*1e-6]
            ax.contour(matrix.columns, matrix.index, z, levels=levels,
                       colors="black", linewidths=.35, alpha=.5, corner_mask=False)
        unit = "MV/cm" if field else "V"
        ax.set(xlabel=f"{'E' if field else 'V'} ({unit})",
               ylabel=f"{'Er' if field else 'Vr'} ({unit})", title="FORC switching density (I2)")
        lower = min(matrix.columns.min(), matrix.index.min())
        upper = max(matrix.columns.max(), matrix.index.max())
        ax.plot([lower, upper], [lower, upper], "k--", linewidth=.7)
        ax.set_xlim(matrix.columns.min(), matrix.columns.max())
        ax.set_ylim(matrix.index.min(), matrix.index.max())
        ax.set_aspect("equal", adjustable="box")
        fig.colorbar(contour, ax=ax, label=f"rho [uC/cm²/({unit})²]")
        fig.tight_layout()
        path = Path(f"{output_stem}_density_{'E_Er' if field else 'V_Vr'}.png")
        fig.savefig(path, dpi=250)
    finally:
        plt.close(fig)
    return path
