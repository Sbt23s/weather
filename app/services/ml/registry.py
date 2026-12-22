"""Model registry, training orchestration and forecast generation."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import joblib
from flask import current_app

from ...extensions import db
from ...models import AqiReading, Forecast, Location, ModelRegistry, utcnow
from ..aqi import category_for
from . import forecast as fc
from . import risk as rk

IST = ZoneInfo("Asia/Kolkata")
logger = logging.getLogger(__name__)


def _model_dir():
    path = Path(current_app.config["MODEL_DIR"])
    path.mkdir(parents=True, exist_ok=True)
    return path


def _version():
    return datetime.now(IST).strftime("%Y%m%d-%H%M%S")


def _active_row(model_type):
    return (ModelRegistry.query.filter_by(model_type=model_type, active=True)
            .order_by(ModelRegistry.id.desc()).first())


def active_registry_row(model_type):
    """Public accessor for the active registry row of a model type."""
    return _active_row(model_type)


def _live_readings(location_id):
    """Readings suitable for training/forecasting (real data only, last 400 days)."""
    since = utcnow() - timedelta(days=400)
    return (AqiReading.query
            .filter(AqiReading.location_id == location_id,
                    AqiReading.source != "demo",
                    AqiReading.recorded_at >= since)
            .order_by(AqiReading.recorded_at.asc()).all())


MAX_BLOB_BYTES = 30 * 1024 * 1024


def _register(model_type, algorithm, version, n_samples, data_source, metrics, path):
    ModelRegistry.query.filter_by(model_type=model_type, active=True).update({"active": False})
    blob = None
    try:
        data = Path(path).read_bytes()
        if len(data) <= MAX_BLOB_BYTES:
            blob = data  # lets serverless instances load the model from the database
    except OSError:
        pass
    row = ModelRegistry(
        model_type=model_type, version=version, algorithm=algorithm,
        trained_at=utcnow(), n_samples=n_samples, data_source=data_source,
        metrics=metrics, artifact_path=str(path), artifact_blob=blob, active=True,
    )
    db.session.add(row)
    db.session.commit()
    return row


def _prune_old_artifacts(model_type, keep_path):
    """Keep only the newest artifact file per model type."""
    directory = _model_dir()
    prefix = model_type + "_"
    for f in directory.glob(prefix + "*.joblib"):
        if str(f) != str(keep_path):
            try:
                f.unlink()
            except OSError:
                pass


def load_artifact(model_type):
    row = _active_row(model_type)
    if not row:
        return None, None
    path = Path(row.artifact_path)
    if not path.exists():
        if not row.artifact_blob:
            return None, None
        try:  # restore from the database copy (serverless / fresh disk)
            path = _model_dir() / path.name
            path.write_bytes(row.artifact_blob)
        except OSError:
            logger.exception("Could not restore %s artifact from database", model_type)
            return None, None
    try:
        return joblib.load(path), row
    except Exception:
        logger.exception("Failed to load %s artifact %s", model_type, path)
        return None, None


# ---------------------------------------------------------------------------
# Risk model
# ---------------------------------------------------------------------------

def train_risk():
    bundle = rk.train_risk_model()
    version = _version()
    bundle.update(version=version, trained_at=utcnow().isoformat() + "Z", source="guidance_rulebook")
    path = _model_dir() / f"risk_{version}.joblib"
    joblib.dump(bundle, path, compress=3)
    _prune_old_artifacts("risk", path)
    return _register("risk", "DecisionTreeClassifier", version, bundle["n_samples"],
                     "guidance_rulebook", bundle["metrics"], path)


# ---------------------------------------------------------------------------
# Forecast model
# ---------------------------------------------------------------------------

def _real_daily_frames():
    frames = []
    max_days = 0
    locations = Location.query.filter_by(active=True).all()
    for loc in locations:
        rows = _live_readings(loc.id)
        if not rows:
            continue
        payload = [{
            "recorded_at": r.recorded_at, "aqi": r.aqi, "pm25": r.pm25, "pm10": r.pm10,
            "temperature": r.temperature, "humidity": r.humidity, "wind_speed": r.wind_speed,
        } for r in rows]
        df = fc.daily_summary(payload)
        if len(df) >= 18:  # 7 lag days + enough samples to train & test
            frames.append(df)
            max_days = max(max_days, len(df))
    return frames, max_days


def train_forecast():
    min_days = int(current_app.config["MIN_REAL_TRAIN_DAYS"])
    frames, max_days = _real_daily_frames()
    if frames and max_days >= min_days:
        train_frames = frames
        source = "live_history"
    else:
        train_frames = [fc.baseline_frame()]
        source = "synthetic_baseline"
    bundle = fc.train_forecast_model(train_frames)
    version = _version()
    bundle.update(version=version, trained_at=utcnow().isoformat() + "Z", source=source,
                  real_days=max_days)
    path = _model_dir() / f"forecast_{version}.joblib"
    joblib.dump(bundle, path, compress=3)
    _prune_old_artifacts("forecast", path)
    return _register("forecast", "RandomForestRegressor (one per horizon, h=1..7)", version,
                     bundle["n_samples"], source, bundle["metrics"], path)


def generate_forecasts():
    """Regenerate the 7-day forecast for every active location with readings."""
    bundle, _row = load_artifact("forecast")
    if not bundle:
        # Lazy bootstrap (for example when the scheduler was disabled during startup)
        try:
            train_forecast()
        except Exception:
            logger.exception("Forecast bootstrapping failed")
            return 0
        bundle, _row = load_artifact("forecast")
    if not bundle:
        return 0
    generated = 0
    now = utcnow()
    allow_demo = current_app.config.get("ALLOW_DEMO_DATA", True)
    for loc in Location.query.filter_by(active=True).all():
        rows = _live_readings(loc.id)
        if not rows and allow_demo:
            # Demo mode only: show a calibrated forecast for clearly-labelled demo readings
            rows = (AqiReading.query
                    .filter(AqiReading.location_id == loc.id, AqiReading.source == "demo",
                            AqiReading.recorded_at >= utcnow() - timedelta(days=400))
                    .order_by(AqiReading.recorded_at.asc()).all())
        if not rows:
            continue
        payload = [{
            "recorded_at": r.recorded_at, "aqi": r.aqi, "pm25": r.pm25, "pm10": r.pm10,
            "temperature": r.temperature, "humidity": r.humidity, "wind_speed": r.wind_speed,
        } for r in rows]
        try:
            daily = fc.daily_summary(payload)
            points, note = fc.predict_week(bundle, daily, calibration_aqi=rows[-1].aqi)
            Forecast.query.filter_by(location_id=loc.id).delete()
            source_label = bundle.get("source", "unknown")
            if note:
                source_label = f"{source_label} ({note})"
            for p in points:
                db.session.add(Forecast(
                    location_id=loc.id,
                    generated_at=now,
                    target_date=date.fromisoformat(p["date"]),
                    predicted_aqi=p["predicted_aqi"],
                    lower_bound=p["lower_bound"],
                    upper_bound=p["upper_bound"],
                    category=category_for(p["predicted_aqi"]),
                    model_version=bundle.get("version"),
                    data_source=source_label,
                ))
            generated += 1
        except Exception:
            logger.exception("Forecast generation failed for location %s", loc.id)
            db.session.rollback()
    db.session.commit()
    return generated


def retrain_all():
    risk_row = train_risk()
    forecast_row = train_forecast()
    generated = generate_forecasts()
    return {"risk": risk_row.to_dict(), "forecast": forecast_row.to_dict(),
            "forecasts_generated": generated}


def ensure_models():
    """Train missing models on startup."""
    bundle, _ = load_artifact("risk")
    if bundle is None:
        try:
            train_risk()
        except Exception:
            logger.exception("Risk model bootstrap training failed")
    bundle, _ = load_artifact("forecast")
    if bundle is None:
        try:
            train_forecast()
            generate_forecasts()
        except Exception:
            logger.exception("Forecast model bootstrap training failed")


def risk_bundle():
    bundle, _ = load_artifact("risk")
    if bundle is None:
        train_risk()
        bundle, _ = load_artifact("risk")
    if bundle is None:
        raise RuntimeError("Health risk model is not available.")
    return bundle
