"""Public and signed-in user JSON API."""
from __future__ import annotations

import math
from datetime import timedelta

from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user

from .extensions import db
from .models import Alert, AqiReading, Forecast, Location, ModelRegistry, User, utcnow
from .security import api_login_required
from .services import routing
from .services.aqi import band_for, compute_cpcb_aqi
from .services.ml import registry as ml_registry
from .services.ml import risk as risk_ml

api_bp = Blueprint("api", __name__)


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------

def serialize_reading(reading, include_band=True):
    if reading is None:
        return None
    data = reading.to_dict()
    if include_band:
        data["band"] = band_for(reading.aqi)
        _aqi, sub = compute_cpcb_aqi({
            "pm25": reading.pm25, "pm10": reading.pm10, "co": reading.co,
            "no2": reading.no2, "so2": reading.so2, "o3": reading.o3,
        })
        data["sub_indices"] = sub
    return data


def latest_reading(location_id):
    return (AqiReading.query.filter_by(location_id=location_id)
            .order_by(AqiReading.recorded_at.desc()).first())


def _resolve_location(location_id=None):
    if location_id is not None:
        try:
            loc = db.session.get(Location, int(location_id))
        except (TypeError, ValueError):
            return None
        if loc and loc.active:
            return loc
        return None
    if current_user.is_authenticated and current_user.default_location_id:
        loc = db.session.get(Location, current_user.default_location_id)
        if loc and loc.active:
            return loc
    return Location.query.filter_by(active=True).order_by(Location.id.asc()).first()


def _risk_for_current_user(aqi):
    bundle = ml_registry.risk_bundle()
    age = current_user.age if current_user.age is not None else 30
    result = risk_ml.predict_risk(
        bundle, aqi, age=age, asthma=current_user.asthma,
        respiratory=current_user.respiratory, heart_disease=current_user.heart_disease,
        pregnancy=current_user.pregnancy,
    )
    result["profile_complete"] = current_user.age is not None
    return result


# ---------------------------------------------------------------------------
# Locations / readings / forecasts
# ---------------------------------------------------------------------------

@api_bp.get("/locations")
def list_locations():
    locations = Location.query.filter_by(active=True).order_by(Location.id.asc()).all()
    items = []
    for loc in locations:
        reading = latest_reading(loc.id)
        items.append({
            **loc.to_dict(),
            "latest": serialize_reading(reading) if reading else None,
        })
    return jsonify({"locations": items, "count": len(items)})


@api_bp.get("/locations/<int:location_id>")
def get_location(location_id):
    loc = _resolve_location(location_id)
    if not loc:
        return jsonify(error="Location not found."), 404
    reading = latest_reading(loc.id)
    return jsonify({"location": loc.to_dict(),
                    "current": serialize_reading(reading) if reading else None})


@api_bp.get("/locations/<int:location_id>/history")
def location_history(location_id):
    loc = _resolve_location(location_id)
    if not loc:
        return jsonify(error="Location not found."), 404
    try:
        hours = int(request.args.get("hours", 24))
    except (TypeError, ValueError):
        hours = 24
    hours = max(1, min(hours, 24 * 60))
    since = utcnow() - timedelta(hours=hours)
    rows = (AqiReading.query
            .filter(AqiReading.location_id == loc.id, AqiReading.recorded_at >= since)
            .order_by(AqiReading.recorded_at.asc()).all())
    if len(rows) > 400:
        step = math.ceil(len(rows) / 400)
        rows = rows[::step] + ([rows[-1]] if rows[-1] not in rows[::step] else [])
    readings = [{
        "recorded_at": r.recorded_at.isoformat() + "Z",
        "aqi": round(r.aqi, 1),
        "category": r.category,
        "pm25": r.pm25, "pm10": r.pm10, "co": r.co,
        "no2": r.no2, "so2": r.so2, "o3": r.o3,
        "temperature": r.temperature, "humidity": r.humidity, "wind_speed": r.wind_speed,
    } for r in rows]
    return jsonify({"location": loc.to_dict(), "hours": hours, "readings": readings,
                    "count": len(readings)})


