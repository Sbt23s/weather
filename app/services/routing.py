"""Green route calculation: route alternatives + pollution exposure estimate.

Providers:
1. Google Directions API (if GOOGLE_MAPS_API_KEY is set) - returns alternatives.
2. OSRM public driving router (no key) as fallback.
3. Straight-line estimate as last resort (clearly flagged).

Exposure for each route is estimated with inverse-distance-weighted (IDW)
interpolation of the latest AQI readings from all active monitoring locations,
sampled along the route geometry.
"""
from __future__ import annotations

import logging
import re
import math

import requests
from flask import current_app

from ..extensions import db
from ..models import AqiReading, Location, RouteQuery
from .aqi import band_for

logger = logging.getLogger(__name__)

USER_AGENT = "AirGuard-AQI/1.0 (green-route)"


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

TRAFFIC_UPLIFT = 0.12  # up to +12% exposure when a route is entirely on busy main roads


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _cumulative(points):
    cum = [0.0]
    for i in range(1, len(points)):
        cum.append(cum[-1] + haversine_km(points[i - 1][0], points[i - 1][1],
                                          points[i][0], points[i][1]))
    return cum


def sample_route(points, max_points=40, min_spacing_km=0.35):
    """Sample points roughly every `min_spacing_km` along the polyline."""
    if not points:
        return []
    if len(points) <= 2:
        return list(points)
    cum = _cumulative(points)
    total = cum[-1]
    if total <= 0:
        return [points[0]]
    step = max(total / max_points, min_spacing_km)
    targets = []
    d = 0.0
    while d <= total:
        targets.append(d)
        d += step
    if targets[-1] < total:
        targets.append(total)

    samples = []
    j = 0
    for t in targets:
        while j < len(cum) - 2 and cum[j + 1] < t:
            j += 1
        seg_len = cum[j + 1] - cum[j]
        frac = 0.0 if seg_len <= 0 else (t - cum[j]) / seg_len
        frac = max(0.0, min(1.0, frac))
        lat = points[j][0] + (points[j + 1][0] - points[j][0]) * frac
        lng = points[j][1] + (points[j + 1][1] - points[j][1]) * frac
        samples.append((lat, lng))
    return samples


def decode_polyline(encoded):
    """Decode a Google encoded polyline into [[lat, lng], ...]."""
    if not encoded:
        return []
    points = []
    index, lat, lng = 0, 0, 0
    length = len(encoded)
    while index < length:
        for is_lng in (False, True):
            shift, result = 0, 0
            while True:
                if index >= length:
                    return points
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if is_lng:
                lng += delta
            else:
                lat += delta
        points.append([lat / 1e5, lng / 1e5])
    return points


# ---------------------------------------------------------------------------
# Route providers
# ---------------------------------------------------------------------------

def _google_routes(origin, destination, api_key):
    url = "https://maps.googleapis.com/maps/api/directions/json"
    params = {
        "origin": f"{origin['lat']},{origin['lng']}",
        "destination": f"{destination['lat']},{destination['lng']}",
        "mode": "driving",
        "alternatives": "true",
        "key": api_key,
    }
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    status = data.get("status")
    if status != "OK":
        raise RuntimeError(f"Google Directions error: {status} {data.get('error_message', '')}".strip())
    routes = []
    for route in data.get("routes", []):
        distance_m, duration_s = 0.0, 0.0
        for leg in route.get("legs", []):
            distance_m += float((leg.get("distance") or {}).get("value", 0))
            duration_s += float((leg.get("duration") or {}).get("value", 0))
        points = decode_polyline((route.get("overview_polyline") or {}).get("points", ""))
        if not points:
            continue
        summary = route.get("summary") or "Driving route"
        routes.append({
            "provider": "google",
            "summary": summary,
            "distance_km": round(distance_m / 1000.0, 2),
            "duration_min": round(duration_s / 60.0, 1),
            "points": points,
        })
    return routes


_MAJOR_REF = re.compile(r"^(NH|SH|MDR|AH)[\s-]*\d", re.I)
_MAJOR_NAME = re.compile(r"(highway|bypass|by-pass|flyover|ring road|trunk|avinashi|trichy|mettupalayam|sathy|palakkad|pollachi)", re.I)


