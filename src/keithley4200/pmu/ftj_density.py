"""Area normalization for FTJ results; acquisition currents remain unchanged."""
import math
import re


def validate_area(parameters):
    value = parameters.get('area_cm2')
    if isinstance(value, bool):
        raise ValueError('area_cm2 must be a finite positive area in cm^2')
    try:
        area = float(value)
    except (TypeError, ValueError):
        raise ValueError('area_cm2 must be a finite positive area in cm^2') from None
    if not math.isfinite(area) or area <= 0:
        raise ValueError('area_cm2 must be a finite positive area in cm^2')
    return area


def with_current_density(frame, parameters):
    """Add signed J in A/cm^2 to channel or derived tables, without mutation.

    Recognized currents: Current <channel>, CurrentI1/2, and ReadCurrent.
    Existing density columns are recalculated from current, never divided twice.
    """
    area = validate_area(parameters)
    if frame is None:
        return None
    result = frame.copy()
    for column in frame.columns:
        match = re.fullmatch(r'Current (\d+)', column)
        if match:
            name = f'CurrentDensity {match[1]} (A/cm^2)'
        elif column in ('CurrentI1', 'CurrentI2'):
            name = column.replace('Current', 'CurrentDensity') + '_A_cm2'
        elif column == 'ReadCurrent':
            name = 'ReadCurrentDensity_A_cm2'
        else:
            continue
        result[name] = frame[column] / area
    return result
