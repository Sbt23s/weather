"""CPCB (Central Pollution Control Board, India) AQI calculation utilities.

OpenWeather returns pollutant concentrations in ug/m3 (CO in ug/m3 as well).
This module converts concentrations to the Indian CPCB AQI scale (0-500),
which is NOT the same as OpenWeather's 1-5 "main.aqi" scale.
"""
from __future__ import annotations

# (concentration_low, concentration_high, index_low, index_high)
# CPCB sub-index breakpoints. Averaging period noted in comments.
BREAKPOINTS = {
    # PM2.5 - 24h average, ug/m3
    "pm25": [(0, 30, 0, 50), (30, 60, 50, 100), (60, 90, 100, 200),
             (90, 120, 200, 300), (120, 250, 300, 400), (250, 500, 400, 500)],
    # PM10 - 24h average, ug/m3
    "pm10": [(0, 50, 0, 50), (50, 100, 50, 100), (100, 250, 100, 200),
             (250, 350, 200, 300), (350, 430, 300, 400), (430, 600, 400, 500)],
    # NO2 - 24h average, ug/m3
    "no2": [(0, 40, 0, 50), (40, 80, 50, 100), (80, 180, 100, 200),
            (180, 280, 200, 300), (280, 400, 300, 400), (400, 800, 400, 500)],
    # SO2 - 24h average, ug/m3
    "so2": [(0, 40, 0, 50), (40, 80, 50, 100), (80, 380, 100, 200),
            (380, 800, 200, 300), (800, 1600, 300, 400), (1600, 3200, 400, 500)],
    # CO - 8h average, mg/m3
    "co": [(0, 1, 0, 50), (1, 2, 50, 100), (2, 10, 100, 200),
           (10, 17, 200, 300), (17, 34, 300, 400), (34, 50, 400, 500)],
    # O3 - 8h average, ug/m3
    "o3": [(0, 50, 0, 50), (50, 100, 50, 100), (100, 168, 100, 200),
           (168, 208, 200, 300), (208, 748, 300, 400), (748, 1000, 400, 500)],
}

AVERAGING_HOURS = {"pm25": 24, "pm10": 24, "no2": 24, "so2": 24, "co": 8, "o3": 8}

# CPCB AQI categories
BANDS = [
    (50, "Good", "#16a34a", "Air quality is good. Outdoor activities are safe for everyone."),
    (100, "Satisfactory", "#65a30d", "Air quality is satisfactory. Unusually sensitive people may notice mild effects."),
    (200, "Moderate", "#f59e0b", "Air quality is moderate. Sensitive groups should reduce long outdoor exertion."),
    (300, "Poor", "#f97316", "Air quality is poor. Respiratory problems are possible. Reduce outdoor activity."),
    (400, "Very Poor", "#dc2626", "Air quality is very poor. Long outdoor activity is dangerous. Stay indoors."),
    (500, "Severe", "#7f1d1d", "Air quality is severe. Serious health effects are likely. Avoid going outdoors."),
]

CATEGORIES = [band[1] for band in BANDS]


def _sub_index(value, pollutant):
    """Linear interpolation of CPCB sub-index for one pollutant."""
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if value < 0:
        value = 0.0
    points = BREAKPOINTS[pollutant]
    for c_lo, c_hi, i_lo, i_hi in points:
        if value <= c_hi:
            if c_hi == c_lo:
                return float(i_lo)
            return i_lo + (i_hi - i_lo) * (value - c_lo) / (c_hi - c_lo)
    return 500.0


def compute_cpcb_aqi(pollutants):
    """Return (aqi, sub_indices). AQI is None when no valid pollutant is present."""
    sub_indices = {}
    for pollutant in BREAKPOINTS:
        idx = _sub_index(pollutants.get(pollutant), pollutant)
        if idx is not None:
            sub_indices[pollutant] = round(idx, 1)
    valid = [v for v in sub_indices.values() if v is not None]
    if not valid:
        return None, sub_indices
    aqi = round(max(valid))
    return max(0, min(500, aqi)), sub_indices


def band_for(aqi):
    """Return the CPCB band description for an AQI value."""
    if aqi is None:
        return {"aqi": None, "category": "Unknown", "color": "#94a3b8", "message": "No data available."}
    aqi = float(aqi)
    for upper, name, color, message in BANDS:
        if aqi <= upper:
            return {"aqi": round(aqi, 1), "category": name, "color": color, "message": message}
    upper, name, color, message = BANDS[-1]
    return {"aqi": round(aqi, 1), "category": name, "color": color, "message": message}


def category_for(aqi):
    return band_for(aqi)["category"]


def color_for(aqi):
    return band_for(aqi)["color"]


def pm25_for_aqi(aqi):
    """Inverse CPCB PM2.5 curve. Used by the demo data generator to build a
    pollutant mix whose computed AQI lands near the requested value."""
    aqi = max(0.0, min(500.0, float(aqi)))
    for c_lo, c_hi, i_lo, i_hi in BREAKPOINTS["pm25"]:
        if aqi <= i_hi:
            if i_hi == i_lo:
                return c_lo
            return c_lo + (c_hi - c_lo) * (aqi - i_lo) / (i_hi - i_lo)
    return 500.0


def compute_rolling_pollutants(current, history):
    """Average current concentrations with recent readings using CPCB averaging
    windows (24h for PM/NO2/SO2, 8h for CO/O3) when history exists."""
    from ..models import utcnow  # local import to avoid cycles
    now = utcnow()
    out = {}
    for pollutant, hours in AVERAGING_HOURS.items():
        cur_val = current.get(pollutant)
        cutoff = now.timestamp() - hours * 3600
        values = []
        for reading in history:
            recorded = reading.recorded_at.replace(tzinfo=None)
            if recorded.timestamp() < cutoff or recorded > now:
                continue
            val = getattr(reading, pollutant, None)
            if val is not None:
                values.append(float(val))
        if cur_val is not None:
            values.append(float(cur_val))
        if not values:
            out[pollutant] = None
        else:
            out[pollutant] = sum(values) / len(values)
    return out