def _road_profile(route):
    """Return (share of route on main roads 0..1, up to 3 main road names by length)."""
    total, major, lengths = 0.0, 0.0, {}
    segments = []
    for leg in route.get("legs", []):
        for step in leg.get("steps", []):
            dist = float(step.get("distance") or 0)
            name = (step.get("name") or "").strip()
            ref = (step.get("ref") or "").strip()
            total += dist
            if not name and not ref:
                continue
            label = name or ref
            if ref and name and _MAJOR_REF.match(ref):
                label = f"{name} ({ref})"
            is_major = bool(_MAJOR_REF.match(ref) or _MAJOR_REF.match(name) or _MAJOR_NAME.search(name))
            if segments and segments[-1]["name"] == label:
                segments[-1]["m"] += dist
            else:
                segments.append({"name": label, "m": dist, "major": is_major})
            if is_major:
                major += dist
            lengths[label] = lengths.get(label, 0.0) + dist
    share = round(major / total, 2) if total > 0 else None
    top = [n for n, _ in sorted(lengths.items(), key=lambda kv: -kv[1])[:2]]
    roads = [{"name": s["name"], "km": round(s["m"] / 1000.0, 1), "major": s["major"]}
             for s in segments if s["m"] >= 300][:8]
    return share, top, roads


def _osrm_routes(origin, destination):
    coords = f"{origin['lng']},{origin['lat']};{destination['lng']},{destination['lat']}"
    url = f"https://router.project-osrm.org/route/v1/driving/{coords}"
    params = {"overview": "full", "geometries": "geojson", "alternatives": "true", "steps": "true"}
    resp = requests.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != "Ok":
        raise RuntimeError(f"OSRM error: {data.get('code')}")
    routes = []
    for route in data.get("routes", []):
        coords_list = (route.get("geometry") or {}).get("coordinates", [])
        points = [[lat, lng] for lng, lat in coords_list]
        if not points:
            continue
        share, via, roads = _road_profile(route)
        routes.append({
            "provider": "osrm",
            "main_road_share": share,
            "roads": roads,
            "summary": ("via " + ", ".join(via)) if via else "Driving route",
            "distance_km": round(float(route.get("distance", 0)) / 1000.0, 2),
            "duration_min": round(float(route.get("duration", 0)) / 60.0, 1),
            "points": points,
        })
    return routes


def _straight_line_route(origin, destination):
    distance = haversine_km(origin["lat"], origin["lng"], destination["lat"], destination["lng"])
    return [{
        "provider": "estimate",
        "summary": "Straight-line estimate (routing service unavailable)",
        "distance_km": round(distance, 2),
        "duration_min": round(distance / 30.0 * 60.0, 1),  # assume 30 km/h city speed
        "points": [[origin["lat"], origin["lng"]], [destination["lat"], destination["lng"]]],
    }]


# ---------------------------------------------------------------------------
# Exposure model
# ---------------------------------------------------------------------------

def _latest_station_aqi():
    stations = []
    for loc in Location.query.filter_by(active=True).all():
        latest = (AqiReading.query.filter_by(location_id=loc.id)
                  .order_by(AqiReading.recorded_at.desc()).first())
        if latest:
            stations.append({"name": loc.name, "lat": loc.latitude, "lng": loc.longitude,
                             "aqi": float(latest.aqi), "recorded_at": latest.recorded_at})
    return stations


