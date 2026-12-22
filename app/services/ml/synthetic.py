"""Synthetic baseline dataset for cold-start model training.

IMPORTANT: This is simulated data modelled on Coimbatore weather and CPCB AQI
patterns. It is used ONLY to train a baseline model before enough real
collected history exists (config MIN_REAL_TRAIN_DAYS). Once enough real daily
records are available the training pipeline retrains on real data and marks
data_source = "live_history". The data source is always shown in the admin
panel and attached to every forecast.
"""
from __future__ import annotations

import math
from datetime import date, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

IST = ZoneInfo("Asia/Kolkata")


def generate_synthetic_history(days=400, end_date=None, seed=42):
    rng = np.random.default_rng(seed)
    end = end_date or date.today()
    start = end - timedelta(days=days - 1)
    rows = []
    aqi_prev = 112.0
    for i in range(days):
        d = start + timedelta(days=i)
        doy = d.timetuple().tm_yday
        month = d.month
        # Winter (Nov-Feb) inversion -> higher AQI; SW monsoon (Jun-Sep) washes out
        winter = 1.0 + 0.26 * math.cos(2 * math.pi * (doy - 15) / 365.25)
        monsoon = 0.80 if month in (6, 7, 8, 9) else 1.0
        weekday = 1.07 if d.weekday() < 5 else 0.94
        target = 96.0 * winter * monsoon * weekday
        shock = rng.normal(0, 11.0)
        aqi = max(24.0, min(395.0, 0.60 * aqi_prev + 0.40 * target + shock))
        temp = 27.2 + 3.1 * math.sin(2 * math.pi * (doy - 100) / 365.25) + rng.normal(0, 1.2)
        humid = 71.0 - 9.0 * math.sin(2 * math.pi * (doy - 100) / 365.25)
        humid += 12.0 if month in (6, 7, 8, 9, 10) else 0.0
        humid = float(np.clip(humid + rng.normal(0, 4.0), 36, 95))
        wind = float(np.clip(rng.gamma(2.0, 1.0) + (1.1 if month in (6, 7, 8) else 0.4), 0.4, 8.5))
        pm25 = float(np.clip(aqi * 0.43 + rng.normal(0, 3.0), 5, 320))
        pm10 = float(np.clip(pm25 * 1.78 + rng.normal(0, 6.0), 10, 480))
        rows.append({
            "date": pd.Timestamp(d),
            "aqi": round(float(aqi), 1),
            "pm25": round(pm25, 1),
            "pm10": round(pm10, 1),
            "temp": round(float(temp), 1),
            "humidity": round(humid, 1),
            "wind": round(wind, 1),
        })
        aqi_prev = aqi
    return pd.DataFrame(rows)


def synthetic_tail(n=30, end_date=None):
    return generate_synthetic_history(days=max(n + 10, 40), end_date=end_date).tail(n).reset_index(drop=True)
