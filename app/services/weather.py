"""Weather service: current conditions + daily forecast for the dashboard.

Providers (in order):
1. OpenWeather (when OPENWEATHER_API_KEY is set) — current weather +
   5-day / 3-hour forecast aggregated to daily values.
2. Open-Meteo (keyless) — current weather + 7-day daily forecast.

If neither provider works, the caller can fall back to the stored reading's
weather values (temperature, humidity, pressure, wind).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import requests

from . import open_meteo, openweather

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 600
_TIMEOUT = 15
_HTTP_HEADERS = {"User-Agent": "AirGuard-AQI/1.0"}
_cache: dict = {}

# WMO weather interpretation codes (Open-Meteo) -> (label, icon, sky)
_WMO = {
    0: ("Clear sky", "clear", "clear"),
    1: ("Mainly clear", "partly", "partly"),
    2: ("Partly cloudy", "partly", "partly"),
    3: ("Overcast", "cloudy", "cloudy"),
    45: ("Fog", "fog", "fog"),
    48: ("Rime fog", "fog", "fog"),
    51: ("Light drizzle", "drizzle", "rain"),
    53: ("Drizzle", "drizzle", "rain"),
    55: ("Dense drizzle", "drizzle", "rain"),
    56: ("Freezing drizzle", "drizzle", "rain"),
    57: ("Freezing drizzle", "drizzle", "rain"),
    61: ("Light rain", "rain", "rain"),
    63: ("Rain", "rain", "rain"),
    65: ("Heavy rain", "rain", "rain"),
    66: ("Freezing rain", "rain", "rain"),
    67: ("Freezing rain", "rain", "rain"),
    71: ("Light snow", "snow", "snow"),
    73: ("Snow", "snow", "snow"),
    75: ("Heavy snow", "snow", "snow"),
    77: ("Snow grains", "snow", "snow"),
    80: ("Light showers", "showers", "rain"),
    81: ("Showers", "showers", "rain"),
    82: ("Heavy showers", "showers", "rain"),
    85: ("Snow showers", "snow", "snow"),
    86: ("Snow showers", "snow", "snow"),
    95: ("Thunderstorm", "thunder", "thunder"),
    96: ("Thunderstorm with hail", "thunder", "thunder"),
    99: ("Thunderstorm with hail", "thunder", "thunder"),
}


class WeatherError(RuntimeError):
    pass


def _round(value, digits=1):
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


def _wmo(code, is_day=True):
    try:
        key = int(code)
    except (TypeError, ValueError):
        key = 3
    label, icon, sky = _WMO.get(key, ("Cloudy", "cloudy", "cloudy"))
    if key in (0, 1, 2):
        icon = icon + ("-day" if is_day else "-night")
        if not is_day:
            sky = "night"
    return label, icon, sky


def _iso_from_unix(value):
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _from_open_meteo(lat, lon):
    params = {
        "latitude": lat,
        "longitude": lon,
        "current": ("temperature_2m,relative_humidity_2m,apparent_temperature,is_day,"
                    "precipitation,weather_code,cloud_cover,surface_pressure,"
                    "wind_speed_10m,wind_direction_10m"),
        "daily": ("weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,"
                  "precipitation_probability_max,uv_index_max"),
        "timezone": "Asia/Kolkata",
        "forecast_days": 7,
    }
    try:
        resp = requests.get(open_meteo.WEATHER_URL, params=params,
                            headers=_HTTP_HEADERS, timeout=_TIMEOUT)
    except requests.RequestException as exc:
        raise WeatherError(f"Open-Meteo weather request failed: {exc}") from exc
    if resp.status_code >= 400:
        raise WeatherError(f"Open-Meteo weather returned HTTP {resp.status_code}.")
    try:
        data = resp.json()
    except ValueError as exc:
        raise WeatherError("Open-Meteo weather returned a non-JSON response.") from exc

    cur = data.get("current") or {}
    daily = data.get("daily") or {}
    dates = daily.get("time") or []
    sunrise = daily.get("sunrise") or []
    sunset = daily.get("sunset") or []

    is_day = bool(cur.get("is_day", 1))
    wcode = cur.get("weather_code")
    label, icon, sky = _wmo(wcode, is_day)
    current = {
        "temperature": _round(cur.get("temperature_2m")),
        "feels_like": _round(cur.get("apparent_temperature")),
        "humidity": _round(cur.get("relative_humidity_2m"), 0),
        "pressure": _round(cur.get("surface_pressure"), 0),
        "wind_speed": _round(cur.get("wind_speed_10m")),
        "wind_direction": _round(cur.get("wind_direction_10m"), 0),
        "cloud_cover": _round(cur.get("cloud_cover"), 0),
        "precipitation": _round(cur.get("precipitation")),
        "weather_code": wcode,
        "condition": label,
        "icon": icon,
        "sky": sky,
        "is_day": is_day,
        "sunrise": _at(sunrise, 0),
        "sunset": _at(sunset, 0),
    }
    days = []
    for i, day in enumerate(dates[:7]):
        dcode = _at(daily.get("weather_code"), i)
        dlabel, dicon, dsky = _wmo(dcode, True)
        days.append({
            "date": day,
            "weather_code": dcode,
            "condition": dlabel,
            "icon": dicon,
            "sky": dsky,
            "tmax": _round(_at(daily.get("temperature_2m_max"), i)),
            "tmin": _round(_at(daily.get("temperature_2m_min"), i)),
            "precip_prob": _round(_at(daily.get("precipitation_probability_max"), i), 0),
            "uv_max": _round(_at(daily.get("uv_index_max"), i)),
            "sunrise": _at(sunrise, i),
            "sunset": _at(sunset, i),
        })
    return {"current": current, "daily": days}


def _ow_condition(code, icon):
    try:
        code = int(code or 800)
    except (TypeError, ValueError):
        code = 800
    is_day = not str(icon or "01d").endswith("n")
    if code >= 200:
        base = ("Thunderstorm", "thunder", "thunder")
    elif code >= 300:
        base = ("Drizzle", "drizzle", "rain")
    elif code >= 500:
        base = ("Rain", "rain", "rain")
    elif code >= 600:
        base = ("Snow", "snow", "snow")
    elif code >= 700:
        base = ("Fog / mist", "fog", "fog")
    elif code == 800:
        base = ("Clear sky", "clear-day" if is_day else "clear-night",
                "clear" if is_day else "night")
    elif code in (801, 802):
        base = ("Partly cloudy", "partly-day" if is_day else "partly-night",
                "partly" if is_day else "night")
    else:
        base = ("Cloudy", "cloudy", "cloudy")
    return base, is_day


def _from_openweather(lat, lon, api_key):
    cur = openweather._get(api_key, "/data/2.5/weather",
                           {"lat": lat, "lon": lon, "units": "metric"}, timeout=_TIMEOUT)
    forecast = openweather._get(api_key, "/data/2.5/forecast",
                                {"lat": lat, "lon": lon, "units": "metric"}, timeout=_TIMEOUT)
    main = cur.get("main") or {}
    wind = cur.get("wind") or {}
    clouds = cur.get("clouds") or {}
    wx = (cur.get("weather") or [{}])[0]
    (label, icon, sky), is_day = _ow_condition(wx.get("id"), wx.get("icon"))
    desc = str(wx.get("description") or "").strip().capitalize() or label
    rain = cur.get("rain") or {}
    current = {
        "temperature": _round(main.get("temp")),
        "feels_like": _round(main.get("feels_like")),
        "humidity": _round(main.get("humidity"), 0),
        "pressure": _round(main.get("pressure"), 0),
        "wind_speed": _round(float(wind["speed"]) * 3.6) if wind.get("speed") is not None else None,  # m/s -> km/h
        "wind_direction": _round(wind.get("deg"), 0),
        "cloud_cover": _round(clouds.get("all"), 0),
        "precipitation": _round(rain.get("1h", rain.get("3h", 0.0))),
        "weather_code": wx.get("id"),
        "condition": desc,
        "icon": icon,
        "sky": sky,
        "is_day": is_day,
        "sunrise": _iso_from_unix((cur.get("sys") or {}).get("sunrise")),
        "sunset": _iso_from_unix((cur.get("sys") or {}).get("sunset")),
    }

    buckets = {}
    for item in forecast.get("list") or []:
        try:
            dt = datetime.fromtimestamp(int(item.get("dt")), tz=timezone.utc)
        except (TypeError, ValueError, OSError):
            continue
        local = datetime.fromtimestamp(dt.timestamp() + 19800, tz=timezone.utc)  # IST
        key = local.strftime("%Y-%m-%d")
        bucket = buckets.setdefault(key, {"temps": [], "best": None, "best_diff": 99, "pop": 0.0})
        temp = (item.get("main") or {}).get("temp")
        if temp is not None:
            try:
                bucket["temps"].append(float(temp))
            except (TypeError, ValueError):
                pass
        diff = abs(local.hour - 12)
        if diff < bucket["best_diff"]:
            bucket["best_diff"], bucket["best"] = diff, item
        try:
            bucket["pop"] = max(bucket["pop"], float(item.get("pop") or 0))
        except (TypeError, ValueError):
            pass

    days = []
    for key in sorted(buckets)[:7]:
        bucket = buckets[key]
        item = bucket["best"] or {}
        w0 = (item.get("weather") or [{}])[0]
        dlabel, dicon, dsky = _ow_condition(w0.get("id"), w0.get("icon"))[0]
        days.append({
            "date": key,
            "weather_code": w0.get("id"),
            "condition": str(w0.get("description") or "").strip().capitalize() or dlabel,
            "icon": dicon,
            "sky": dsky,
            "tmax": _round(max(bucket["temps"]) if bucket["temps"] else None),
            "tmin": _round(min(bucket["temps"]) if bucket["temps"] else None),
            "precip_prob": _round(bucket["pop"] * 100, 0),
            "uv_max": None,
            "sunrise": None,
            "sunset": None,
        })
    return {"current": current, "daily": days}


def clear_cache():
    _cache.clear()


def weather_for_location(location, config, force=False):
    """Return {provider, current, daily, updated_at} for a location (cached 10 min)."""
    api_key = (config.get("OPENWEATHER_API_KEY") or "").strip()
    allow_meteo = bool(config.get("ALLOW_OPEN_METEO", True))
    cache_key = (int(location.id or 0), float(location.latitude), float(location.longitude),
                 bool(api_key), allow_meteo)
    now = time.time()
    if not force and cache_key in _cache:
        stamp, cached = _cache[cache_key]
        if now - stamp < CACHE_TTL_SECONDS:
            return cached

    errors = []
    bundle = None
    provider = "unavailable"
    if api_key:
        try:
            bundle = _from_openweather(location.latitude, location.longitude, api_key)
            provider = "openweather"
        except (openweather.OpenWeatherError, WeatherError, ValueError) as exc:
            errors.append(str(exc))
            logger.warning("OpenWeather weather failed for %s: %s", location.name, exc)
            if isinstance(exc, openweather.OpenWeatherAuthError):
                # Do not hammer OpenWeather with a bad key; fall back to Open-Meteo.
                pass
    if bundle is None and allow_meteo:
        try:
            bundle = _from_open_meteo(location.latitude, location.longitude)
            provider = "open-meteo"
        except (WeatherError, requests.RequestException, ValueError) as exc:
            errors.append(str(exc))
            logger.warning("Open-Meteo weather failed for %s: %s", location.name, exc)

    if bundle is None:
        return {
            "provider": "unavailable",
            "current": None,
            "daily": [],
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "errors": errors,
        }

    result = {
        "provider": provider,
        "current": bundle.get("current"),
        "daily": bundle.get("daily") or [],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _cache[cache_key] = (now, result)
    return result
