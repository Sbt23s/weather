"""Data collection pipeline: OpenWeather / Open-Meteo / demo -> CPCB AQI -> DB."""
from __future__ import annotations

import logging
from datetime import timedelta

from flask import current_app

from ..extensions import db
from ..models import AqiReading, Location, utcnow
from . import firebase_sink, open_meteo, openweather
from .aqi import band_for, compute_cpcb_aqi, compute_rolling_pollutants
from .ml import registry

logger = logging.getLogger(__name__)


class CollectorError(RuntimeError):
    pass


def _empty_weather():
    return {"temperature": None, "humidity": None, "pressure": None, "wind_speed": None}


def _openweather_observation(location, api_key):
    air = openweather.fetch_air_quality(location.latitude, location.longitude, api_key)
    try:
        weather = openweather.fetch_weather(location.latitude, location.longitude, api_key)
    except openweather.OpenWeatherError:
        weather = _empty_weather()
    return air, weather, "openweather"


def _open_meteo_observation(location):
    air = open_meteo.fetch_current(location.latitude, location.longitude)
    if not any(air.get(k) is not None for k in ("pm25", "pm10", "co", "no2", "so2", "o3")):
        raise open_meteo.OpenMeteoError("Open-Meteo returned no pollutant values.")
    try:
        weather = open_meteo.fetch_weather_current(location.latitude, location.longitude)
    except open_meteo.OpenMeteoError:
        weather = _empty_weather()
    return air, weather, "open-meteo"


def _fetch_observation(location, config, now):
    """Pick the best available live source.

    Priority: OpenWeather (when a key is set) -> Open-Meteo (keyless, real-time)
    -> demo data (only when allowed and no live source works).
    """
    errors = []
    api_key = config.get("OPENWEATHER_API_KEY", "")
    if api_key:
        try:
            return _openweather_observation(location, api_key)
        except openweather.OpenWeatherError as exc:
            errors.append(str(exc))
            logger.warning("OpenWeather failed for %s: %s", location.name, exc)
    if config.get("ALLOW_OPEN_METEO", True):
        try:
            return _open_meteo_observation(location)
        except open_meteo.OpenMeteoError as exc:
            errors.append(str(exc))
            logger.warning("Open-Meteo failed for %s: %s", location.name, exc)
    if config.get("ALLOW_DEMO_DATA", True):
        return (openweather.demo_air_quality(location, now),
                openweather.demo_weather(location, now), "demo")
    raise CollectorError(
        "; ".join(errors)
        or "No data source is configured. Set OPENWEATHER_API_KEY or ALLOW_OPEN_METEO=true."
    )


def collect_location(location, app=None, force=False):
    """Collect one reading for a location. Returns a result dict."""
    app = app or current_app
    config = app.config
    now = utcnow()

    latest = (AqiReading.query.filter_by(location_id=location.id)
              .order_by(AqiReading.recorded_at.desc()).first())
    if not force and latest and (now - latest.recorded_at).total_seconds() < 240:
        return {"location": location.name, "skipped": True,
                "reason": "A reading was collected less than 4 minutes ago."}

    air, weather, source = _fetch_observation(location, config, now)

    # Once live data is available, remove simulated demo readings so history stays truthful
    if source != "demo":
        AqiReading.query.filter_by(location_id=location.id, source="demo").delete()

    history = (AqiReading.query
               .filter(AqiReading.location_id == location.id,
                       AqiReading.source != "open-meteo-history",
                       AqiReading.recorded_at >= now - timedelta(hours=24))
               .order_by(AqiReading.recorded_at.asc()).all())
    rolling = compute_rolling_pollutants(air, history)
    aqi_value, _sub = compute_cpcb_aqi(rolling)
    if aqi_value is None:
        raise CollectorError("Could not compute AQI from the received pollutants.")
    band = band_for(aqi_value)

    reading = AqiReading(
        location_id=location.id, recorded_at=now,
        aqi=float(aqi_value), category=band["category"], ow_aqi=air.get("ow_aqi"),
        pm25=_r(rolling.get("pm25")), pm10=_r(rolling.get("pm10")),
        co=_r(rolling.get("co"), 4), no2=_r(rolling.get("no2")),
        so2=_r(rolling.get("so2")), o3=_r(rolling.get("o3")),
        temperature=_r(weather.get("temperature")), humidity=_r(weather.get("humidity")),
        pressure=_r(weather.get("pressure")), wind_speed=_r(weather.get("wind_speed")),
        source=source,
    )
    db.session.add(reading)
    db.session.commit()

    # Optional cloud mirror (Firestore). Never blocks or fails collection.
    if firebase_sink.is_configured(config):
        firebase_sink.push_reading(reading.to_dict(), config)

    return {"location": location.name, "reading": reading.to_dict(), "skipped": False}


def _r(value, digits=2):
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def collect_all(app=None, run_alerts=True, refresh_forecasts=True, force=False):
    """Collect readings for every active location, then refresh forecasts and alerts."""
    app = app or current_app
    locations = Location.query.filter_by(active=True).all()
    collected, skipped, errors = 0, 0, []
    for location in locations:
        try:
            res = collect_location(location, app, force=force)
            if res.get("skipped"):
                skipped += 1
            else:
                collected += 1
        except Exception as exc:
            db.session.rollback()
            logger.warning("Collection failed for %s: %s", location.name, exc)
            errors.append({"location": location.name, "error": str(exc)})

    forecasts_generated = 0
    if refresh_forecasts and collected > 0:
        try:
            forecasts_generated = registry.generate_forecasts()
        except Exception as exc:
            db.session.rollback()
            logger.exception("Forecast refresh failed")
            errors.append({"location": "*", "error": f"Forecast refresh failed: {exc}"})

    alerts_created = 0
    if run_alerts and collected > 0:
        try:
            from .alerts import evaluate_alerts
            alerts_created = evaluate_alerts()
        except Exception as exc:
            db.session.rollback()
            logger.exception("Alert evaluation failed")
            errors.append({"location": "*", "error": f"Alert evaluation failed: {exc}"})

    return {
        "locations": len(locations), "collected": collected, "skipped": skipped,
        "errors": errors, "forecasts_generated": forecasts_generated,
        "alerts_created": alerts_created,
    }