def _exposure_for_points(points, stations):
    if not stations:
        return None, None
    samples = sample_route(points)
    if not samples:
        return None, None
    values = []
    for lat, lng in samples:
        dists = [(haversine_km(lat, lng, s["lat"], s["lng"]), s["aqi"]) for s in stations]
        dists.sort(key=lambda x: x[0])
        if dists[0][0] > 60 or len(dists) == 1:
            values.append(dists[0][1] if dists[0][0] <= 60 else dists[0][1] * 0.85)
            continue
        num, den = 0.0, 0.0
        for d, aqi in dists:
            w = 1.0 / (d * d + 0.5)
            num += w * aqi
            den += w
        values.append(num / den)
    avg = sum(values) / len(values)
    peak = max(values)
    return round(avg, 1), round(peak, 1)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _overlap_ratio(a_points, b_points, tol_km=0.15):
    """Fraction of route B's sampled points lying within tol_km of route A's line."""
    a_dense = sample_route(a_points, max_points=400, min_spacing_km=0.05)
    b_samples = sample_route(b_points, max_points=40, min_spacing_km=0.2)
    if not a_dense or not b_samples:
        return 0.0
    close = sum(1 for lat, lng in b_samples
                if min(haversine_km(lat, lng, p[0], p[1]) for p in a_dense) <= tol_km)
    return close / len(b_samples)


def _distinct_routes(routes):
    kept = []
    for r in routes:
        dup = False
        for k in kept:
            similar_len = abs(r["distance_km"] - k["distance_km"]) / max(k["distance_km"], 0.1) < 0.04
            if similar_len and _overlap_ratio(k["points"], r["points"]) >= 0.92:
                dup = True
                break
        if not dup:
            kept.append(r)
    return kept


def _areas_along(points, stations):
    """Ordered list of monitoring areas a route passes closest to (within 5 km)."""
    seen, areas = set(), []
    for lat, lng in sample_route(points):
        nearest = min(stations, key=lambda s: haversine_km(lat, lng, s["lat"], s["lng"]), default=None)
        if not nearest or haversine_km(lat, lng, nearest["lat"], nearest["lng"]) > 5:
            continue
        if nearest["name"] in seen:
            continue
        seen.add(nearest["name"])
        band = band_for(nearest["aqi"])
        areas.append({"name": nearest["name"], "aqi": round(nearest["aqi"]),
                      "category": band["category"], "color": band["color"]})
    return areas


def _verdict(routes, best, origin_name, destination_name):
    trip = f"{origin_name or 'your start'} to {destination_name or 'your destination'}"
    if best["avg_exposure_aqi"] is None:
        return f"{best['label']} is the quickest route from {trip}. Air data is not available yet, so exposure could not be compared."
    if len(routes) == 1:
        return (f"Only one distinct road route exists from {trip} (alternatives follow the same road). Average air quality on it is AQI "
                f"{round(best['avg_exposure_aqi'])} ({best['exposure_category']}).")
    others = [r for r in routes if r["id"] != best["id"] and r["avg_exposure_aqi"] is not None]
    fastest = min(routes, key=lambda r: r["duration_min"])
    extra_min = round(best["duration_min"] - fastest["duration_min"], 1)
    worst = max(others, key=lambda r: r["avg_exposure_aqi"], default=None)
    if worst is None or worst["avg_exposure_aqi"] <= 0:
        return f"Take {best['label']}: the cleanest option from {trip}."
    cleaner = round((worst["avg_exposure_aqi"] - best["avg_exposure_aqi"]) / worst["avg_exposure_aqi"] * 100)
    bs, ws = best.get("main_road_share_pct"), worst.get("main_road_share_pct")
    roads = (f" It uses {ws - bs}% less main road." if bs is not None and ws is not None and ws - bs >= 10 else "")
    if cleaner < 2:
        text = (f"All routes from {trip} have almost the same air quality (about AQI "
                f"{round(best['avg_exposure_aqi'])}). Take {best['label']}, the quickest of the cleanest.")
    elif best["id"] == fastest["id"]:
        text = f"Take {best['label']}: about {cleaner}% less pollution exposure and also the quickest.{roads}"
    else:
        text = f"Take {best['label']}: about {cleaner}% less pollution exposure for {max(extra_min, 0)} min more travel time.{roads}"
    return text