@api_bp.get("/locations/<int:location_id>/weather")
def location_weather(location_id):
    """Live weather (current + daily forecast) for a monitored location."""
    loc = _resolve_location(location_id)
    if not loc:
        return jsonify(error="Location not found."), 404
    from .services import weather as weather_service

    bundle = weather_service.weather_for_location(loc, current_app.config)
    reading = latest_reading(loc.id)
    # Offline fallback: reuse the weather stored with the latest AQI reading.
    if bundle.get("current") is None and reading and reading.temperature is not None:
        bundle = dict(bundle)
        bundle["provider"] = "reading"
        bundle["current"] = {
            "temperature": reading.temperature,
            "feels_like": None,
            "humidity": reading.humidity,
            "pressure": reading.pressure,
            "wind_speed": reading.wind_speed,
            "wind_direction": None,
            "cloud_cover": None,
            "precipitation": None,
            "weather_code": None,
            "condition": "From latest reading",
            "icon": "partly-day",
            "sky": "partly",
            "is_day": True,
            "sunrise": None,
            "sunset": None,
            "observed_at": (reading.recorded_at.isoformat() + "Z"),
        }
    return jsonify({"location": loc.to_dict(), **bundle})


@api_bp.get("/locations/<int:location_id>/forecast")
def location_forecast(location_id):
    loc = _resolve_location(location_id)
    if not loc:
        return jsonify(error="Location not found."), 404
    rows = (Forecast.query.filter_by(location_id=loc.id)
            .order_by(Forecast.target_date.asc()).all())
    meta_row = (ModelRegistry.query.filter_by(model_type="forecast", active=True)
                .order_by(ModelRegistry.id.desc()).first())
    generated_at = rows[0].generated_at.isoformat() + "Z" if rows else None
    return jsonify({
        "location": loc.to_dict(),
        "forecast": [r.to_dict() for r in rows],
        "generated_at": generated_at,
        "data_source": rows[0].data_source if rows else (meta_row.data_source if meta_row else None),
        "model": {
            "algorithm": meta_row.algorithm if meta_row else None,
            "version": meta_row.version if meta_row else None,
            "metrics": meta_row.metrics if meta_row else None,
            "data_source": meta_row.data_source if meta_row else None,
        } if meta_row else None,
    })


# ---------------------------------------------------------------------------
# Dashboard aggregate
# ---------------------------------------------------------------------------

@api_bp.get("/dashboard")
@api_login_required
def dashboard_data():
    try:
        location_id = request.args.get("location_id")
        loc = _resolve_location(int(location_id) if location_id else None)
    except (TypeError, ValueError):
        loc = None
    if not loc:
        return jsonify(error="No active location is available. Ask an administrator to add one."), 404

    reading = latest_reading(loc.id)
    forecasts = (Forecast.query.filter_by(location_id=loc.id)
                 .order_by(Forecast.target_date.asc()).all())
    meta_row = (ModelRegistry.query.filter_by(model_type="forecast", active=True)
                .order_by(ModelRegistry.id.desc()).first())
    risk = _risk_for_current_user(reading.aqi) if reading else None

    alerts = (Alert.query.filter_by(user_id=current_user.id)
              .order_by(Alert.created_at.desc()).limit(10).all())
    unread = Alert.query.filter_by(user_id=current_user.id, read_at=None).count()

    api_key = current_app.config.get("OPENWEATHER_API_KEY", "")
    allow_meteo = current_app.config.get("ALLOW_OPEN_METEO", True)
    if reading:
        data_mode = "demo" if reading.source == "demo" else "live"
        data_provider = reading.source
    else:
        data_mode = "live" if (api_key or allow_meteo) else "demo"
        data_provider = "openweather" if api_key else ("open-meteo" if allow_meteo else "demo")

    return jsonify({
        "location": loc.to_dict(),
        "current": serialize_reading(reading) if reading else None,
        "forecast": [f.to_dict() for f in forecasts],
        "forecast_meta": {
            "algorithm": meta_row.algorithm if meta_row else None,
            "version": meta_row.version if meta_row else None,
            "metrics": meta_row.metrics if meta_row else None,
            "data_source": (forecasts[0].data_source if forecasts else
                            (meta_row.data_source if meta_row else None)),
            "generated_at": forecasts[0].generated_at.isoformat() + "Z" if forecasts else None,
        },
        "risk": risk,
        "alerts": [a.to_dict() for a in alerts],
        "unread_alerts": unread,
        "data_mode": data_mode,
        "data_provider": data_provider,
        "openweather_configured": bool(api_key),
        "server_time": utcnow().isoformat() + "Z",
        "user": current_user.to_dict(private=True),
    })


