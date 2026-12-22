"""Open-Meteo client (no API key needed).

Used as a real-time fallback when no OpenWeather key is configured (or when
OpenWeather fails), and for historical daily backfill. Data comes from the
Open-Meteo / CAMS air quality model (not an on-ground CPCB station).

Endpoints:
- https://air-quality-api.open-meteo.com/v1/air-quality  (current + hourly history)
- https://api.open-meteo.com/v1/forecast                 (current + daily weather)
- https://geocoding-api.open-meteo.com/v1/search         (place search)
"""
from __future__ import annotations

from collections import defaultdict

import requests

from .aqi import band_for, compute_cpcb_aqi

AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
TIMEOUT = 15
USER_AGENT = "AirGuard-AQI/1.0"
AIR_VARS = ("pm2_5", "pm10", "carbon_monoxide", "nitrogen_dioxide", "sulphur_dioxide", "ozone")


class OpenMeteoError(RuntimeError):
    pass


def _get(url, params, timeout=TIMEOUT):
    try:
        resp = requests.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    except requests.RequestException as exc:
        raise OpenMeteoError(f"Open-Meteo request failed: {exc}") from exc
    if resp.status_code >= 400:
        raise OpenMeteoError(f"Open-Meteo returned HTTP {resp.status_code}.")
    try:
        return resp.json()
    except ValueError as exc:
        raise OpenMeteoError("Open-Meteo returned a non-JSON response.") from exc


def _num(value, digits=2):
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _at(series, index):
    if not isinstance(series, list) or index >= len(series):
        return None
    return series[index]


def _normalize_air(comp):
    """Convert Open-Meteo concentrations to our storage units (CO -> mg/m3)."""
    co_ug = comp.get("carbon_monoxide")
    return {
        "ow_aqi": None,
        "pm25": _num(comp.get("pm2_5")),
        "pm10": _num(comp.get("pm10")),
        "co": _num(co_ug / 1000.0, 4) if co_ug is not None else None,
        "no2": _num(comp.get("nitrogen_dioxide")),
        "so2": _num(comp.get("sulphur_dioxide")),
        "o3": _num(comp.get("ozone")),
    }


def fetch_current(lat, lon, timeout=TIMEOUT):
    data = _get(AIR_URL, {
        "latitude": lat, "longitude": lon,
        "current": ",".join(AIR_VARS),
        "timezone": "Asia/Kolkata",
    }, timeout=timeout)
    current = data.get("current") or {}
    return _normalize_air(current)


def fetch_weather_current(lat, lon, timeout=TIMEOUT):
    data = _get(WEATHER_URL, {
        "latitude": lat, "longitude": lon,
        "current": "temperature_2m,relative_humidity_2m,surface_pressure,wind_speed_10m",
        "timezone": "Asia/Kolkata",
    }, timeout=timeout)
    current = data.get("current") or {}
    return {
        "temperature": _num(current.get("temperature_2m")),
        "humidity": _num(current.get("relative_humidity_2m")),
        "pressure": _num(current.get("surface_pressure")),
        "wind_speed": _num(current.get("wind_speed_10m")),
    }


def fetch_history_daily(lat, lon, days=92, timeout=30):
    """Return daily AQI rows for the past `days` days (excluding today).

    Hourly pollutant values are averaged per IST calendar day and converted
    to the CPCB AQI scale. Daily weather means are attached when available.
    """
    days = max(7, min(int(days), 92))
    air = _get(AIR_URL, {
        "latitude": lat, "longitude": lon,
        "hourly": ",".join(AIR_VARS),
        "past_days": days, "forecast_days": 0,
        "timezone": "Asia/Kolkata",
    }, timeout=timeout)
    hourly = air.get("hourly") or {}
    times = hourly.get("time") or []
    buckets = defaultdict(lambda: defaultdict(list))
    for i, ts in enumerate(times):
        try:
            day = str(ts)[:10]
        except Exception:
            continue
        for var in AIR_VARS:
            value = _at(hourly.get(var), i)
            if value is not None:
                try:
                    buckets[day][var].append(float(value))
                except (TypeError, ValueError):
                    pass

    weather_by_day = {}
    try:
        wx = _get(WEATHER_URL, {
            "latitude": lat, "longitude": lon,
            "daily": "temperature_2m_mean,relative_humidity_2m_mean,wind_speed_10m_max",
            "past_days": days, "forecast_days": 0,
            "timezone": "Asia/Kolkata",
        }, timeout=timeout)
        daily = wx.get("daily") or {}
        for i, day in enumerate(daily.get("time") or []):
            weather_by_day[str(day)] = {
                "temperature": _num(_at(daily.get("temperature_2m_mean"), i)),
                "humidity": _num(_at(daily.get("relative_humidity_2m_mean"), i)),
                "wind_speed": _num(_at(daily.get("wind_speed_10m_max"), i)),
            }
    except OpenMeteoError:
        weather_by_day = {}

    rows = []
    for day in sorted(buckets):
        b = buckets[day]
        if len(b.get("pm2_5", [])) < 12:  # need most of the day to average
            continue

        def mean(var):
            vals = b.get(var, [])
            return sum(vals) / len(vals) if vals else None

        co = mean("carbon_monoxide")
        pollutants = {
            "pm25": mean("pm2_5"), "pm10": mean("pm10"),
            "co": co / 1000.0 if co is not None else None,
            "no2": mean("nitrogen_dioxide"), "so2": mean("sulphur_dioxide"),
            "o3": mean("ozone"),
        }
        aqi_value, _sub = compute_cpcb_aqi(pollutants)
        if aqi_value is None:
            continue
        wx = weather_by_day.get(day, {})
        rows.append({
            "date": day,
            "aqi": float(aqi_value),
            "category": band_for(aqi_value)["category"],
            "pm25": _num(pollutants["pm25"]),
            "pm10": _num(pollutants["pm10"]),
            "co": _num(pollutants["co"], 4),
            "no2": _num(pollutants["no2"]),
            "so2": _num(pollutants["so2"]),
            "o3": _num(pollutants["o3"]),
            "temperature": wx.get("temperature"),
            "humidity": wx.get("humidity"),
            "wind_speed": wx.get("wind_speed"),
        })
    return rows


def geocode(query, limit=5, timeout=TIMEOUT):
    data = _get(GEO_URL, {"name": query, "count": limit, "language": "en", "format": "json"},
                timeout=timeout)
    results = []
    for item in data.get("results") or []:
        results.append({
            "name": item.get("name"),
            "state": item.get("admin1"),
            "country": item.get("country"),
            "latitude": item.get("latitude"),
            "longitude": item.get("longitude"),
        })
    return results