def calculate_green_routes(origin, destination, origin_name=None, destination_name=None, user_id=None):
    """origin/destination: dicts with lat, lng. Returns routes with exposure and recommendation."""
    if origin["lat"] == destination["lat"] and origin["lng"] == destination["lng"]:
        raise ValueError("Origin and destination are the same point.")

    google_key = current_app.config.get("GOOGLE_MAPS_API_KEY", "")
    routes, provider = [], None
    provider_errors = []

    if google_key:
        try:
            routes = _google_routes(origin, destination, google_key)
            provider = "google"
        except Exception as exc:
            logger.warning("Google Directions failed, falling back to OSRM: %s", exc)
            provider_errors.append(f"Google Directions: {exc}")

    if not routes:
        try:
            routes = _osrm_routes(origin, destination)
            provider = "osrm"
        except Exception as exc:
            logger.warning("OSRM failed: %s", exc)
            provider_errors.append(f"OSRM: {exc}")

    if not routes:
        routes = _straight_line_route(origin, destination)
        provider = "estimate"

    routes = _distinct_routes(routes)
    stations = _latest_station_aqi()
    enriched = []
    for idx, route in enumerate(routes[:4]):
        avg_exposure, peak_exposure = _exposure_for_points(route["points"], stations)
        share = route.get("main_road_share")
        if avg_exposure is not None and share is not None:
            # Busy main roads carry more traffic emissions than the station average shows.
            uplift = 1.0 + TRAFFIC_UPLIFT * share
            avg_exposure = round(avg_exposure * uplift, 1)
            peak_exposure = round(peak_exposure * uplift, 1)
        dose = None
        if avg_exposure is not None:
            dose = round(avg_exposure * route["duration_min"], 1)
        enriched.append({
            "id": idx,
            "label": f"Route {chr(65 + idx)}",
            "provider": route["provider"],
            "summary": route["summary"],
            "distance_km": route["distance_km"],
            "duration_min": route["duration_min"],
            "avg_exposure_aqi": avg_exposure,
            "max_exposure_aqi": peak_exposure,
            "exposure_category": band_for(avg_exposure)["category"] if avg_exposure is not None else "Unknown",
            "dose": dose,
            "main_road_share_pct": round(share * 100) if share is not None else None,
            "areas": _areas_along(route["points"], stations),
            "roads": route.get("roads", []),
            "polyline": route["points"],
        })

    # Recommend the route with the lowest average exposure
    scored = [r for r in enriched if r["avg_exposure_aqi"] is not None]
    if scored:
        lowest = min(r["avg_exposure_aqi"] for r in scored)
        near = [r for r in scored if r["avg_exposure_aqi"] <= lowest * 1.02]
        near.sort(key=lambda r: (r["dose"] if r["dose"] is not None else r["duration_min"], r["duration_min"]))
        scored = near + [r for r in sorted(scored, key=lambda r: r["avg_exposure_aqi"]) if r not in near]
    else:
        scored = sorted(enriched, key=lambda r: r["duration_min"])
    best = scored[0]
    worst_exposure = max([r["avg_exposure_aqi"] for r in scored if r["avg_exposure_aqi"] is not None], default=None)

    for r in enriched:
        r["recommended"] = (r["id"] == best["id"])
        if r["recommended"]:
            r["tag"] = "Greenest route"
        elif r["provider"] == "estimate":
            r["tag"] = "Estimate"
        else:
            r["tag"] = "Alternative"
        if r["avg_exposure_aqi"] is not None and worst_exposure and worst_exposure > 0 and not r["recommended"]:
            r["extra_exposure_pct"] = round((r["avg_exposure_aqi"] - best["avg_exposure_aqi"]) / max(best["avg_exposure_aqi"], 1) * 100, 1)
        else:
            r["extra_exposure_pct"] = 0

    # Persist query summary
    try:
        db.session.add(RouteQuery(
            user_id=user_id, origin_name=origin_name, destination_name=destination_name,
            recommended_exposure=best.get("avg_exposure_aqi"), routes_count=len(enriched),
            provider=provider,
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()

    return {
        "provider": provider,
        "recommended_id": best["id"],
        "verdict": _verdict(enriched, best, origin_name, destination_name),
        "routes": enriched,
        "stations_used": len(stations),
        "notes": provider_errors + ([] if stations else ["No AQI readings available yet, so exposure cannot be estimated."]),
        "disclaimer": ("Exposure is estimated from nearby monitoring areas, plus up to "
                       f"{round(TRAFFIC_UPLIFT * 100)}% extra for the share of the route on busy main roads. "
                       "It is not a measured in-vehicle reading."),
    }