@api_bp.get("/health-risk")
@api_login_required
def health_risk():
    location_id = request.args.get("location_id")
    loc = _resolve_location(int(location_id) if location_id and str(location_id).isdigit() else None)
    if not loc:
        return jsonify(error="Location not found."), 404
    reading = latest_reading(loc.id)
    if not reading:
        return jsonify(error="No AQI reading is available for this location yet."), 404
    risk = _risk_for_current_user(reading.aqi)
    return jsonify({"location": loc.to_dict(), "current": serialize_reading(reading), "risk": risk})


# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------

@api_bp.get("/me")
@api_login_required
def me():
    return jsonify({"user": current_user.to_dict(private=True)})


@api_bp.put("/me/profile")
@api_login_required
def update_profile():
    data = request.get_json(silent=True) or {}
    errors = []

    if "age" in data:
        age = data.get("age")
        if age in (None, ""):
            current_user.age = None
        else:
            try:
                age_int = int(age)
                if not (0 < age_int <= 120):
                    raise ValueError
                current_user.age = age_int
            except (TypeError, ValueError):
                errors.append("Age must be a whole number between 1 and 120.")

    if "gender" in data:
        current_user.gender = (str(data.get("gender") or "").strip()[:20]) or None

    if "phone" in data:
        raw = str(data.get("phone") or "").strip()
        if not raw:
            current_user.phone = None
        else:
            from .services.alerts import normalize_phone
            number = normalize_phone(raw)
            if number:
                current_user.phone = number
            else:
                errors.append("Enter a valid mobile number (10 digits, or +country code).")

    for field in ("asthma", "respiratory", "heart_disease", "pregnancy", "notify_email", "notify_sms"):
        if field in data:
            setattr(current_user, field, bool(data.get(field)))

    if "other_conditions" in data:
        current_user.other_conditions = str(data.get("other_conditions") or "").strip()[:500]

    if "alert_threshold" in data:
        try:
            threshold = int(data.get("alert_threshold"))
            if not (0 <= threshold <= 500):
                raise ValueError
            current_user.alert_threshold = threshold
        except (TypeError, ValueError):
            errors.append("Alert threshold must be a whole number between 0 and 500 (0 disables alerts).")

    if "default_location_id" in data:
        loc_id = data.get("default_location_id")
        if loc_id in (None, ""):
            current_user.default_location_id = None
        else:
            try:
                loc = db.session.get(Location, int(loc_id))
            except (TypeError, ValueError):
                loc = None
            if not loc or not loc.active:
                errors.append("Select a valid location.")
            else:
                current_user.default_location_id = loc.id

    if "name" in data:
        name = str(data.get("name") or "").strip()
        if len(name) < 2 or len(name) > 120:
            errors.append("Name must have 2 to 120 characters.")
        else:
            current_user.name = name

    if errors:
        db.session.rollback()
        return jsonify(error=" ".join(errors), errors=errors), 400

    db.session.commit()
    return jsonify({"user": current_user.to_dict(private=True), "message": "Profile saved."})


@api_bp.post("/me/password")
@api_login_required
def change_password():
    data = request.get_json(silent=True) or {}
    current = data.get("current_password") or ""
    new = data.get("new_password") or ""
    if not current_user.check_password(current):
        return jsonify(error="Current password is not correct."), 400
    if len(new) < 8:
        return jsonify(error="New password must have at least 8 characters."), 400
    current_user.set_password(new)
    db.session.commit()
    return jsonify({"message": "Password updated."})


