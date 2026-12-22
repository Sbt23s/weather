"""7-day AQI forecasting with Random Forest Regression.

One Random Forest regressor is trained per forecast horizon (day 1..7) on
lagged AQI, lagged PM, weather and calendar features built from daily
averages. Predictions come with an 80% interval (10th-90th percentile of the
individual decision trees).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

from .synthetic import generate_synthetic_history, synthetic_tail

HORIZONS = [1, 2, 3, 4, 5, 6, 7]
FEATURES = ["aqi_lag1", "aqi_lag2", "aqi_lag3", "aqi_lag7",
            "pm25_lag1", "pm10_lag1", "temp", "humidity", "wind",
            "doy_sin", "doy_cos", "dow"]
ARTIFACT_NAME = "forecast_latest.joblib"


def daily_summary(rows, location_id=None):
    """Build a consecutive daily frame from AQI readings (IST calendar days)."""
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["recorded_at"] = pd.to_datetime(df["recorded_at"])
    # Convert UTC -> IST (UTC+5:30) and take the calendar day
    df["date"] = (df["recorded_at"] + pd.Timedelta(hours=5, minutes=30)).dt.normalize()
    agg = df.groupby("date").agg(
        aqi=("aqi", "mean"),
        pm25=("pm25", "mean"),
        pm10=("pm10", "mean"),
        temp=("temperature", "mean"),
        humidity=("humidity", "mean"),
        wind=("wind_speed", "mean"),
    ).reset_index()
    full = pd.date_range(agg["date"].min(), agg["date"].max(), freq="D")
    agg = agg.set_index("date").reindex(full)
    agg[["temp", "humidity", "wind", "pm25", "pm10", "aqi"]] = (
        agg[["temp", "humidity", "wind", "pm25", "pm10", "aqi"]]
    ).interpolate(limit=3, limit_area="inside")
    agg = agg.dropna(subset=["aqi"]).reset_index().rename(columns={"index": "date"})
    agg["date"] = pd.to_datetime(agg["date"])
    # Fill any remaining weather gaps with column medians / defaults
    for col, default in (("temp", 27.0), ("humidity", 70.0), ("wind", 2.0)):
        agg[col] = agg[col].fillna(agg[col].median() if agg[col].notna().any() else default)
    for col in ("pm25", "pm10"):
        agg[col] = agg[col].fillna(agg["aqi"] * 0.45)
    return agg[["date", "aqi", "pm25", "pm10", "temp", "humidity", "wind"]].reset_index(drop=True)


def feature_frame(df):
    d = df.copy()
    d["aqi_lag1"] = d["aqi"].shift(1)
    d["aqi_lag2"] = d["aqi"].shift(2)
    d["aqi_lag3"] = d["aqi"].shift(3)
    d["aqi_lag7"] = d["aqi"].shift(7)
    d["pm25_lag1"] = d["pm25"].shift(1)
    d["pm10_lag1"] = d["pm10"].shift(1)
    doy = d["date"].dt.day_of_year.astype(float)
    d["doy_sin"] = np.sin(2 * math.pi * doy / 365.25)
    d["doy_cos"] = np.cos(2 * math.pi * doy / 365.25)
    d["dow"] = d["date"].dt.day_of_week.astype(float)
    return d


def _supervised(df, horizon):
    d = feature_frame(df)
    X = d[FEATURES]
    y = d["aqi"].shift(-horizon)
    mask = X.notna().all(axis=1) & y.notna()
    return X[mask].astype(float), y[mask].astype(float)


def _new_model():
    return RandomForestRegressor(
        n_estimators=120, min_samples_leaf=3, max_features=0.8,
        random_state=42, n_jobs=-1,
    )


def train_forecast_model(frames):
    """frames: list of daily DataFrames (one per location).

    Returns a bundle dict: models, metrics, feature importances, source-agnostic.
    """
    models = {}
    per_horizon = {}
    sample_count = 0
    # parameters
    params = dict(n_estimators=120, min_samples_leaf=3, max_features=0.8, random_state=42, n_jobs=-1)

    for h in HORIZONS:
        Xs, ys = [], []
        for df in frames:
            X, y = _supervised(df, h)
            if len(X) > 0:
                Xs.append(X)
                ys.append(y)
        if not Xs:
            raise ValueError("Not enough daily history to train the forecast model.")
        X = pd.concat(Xs, ignore_index=True)
        y = pd.concat(ys, ignore_index=True)

        # Time-ordered holdout (last 20%) per pooled data: evaluate with a simple split
        split = max(int(len(X) * 0.8), 1)
        if len(X) - split >= 3:
            m = RandomForestRegressor(**params)
            m.fit(X.iloc[:split], y.iloc[:split])
            pred = m.predict(X.iloc[split:])
            mae = float(mean_absolute_error(y.iloc[split:], pred))
            rmse = float(math.sqrt(mean_squared_error(y.iloc[split:], pred)))
            r2 = float(r2_score(y.iloc[split:], pred)) if len(y.iloc[split:]) > 1 else 0.0
        else:
            mae = rmse = r2 = None

        model = RandomForestRegressor(**params)
        model.fit(X, y)
        models[h] = model
        if mae is not None:
            per_horizon[str(h)] = {"mae": round(mae, 2), "rmse": round(rmse, 2), "r2": round(r2, 3)}
        sample_count += len(X)

    # Aggregate metrics
    valid = [v for v in per_horizon.values() if v["mae"] is not None]
    if valid:
        metrics = {
            "mae": round(float(np.mean([v["mae"] for v in valid])), 2),
            "rmse": round(float(np.mean([v["rmse"] for v in valid])), 2),
            "r2": round(float(np.mean([v["r2"] for v in valid])), 3),
            "per_horizon": per_horizon,
        }
    else:
        metrics = {"mae": None, "rmse": None, "r2": None, "per_horizon": {}}

    importances = np.mean([m.feature_importances_ for m in models.values()], axis=0)
    return {
        "models": models,
        "features": FEATURES,
        "metrics": metrics,
        "n_samples": int(sample_count),
        "feature_importances": {f: round(float(v), 4) for f, v in zip(FEATURES, importances)},
    }


def predict_week(bundle, daily_df, calibration_aqi=None):
    """Predict the next 7 days from the latest row of daily_df.

    If daily_df has fewer than 8 days, a synthetic tail is used as the feature
    context and predictions are calibrated to the latest observed AQI.
    Returns (forecast_list, note).
    """
    note = ""
    df = daily_df.copy() if daily_df is not None and not daily_df.empty else pd.DataFrame()
    if len(df) < 8:
        end = df["date"].iloc[-1].date() if len(df) else None
        df = synthetic_tail(30, end_date=end)
        note = "calibrated_baseline"
    d = feature_frame(df)
    valid = d.dropna(subset=FEATURES)
    if valid.empty:
        raise ValueError("Not enough data to build prediction features.")
    last = valid.iloc[-1]
    x = pd.DataFrame([last[FEATURES].astype(float).values], columns=FEATURES)
    last_date = pd.Timestamp(df["date"].iloc[-1]).date()

    forecasts = []
    for h in HORIZONS:
        model = bundle["models"][h]
        tree_preds = np.array([float(t.predict(x.values)[0]) for t in model.estimators_])
        mean = float(np.mean(tree_preds))
        lo = float(np.percentile(tree_preds, 10))
        hi = float(np.percentile(tree_preds, 90))
        forecasts.append({
            "date": last_date + pd.Timedelta(days=h),
            "aqi": mean, "lower": lo, "upper": hi,
        })

    if note and calibration_aqi is not None and forecasts[0]["aqi"] > 1:
        factor = float(np.clip(calibration_aqi / forecasts[0]["aqi"], 0.5, 2.0))
        for point in forecasts:
            point["aqi"] *= factor
            point["lower"] *= factor
            point["upper"] *= factor
        note = f"calibrated_baseline x{factor:.2f}"

    result = []
    for point in forecasts:
        mean = float(np.clip(point["aqi"], 5, 500))
        lo = float(np.clip(min(point["lower"], mean), 0, 500))
        hi = float(np.clip(max(point["upper"], mean), 0, 500))
        result.append({
            "date": pd.Timestamp(point["date"]).date().isoformat(),
            "predicted_aqi": round(mean, 1),
            "lower_bound": round(lo, 1),
            "upper_bound": round(hi, 1),
        })
    return result, note


def baseline_frame():
    return generate_synthetic_history(days=400)
