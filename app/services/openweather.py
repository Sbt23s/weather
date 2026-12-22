"""OpenWeather API client + deterministic demo data generator.

Endpoints used:
- /data/2.5/air_pollution          (current air quality)
- /data/2.5/weather                (current weather)
- /geo/1.0/direct                  (place search for admin)
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from .aqi import pm25_for_aqi

IST = ZoneInfo("Asia/Kolkata")
BASE_URL = "https://api.openweathermap.org"
TIMEOUT = 15


class OpenWeatherError(RuntimeError):
    pass


class OpenWeatherAuthError(OpenWeatherError):
    pass


def _get(api_key, path, params, timeout=TIMEOUT):
    params = dict(params)
    params["appid"] = api_key
    try:
        resp = requests.get(BASE_URL + path, params=params, timeout=timeout)
    except requests.RequestException as exc:
        raise OpenWeatherError(f"OpenWeather request failed: {exc}") from exc
    if resp.status_code == 401:
        raise OpenWeatherAuthError("OpenWeather API key is invalid or not active yet (new keys can take a few hours).")
    if resp.status_code == 429:
        raise OpenWeatherError("OpenWeather rate limit reached. Try again later.")
    if resp.status_code >= 400:
        raise OpenWeatherError(f"OpenWeather returned HTTP {resp.status_code}.")
    try:
        return resp.json()
    except ValueError as exc:
        raise OpenWeatherError("OpenWeather returned a non-JSON response.") from exc


def fetch_air_quality(lat, lon, api_key, timeout=TIMEOUT):
    data = _get(api_key, "/data/2.5/air_pollution",
                {"lat": lat, "lon": lon}, timeout=timeout)
    items = data.get("list") or []
    if not items:
        raise OpenWeatherError("OpenWeather returned no air quality data for this location.")
    item = items[0]
    comp = item.get("components") or {}
    co_ug = comp.get("co")
    return {
        "ow_aqi": (item.get("main") or {}).get("aqi"),
        "pm25": _num(comp.get("pm2_5")),
        "pm10": _num(comp.get("pm10")),
        "co": round(co_ug / 1000.0, 4) if co_ug is not None else None,  # ug/m3 -> mg/m3
        "no2": _num(comp.get("no2")),
        "so2": _num(comp.get("so2")),
        "o3": _num(comp.get("o3")),
    }


def fetch_weather(lat, lon, api_key, timeout=TIMEOUT):
    data = _get(api_key, "/data/2.5/weather",
                {"lat": lat, "lon": lon, "units": "metric"}, timeout=timeout)
    main = data.get("main") or {}
    wind = data.get("wind") or {}
    return {
        "temperature": _num(main.get("temp")),
        "humidity": _num(main.get("humidity")),
        "pressure": _num(main.get("pressure")),
        "wind_speed": _num(wind.get("speed")),
    }


def geocode(query, api_key, limit=5, timeout=TIMEOUT):
    data = _get(api_key, "/geo/1.0/direct",
                {"q": query, "limit": limit}, timeout=timeout)
    if not isinstance(data, list):
        return []
    results = []
    for item in data:
        results.append({
            "name": item.get("name"),
            "state": item.get("state"),
            "country": item.get("country"),
            "latitude": item.get("lat"),
            "longitude": item.get("lon"),
        })
    return results


def _num(value):
    try:
        return round(float(value), 2) if value is not None else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Demo data (used ONLY when no OpenWeather key is configured and
# ALLOW_DEMO_DATA=true). Values are deterministic per location and 10-minute
# slot so every refresh shows smooth, plausible Coimbatore-like data.
# ---------------------------------------------------------------------------

def _rng_for(location, when):
    bucket = int(when.timestamp() // 600)
    seed = (int(location.id or 1) * 100003 + bucket * 7919) % (2 ** 32)
    return random.Random(seed)


def demo_air_quality(location, when=None):
    when = when or datetime.now(timezone.utc)
    ist = when.astimezone(IST)
    rng = _rng_for(location, when)

    locality = 0.72 + ((int(location.id or 1) * 37) % 11) / 14.0  # 0.72 .. 1.43
    month = ist.month
    seasonal = 1.22 if month in (11, 12, 1, 2) else (0.80 if month in (6, 7, 8, 9) else 1.0)
    hour = ist.hour + ist.minute / 60.0
    diurnal = 1.0 + 0.16 * math.cos(2 * math.pi * (hour - 8) / 24.0) + 0.10 * math.cos(2 * math.pi * (hour - 19) / 24.0)
    weekend = 0.90 if ist.weekday() >= 5 else 1.0
    # smooth drift per 10-minute bucket
    drift = 0.0
    for back in range(4):
        seed_bucket = int(when.timestamp() // 600) - back
        r = random.Random((int(location.id or 1) * 100003 + seed_bucket * 7919) % (2 ** 32))
        drift += r.gauss(0, 4.0) * (0.75 ** back)

    target_aqi = max(22.0, min(430.0, 92.0 * locality * seasonal * diurnal * weekend + drift))
    pm25 = max(4.0, pm25_for_aqi(target_aqi) * rng.uniform(0.94, 1.06))
    pm10 = max(8.0, pm25 * rng.uniform(1.65, 1.95))
    co = max(0.1, 0.32 + target_aqi * 0.0042 + rng.gauss(0, 0.05))
    no2 = max(5.0, 16 + target_aqi * 0.085 + rng.gauss(0, 3))
    so2 = max(3.0, 6 + target_aqi * 0.032 + rng.gauss(0, 1.5))
    o3 = max(10.0, 28 + target_aqi * 0.12 + rng.gauss(0, 5))
    return {
        "ow_aqi": 1 if target_aqi <= 50 else 2 if target_aqi <= 100 else 3 if target_aqi <= 200 else 4 if target_aqi <= 300 else 5,
        "pm25": round(pm25, 2),
        "pm10": round(pm10, 2),
        "co": round(co, 4),
        "no2": round(no2, 2),
        "so2": round(so2, 2),
        "o3": round(o3, 2),
    }


def demo_weather(location, when=None):
    when = when or datetime.now(timezone.utc)
    ist = when.astimezone(IST)
    rng = _rng_for(location, when)
    month = ist.month
    hour = ist.hour + ist.minute / 60.0
    seasonal = -1.4 if month in (12, 1) else (1.2 if month in (3, 4, 5) else 0.2)
    temperature = 27.0 + seasonal + 3.2 * math.cos(2 * math.pi * (hour - 15) / 24.0) + rng.gauss(0, 0.7)
    humidity = 76.0 - (temperature - 27.0) * 2.1 + (10 if month in (6, 7, 8, 9, 10) else 0) + rng.gauss(0, 4)
    humidity = max(35.0, min(96.0, humidity))
    wind_speed = max(0.4, rng.gammavariate(2.0, 1.1) + (0.9 if month in (6, 7, 8) else 0.0))
    return {
        "temperature": round(temperature, 1),
        "humidity": round(humidity, 1),
        "pressure": round(1012 + rng.gauss(0, 2.5), 1),
        "wind_speed": round(wind_speed, 1),
    }