@api_bp.post("/me/email")
@api_login_required
def change_email():
    """Change the sign-in email (needs the current password)."""
    import re
    data = request.get_json(silent=True) or {}
    new = (data.get("new_email") or "").strip().lower()
    if not current_user.check_password(data.get("current_password") or ""):
        return jsonify(error="Current password is not correct."), 400
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", new) or len(new) > 255:
        return jsonify(error="Enter a valid email address."), 400
    if new == current_user.email:
        return jsonify(error="That is already your email address."), 400
    if User.query.filter(User.email == new).first():
        return jsonify(error="Another account already uses this email."), 400
    old = current_user.email
    current_user.email = new
    db.session.commit()
    try:  # tell the old address (account-takeover safety) and welcome the new one
        from .services import alerts as alert_service
        alert_service._send_email(current_app.config, old, "Your AirGuard email was changed",
                                  f"The sign-in email for your AirGuard account was changed to {new}. "
                                  "If this was not you, contact the administrator.")
        alert_service._send_email(current_app.config, new, "AirGuard email updated",
                                  "This address is now your AirGuard sign-in email. Alerts will be sent here.")
    except Exception:
        current_app.logger.exception("Email-change notice failed")
    return jsonify({"message": "Email updated. Use the new email next time you sign in.",
                    "user": current_user.to_dict(private=True)})


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------

@api_bp.get("/alerts")
@api_login_required
def list_alerts():
    try:
        limit = max(1, min(int(request.args.get("limit", 30)), 100))
    except (TypeError, ValueError):
        limit = 30
    alerts = (Alert.query.filter_by(user_id=current_user.id)
              .order_by(Alert.created_at.desc()).limit(limit).all())
    unread = Alert.query.filter_by(user_id=current_user.id, read_at=None).count()
    return jsonify({"alerts": [a.to_dict() for a in alerts], "unread": unread})


@api_bp.post("/alerts/<int:alert_id>/read")
@api_login_required
def mark_alert_read(alert_id):
    alert = db.session.get(Alert, alert_id)
    if not alert or alert.user_id != current_user.id:
        return jsonify(error="Alert not found."), 404
    if alert.read_at is None:
        alert.read_at = utcnow()
        db.session.commit()
    return jsonify({"alert": alert.to_dict()})


@api_bp.post("/alerts/read-all")
@api_login_required
def mark_all_alerts_read():
    now = utcnow()
    Alert.query.filter_by(user_id=current_user.id, read_at=None).update({"read_at": now})
    db.session.commit()
    return jsonify({"message": "All alerts marked as read.", "unread": 0})


# ---------------------------------------------------------------------------
# Green route
# ---------------------------------------------------------------------------

@api_bp.post("/route")
@api_login_required
def green_route():
    data = request.get_json(silent=True) or {}
    origin, destination = None, None
    origin_name = destination_name = None

    if "origin_location_id" in data or "destination_location_id" in data:
        try:
            o_loc = db.session.get(Location, int(data.get("origin_location_id")))
            d_loc = db.session.get(Location, int(data.get("destination_location_id")))
        except (TypeError, ValueError):
            o_loc = d_loc = None
        if not o_loc or not d_loc:
            return jsonify(error="Select a valid origin and destination."), 400
        if o_loc.id == d_loc.id:
            return jsonify(error="Origin and destination must be different."), 400
        origin = {"lat": o_loc.latitude, "lng": o_loc.longitude}
        destination = {"lat": d_loc.latitude, "lng": d_loc.longitude}
        origin_name, destination_name = o_loc.name, d_loc.name
    elif data.get("origin") and data.get("destination"):
        try:
            o = data["origin"]
            d = data["destination"]
            origin = {"lat": float(o["lat"]), "lng": float(o["lng"])}
            destination = {"lat": float(d["lat"]), "lng": float(d["lng"])}
        except (KeyError, TypeError, ValueError):
            return jsonify(error="Origin and destination need valid latitude and longitude."), 400
        origin_name, destination_name = "Custom origin", "Custom destination"
    else:
        return jsonify(error="Provide origin_location_id and destination_location_id."), 400

    try:
        result = routing.calculate_green_routes(
            origin, destination,
            origin_name=origin_name, destination_name=destination_name,
            user_id=current_user.id,
        )
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception:
        current_app.logger.exception("Green route calculation failed")
        return jsonify(error="Could not calculate routes right now. Try again shortly."), 502
    try:
        best = next((r for r in result["routes"] if r["recommended"]), None)
        if best and best.get("avg_exposure_aqi") is not None:
            risk = _risk_for_current_user(best["avg_exposure_aqi"])
            result["personal"] = {"label": risk["label"], "level": risk["level"], "action": risk["action"],
                                  "summary": risk["summary"], "advice": risk["advice"][:3]}
        if "origin_location_id" in data:
            ends = {}
            for key, loc in (("origin", o_loc), ("destination", d_loc)):
                reading = latest_reading(loc.id)
                band = band_for(reading.aqi) if reading else None
                ends[key] = {"name": loc.name, "aqi": round(reading.aqi) if reading else None,
                             "category": band["category"] if band else "Unknown",
                             "color": band["color"] if band else "#94a3b8"}
            result.update(ends)
    except Exception:
        current_app.logger.exception("Route enrichment failed")
    return jsonify(result)


# ---------------------------------------------------------------------------
# Chat assistant
# ---------------------------------------------------------------------------

_chat_hits = {}


def _chat_rate_ok(key, limit=40, window=60):
    import time
    now = time.time()
    hits = [t for t in _chat_hits.get(key, []) if now - t < window]
    if len(hits) >= limit:
        _chat_hits[key] = hits
        return False
    hits.append(now)
    _chat_hits[key] = hits
    if len(_chat_hits) > 2000:
        _chat_hits.clear()
    return True


@api_bp.post("/chat")
def chat():
    """Bilingual (English / Tamil) assistant for AQI, weather, forecast and health advice."""
    data = request.get_json(silent=True) or {}
    message = str(data.get("message") or "").strip()
    if len(message) > 500:
        return jsonify(error="Message is too long (500 characters max)."), 400
    ip = (request.headers.get("X-Forwarded-For", request.remote_addr or "") or "").split(",")[0].strip()
    if not _chat_rate_ok(ip or "anon"):
        return jsonify(error="Too many messages. Please wait a minute."), 429
    lang = data.get("lang") if data.get("lang") in ("auto", "en", "ta") else "auto"
    try:
        from .services import chatbot
        result = chatbot.answer(message, lang=lang, location_id=data.get("location_id"),
                                user=current_user, config=current_app.config)
    except Exception:
        current_app.logger.exception("Chat assistant failed")
        return jsonify(error="The assistant had a problem. Please try again."), 500
    return jsonify(result)


# ---------------------------------------------------------------------------
# Scheduled collection for serverless hosting (Vercel Cron / GitHub Actions)
# ---------------------------------------------------------------------------

@api_bp.get("/cron/collect")
def cron_collect():
    """Collect live AQI for every location. Protected by CRON_SECRET (Bearer token)."""
    import hmac
    secret = current_app.config.get("CRON_SECRET", "")
    supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not secret or not hmac.compare_digest(supplied, secret):
        return jsonify(error="Unauthorized."), 401
    from .services.collector import collect_all
    result = collect_all(current_app._get_current_object(), run_alerts=True,
                         refresh_forecasts=True, force=request.args.get("force") == "1")
    return jsonify(collected=result.get("collected"), skipped=result.get("skipped"),
                   errors=len(result.get("errors", [])),
                   forecasts_generated=result.get("forecasts_generated"))


@api_bp.get("/cron/digest")
def cron_digest():
    """Morning status email to every user with email notifications on."""
    import hmac
    secret = current_app.config.get("CRON_SECRET", "")
    supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not secret or not hmac.compare_digest(supplied, secret):
        return jsonify(error="Unauthorized."), 401
    from .services.alerts import send_daily_digest
    return jsonify(sent=send_daily_digest())
