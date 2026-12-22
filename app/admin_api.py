"""Admin JSON API: locations, users, settings, models, alerts, system status."""
from __future__ import annotations

import re
from datetime import timedelta

from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user

from .extensions import db
from .services import alerts as alert_service
from .models import (Alert, AqiReading, Forecast, Location, ModelRegistry,
                     RouteQuery, SystemSetting, User, utcnow)
from .security import admin_required
from .services import collector
from .services.settings import all_settings, get_int_setting, set_setting
from .services.ml import registry as ml_registry
from .security import api_login_required  # noqa: F401  (kept for clarity)

admin_bp = Blueprint("admin_api", __name__)


def _latest_reading(location_id):
    return (AqiReading.query.filter_by(location_id=location_id)
            .order_by(AqiReading.recorded_at.desc()).first())


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------

@admin_bp.get("/overview")
@admin_required
def overview():
    now = utcnow()
    today_start = now - timedelta(hours=24)
    locations = Location.query.order_by(Location.id.asc()).all()
    loc_payload = []
    for loc in locations:
        latest = _latest_reading(loc.id)
        loc_payload.append({
            **loc.to_dict(),
            "latest_aqi": round(latest.aqi, 1) if latest else None,
            "latest_category": latest.category if latest else None,
            "latest_at": latest.recorded_at.isoformat() + "Z" if latest else None,
            "latest_source": latest.source if latest else None,
            "readings": AqiReading.query.filter_by(location_id=loc.id).count(),
        })

    config = current_app.config
    from .services import scheduler as sched

    jobs = []
    try:
        if sched.scheduler.running:
            for job in sched.scheduler.get_jobs():
                jobs.append({"id": job.id, "next_run": job.next_run_time.isoformat() if job.next_run_time else None})
    except Exception:
        pass

    recent_alerts = (Alert.query.order_by(Alert.created_at.desc()).limit(15).all())
    overview = {
        "stats": {
            "users": User.query.count(),
            "admins": User.query.filter_by(role="admin").count(),
            "active_users": User.query.filter_by(is_active=True).count(),
            "locations": len(locations),
            "active_locations": sum(1 for l in locations if l.active),
            "readings": AqiReading.query.count(),
            "readings_24h": AqiReading.query.filter(AqiReading.recorded_at >= today_start).count(),
            "forecasts": Forecast.query.count(),
            "alerts": Alert.query.count(),
            "route_queries": RouteQuery.query.count(),
        },
        "locations": loc_payload,
        "recent_alerts": [a.to_dict() for a in recent_alerts],
        "system": {
            "openweather_configured": bool(config.get("OPENWEATHER_API_KEY")),
            "open_meteo_enabled": bool(config.get("ALLOW_OPEN_METEO")),
            "live_provider": ("openweather" if config.get("OPENWEATHER_API_KEY")
                              else ("open-meteo" if config.get("ALLOW_OPEN_METEO") else "demo")),
            "google_maps_configured": bool(config.get("GOOGLE_MAPS_API_KEY")),
            "firebase_configured": bool(config.get("FIREBASE_CREDENTIALS_PATH") and config.get("FIREBASE_PROJECT_ID")),
            "smtp_configured": alert_service.smtp_configured(config),
        "sms_configured": __import__("app.services.alerts", fromlist=["x"]).sms_configured(config),
            "allow_demo_data": bool(config.get("ALLOW_DEMO_DATA")),
            "scheduler_running": bool(sched.scheduler.running),
            "scheduler_jobs": jobs,
            "database": _safe_database_name(config.get("SQLALCHEMY_DATABASE_URI", "")),
            "server_time": now.isoformat() + "Z",
        },
        "settings": all_settings(),
    }
    return jsonify(overview)


def _safe_database_name(uri):
    if uri.startswith("sqlite"):
        return "SQLite (local file)"
    if "mysql" in uri:
        return "MySQL"
    return "External database"


# ---------------------------------------------------------------------------
# Locations
# ---------------------------------------------------------------------------

COIMBATORE_AREAS = [
    ("Race Course", 11.0003, 76.9779), ("Town Hall", 10.9945, 76.9628), ("Ramanathapuram", 10.9990, 76.9930),
    ("Ondipudur", 10.9980, 77.0330), ("Sitra", 11.0230, 77.0280), ("Hopes College", 11.0237, 77.0033),
    ("Avarampalayam", 11.0500, 77.0100), ("Vilankurichi", 11.0700, 77.0300), ("Kalapatti", 11.0870, 77.0330),
    ("Neelambur", 11.0330, 77.0900), ("Chinniyampalayam", 11.0140, 77.0420), ("Kuniyamuthur", 10.9560, 76.9640),
    ("Kovaipudur", 10.9425, 76.9370), ("Perur", 10.9760, 76.9150), ("Madukkarai", 10.9120, 76.9600),
    ("Vellalore", 10.9500, 77.0300), ("Tatabad", 11.0230, 76.9490), ("Edayarpalayam", 11.0270, 76.9360),
    ("Sulur", 11.0260, 77.1290), ("Coimbatore Airport", 11.0300, 77.0430), ("Kinathukadavu", 10.8190, 77.0190),
    ("Annur", 11.2300, 77.1070), ("Karamadai", 11.2400, 76.9600), ("Mettupalayam", 11.2990, 76.9390),
]


def _prime_location(loc, days=90):
    """Collect a first live reading and the recent history so a new area shows data at once."""
    from .services.backfill import backfill_location
    from .services.collector import collect_location
    out = {"reading": False, "history": 0}
    try:
        res = collect_location(loc, current_app._get_current_object(), force=True)
        out["reading"] = not res.get("skipped")
    except Exception as exc:
        current_app.logger.warning("First reading failed for %s: %s", loc.name, exc)
        db.session.rollback()
    try:
        res = backfill_location(loc, days=days, force=False)
        out["history"] = int(res.get("inserted", 0)) if isinstance(res, dict) else int(res or 0)
    except Exception as exc:
        current_app.logger.warning("History backfill failed for %s: %s", loc.name, exc)
        db.session.rollback()
    return out


@admin_bp.post("/locations/presets")
@admin_required
def add_coimbatore_areas():
    """Add the curated list of Coimbatore areas that are not in the database yet."""
    existing = {n.lower() for (n,) in db.session.query(Location.name).all()}
    added = []
    for name, lat, lon in COIMBATORE_AREAS:
        if name.lower() in existing:
            continue
        loc = Location(name=name, district="Coimbatore", latitude=lat, longitude=lon, active=True)
        db.session.add(loc)
        added.append(loc)
    db.session.commit()
    for loc in added:
        _prime_location(loc)
    if added:
        try:
            ml_registry.generate_forecasts()
        except Exception:
            current_app.logger.exception("Forecast generation after adding areas failed")
    return jsonify(message=(f"Added {len(added)} Coimbatore areas with live data and forecasts."
                            if added else "All Coimbatore areas are already added."),
                   added=[l.name for l in added])


@admin_bp.post("/locations")
@admin_required
def create_location():
    data = request.get_json(silent=True) or {}
    errors = []
    name = str(data.get("name") or "").strip()
    district = str(data.get("district") or "Coimbatore").strip() or "Coimbatore"
    if len(name) < 2 or len(name) > 120:
        errors.append("Location name must have 2 to 120 characters.")
    elif Location.query.filter(db.func.lower(Location.name) == name.lower()).first():
        errors.append("A location with this name already exists.")
    try:
        latitude = float(data.get("latitude"))
        longitude = float(data.get("longitude"))
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ValueError
    except (TypeError, ValueError):
        errors.append("Latitude (-90 to 90) and longitude (-180 to 180) are required.")
    if errors:
        return jsonify(error=" ".join(errors), errors=errors), 400

    loc = Location(name=name, district=district[:120], latitude=latitude, longitude=longitude,
                   active=bool(data.get("active", True)))
    db.session.add(loc)
    db.session.commit()
    primed = _prime_location(loc) if loc.active else {"reading": False, "history": 0}
    if loc.active and primed["reading"]:
        try:
            ml_registry.generate_forecasts()
        except Exception:
            current_app.logger.exception("Forecast generation for new location failed")
    msg = ("Location added with live AQI data and 7-day forecast." if primed["reading"]
           else "Location added. Live data will appear on the next collection.")
    return jsonify({"location": loc.to_dict(), "message": msg, "primed": primed}), 201


@admin_bp.put("/locations/<int:location_id>")
@admin_required
def update_location(location_id):
    loc = db.session.get(Location, location_id)
    if not loc:
        return jsonify(error="Location not found."), 404
    data = request.get_json(silent=True) or {}
    errors = []
    if "name" in data:
        name = str(data.get("name") or "").strip()
        duplicate = Location.query.filter(db.func.lower(Location.name) == name.lower(),
                                          Location.id != loc.id).first()
        if len(name) < 2 or len(name) > 120:
            errors.append("Location name must have 2 to 120 characters.")
        elif duplicate:
            errors.append("A location with this name already exists.")
        else:
            loc.name = name
    if "district" in data:
        loc.district = (str(data.get("district") or "Coimbatore").strip() or "Coimbatore")[:120]
    for field, low, high in (("latitude", -90, 90), ("longitude", -180, 180)):
        if field in data:
            try:
                value = float(data.get(field))
                if not (low <= value <= high):
                    raise ValueError
                setattr(loc, field, value)
            except (TypeError, ValueError):
                errors.append(f"{field.capitalize()} is not valid.")
    if "active" in data:
        loc.active = bool(data.get("active"))
    if errors:
        db.session.rollback()
        return jsonify(error=" ".join(errors), errors=errors), 400
    db.session.commit()
    return jsonify({"location": loc.to_dict(), "message": "Location updated."})


@admin_bp.delete("/locations/<int:location_id>")
@admin_required
def delete_location(location_id):
    loc = db.session.get(Location, location_id)
    if not loc:
        return jsonify(error="Location not found."), 404
    has_data = (AqiReading.query.filter_by(location_id=loc.id).first() is not None or
                Forecast.query.filter_by(location_id=loc.id).first() is not None)
    if has_data:
        loc.active = False
        db.session.commit()
        return jsonify({"location": loc.to_dict(),
                        "message": "Location has stored history, so it was deactivated instead of deleted."})
    User.query.filter_by(default_location_id=loc.id).update({"default_location_id": None})
    db.session.delete(loc)
    db.session.commit()
    return jsonify({"message": "Location deleted."})


@admin_bp.get("/locations/lookup")
@admin_required
def lookup_location():
    query = (request.args.get("q") or "").strip()
    if len(query) < 2:
        return jsonify(error="Type at least 2 characters to search."), 400
    api_key = current_app.config.get("OPENWEATHER_API_KEY", "")
    results, source, failures = [], None, []
    if api_key:
        try:
            from .services.openweather import geocode
            if "coimbatore" not in query.lower():
                results = geocode(query + ",Coimbatore,IN", api_key)
            if not results:
                results = geocode(query, api_key)
            source = "openweather" if results else None
        except Exception as exc:
            failures.append(str(exc))
    if not results and current_app.config.get("ALLOW_OPEN_METEO", True):
        try:
            from .services import open_meteo
            results = []
            if "coimbatore" not in query.lower():
                results = [r for r in open_meteo.geocode(query + " Coimbatore", limit=5)
                           if (r.get("state") or "") == "Tamil Nadu"]
            if not results:
                results = open_meteo.geocode(query)
            source = "open-meteo" if results else None
        except Exception as exc:
            failures.append(f"Open-Meteo search failed: {exc}")
    if not results and failures:
        return jsonify(error=failures[0]), 502
    return jsonify({"results": results, "source": source})


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

@admin_bp.get("/users")
@admin_required
def list_users():
    query = (request.args.get("q") or "").strip().lower()
    users = User.query.order_by(User.created_at.desc()).all()
    if query:
        users = [u for u in users if query in u.name.lower() or query in u.email.lower()]
    items = []
    for u in users:
        item = u.to_dict(private=True)
        item["default_location_name"] = u.default_location.name if u.default_location else None
        item["last_login_at"] = u.last_login_at.isoformat() + "Z" if u.last_login_at else None
        items.append(item)
    return jsonify({"users": items, "count": len(items)})


@admin_bp.put("/users/<int:user_id>")
@admin_required
def update_user(user_id):
    user = db.session.get(User, user_id)
    if not user:
        return jsonify(error="User not found."), 404
    data = request.get_json(silent=True) or {}

    if "role" in data:
        role = data.get("role")
        if role not in ("user", "admin"):
            return jsonify(error="Role must be 'user' or 'admin'."), 400
        if user.id == current_user.id and role != "admin":
            return jsonify(error="You cannot remove your own admin role."), 400
        if user.role == "admin" and role == "user" and User.query.filter_by(role="admin").count() <= 1:
            return jsonify(error="At least one admin account is required."), 400
        user.role = role

    if "is_active" in data:
        active = bool(data.get("is_active"))
        if user.id == current_user.id and not active:
            return jsonify(error="You cannot deactivate your own account."), 400
        if user.role == "admin" and not active and User.query.filter_by(role="admin", is_active=True).count() <= 1:
            return jsonify(error="At least one active admin account is required."), 400
        user.is_active = active

    db.session.commit()
    return jsonify({"user": user.to_dict(private=True), "message": "User updated."})


@admin_bp.delete("/users/<int:user_id>")
@admin_required
def delete_user(user_id):
    user = db.session.get(User, user_id)
    if not user:
        return jsonify(error="User not found."), 404
    if user.id == current_user.id:
        return jsonify(error="You cannot delete your own account."), 400
    if user.role == "admin" and User.query.filter_by(role="admin").count() <= 1:
        return jsonify(error="At least one admin account is required."), 400
    Alert.query.filter_by(user_id=user.id).delete()
    RouteQuery.query.filter_by(user_id=user.id).delete()
    db.session.delete(user)
    db.session.commit()
    return jsonify({"message": "User deleted."})


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@admin_bp.get("/settings")
@admin_required
def get_settings():
    return jsonify(settings=all_settings())


@admin_bp.put("/settings")
@admin_required
def update_settings():
    data = request.get_json(silent=True) or {}
    errors = []
    changes = {}

    if "default_alert_threshold" in data:
        try:
            value = int(data["default_alert_threshold"])
            if not (0 <= value <= 500):
                raise ValueError
            changes["default_alert_threshold"] = value
        except (TypeError, ValueError):
            errors.append("Default alert threshold must be between 0 and 500.")
    if "collection_interval_minutes" in data:
        try:
            value = int(data["collection_interval_minutes"])
            if not (1 <= value <= 1440):
                raise ValueError
            changes["collection_interval_minutes"] = value
        except (TypeError, ValueError):
            errors.append("Collection interval must be between 1 and 1440 minutes.")
    if "retrain_hour" in data:
        try:
            value = int(data["retrain_hour"])
            if not (0 <= value <= 23):
                raise ValueError
            changes["retrain_hour"] = value
        except (TypeError, ValueError):
            errors.append("Retrain hour must be between 0 and 23.")
    if errors:
        return jsonify(error=" ".join(errors), errors=errors), 400

    for key, value in changes.items():
        set_setting(key, value)

    if "default_alert_threshold" in changes and data.get("apply_threshold_to_all"):
        User.query.update({"alert_threshold": changes["default_alert_threshold"]})

    # Live-reschedule the background jobs
    from .services import scheduler as sched
    try:
        if sched.scheduler.running:
            if "collection_interval_minutes" in changes:
                current_app.config["COLLECT_INTERVAL_MINUTES"] = changes["collection_interval_minutes"]
                sched.scheduler.reschedule_job("collect_aqi", trigger="interval",
                                               minutes=changes["collection_interval_minutes"])
            if "retrain_hour" in changes:
                current_app.config["RETRAIN_HOUR"] = changes["retrain_hour"]
                sched.scheduler.reschedule_job("retrain_models", trigger="cron",
                                               hour=changes["retrain_hour"], minute=0)
    except Exception:
        current_app.logger.exception("Could not reschedule jobs")

    db.session.commit()
    return jsonify({"settings": all_settings(), "message": "Settings saved."})


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

@admin_bp.get("/models")
@admin_required
def models_info():
    rows = ModelRegistry.query.order_by(ModelRegistry.trained_at.desc()).limit(20).all()
    active = {}
    for mtype in ("forecast", "risk"):
        bundle, row = ml_registry.load_artifact(mtype)
        if row:
            details = {"registry": row.to_dict()}
            if bundle:
                details["feature_importances"] = bundle.get("feature_importances")
                if mtype == "risk":
                    details["tree_rules_preview"] = bundle.get("tree_rules", "")[:2500]
                else:
                    details["real_days"] = bundle.get("real_days")
            active[mtype] = details
    return jsonify({
        "history": [r.to_dict() for r in rows],
        "active": active,
        "min_real_train_days": current_app.config.get("MIN_REAL_TRAIN_DAYS"),
        "forecast_days": current_app.config.get("FORECAST_DAYS"),
    })


@admin_bp.post("/retrain")
@admin_required
def retrain():
    try:
        result = ml_registry.retrain_all()
    except Exception as exc:
        current_app.logger.exception("Manual retrain failed")
        return jsonify(error=f"Retraining failed: {exc}"), 500
    return jsonify({"message": "Models retrained and forecasts regenerated.", **result})


@admin_bp.post("/backfill")
@admin_required
def backfill_history():
    """Download historical daily AQI (Open-Meteo) and optionally retrain models."""
    data = request.get_json(silent=True) or {}
    try:
        days = int(data.get("days", current_app.config.get("BACKFILL_DAYS", 90)))
    except (TypeError, ValueError):
        days = 90
    days = max(7, min(days, 92))
    force = bool(data.get("force", False))
    if not current_app.config.get("ALLOW_OPEN_METEO", True):
        return jsonify(error="Open-Meteo history is disabled (ALLOW_OPEN_METEO=false)."), 400
    try:
        from .services.backfill import backfill_all
        result = backfill_all(current_app, days=days, force=force)
    except Exception as exc:
        current_app.logger.exception("History backfill failed")
        return jsonify(error=f"History backfill failed: {exc}"), 500

    retrained = None
    if result.get("inserted", 0) > 0 and data.get("retrain", True):
        try:
            retrained = ml_registry.retrain_all()
        except Exception as exc:
            current_app.logger.exception("Retrain after backfill failed")
            return jsonify({"message": f"Backfill added {result['inserted']} daily records, but retraining failed: {exc}",
                            "backfill": result, "retrained": False}), 500
    message = f"Backfill finished: {result['inserted']} daily records added for {result['locations']} locations."
    return jsonify({
        "message": message, "backfill": result, "retrained": bool(retrained),
        "models": {"risk": retrained["risk"], "forecast": retrained["forecast"]} if retrained else None,
    })


@admin_bp.post("/collect")
@admin_required
def manual_collect():
    data = request.get_json(silent=True) or {}
    force = bool(data.get("force", True))
    try:
        result = collector.collect_all(current_app, run_alerts=True,
                                       refresh_forecasts=True, force=force)
    except Exception as exc:
        current_app.logger.exception("Manual collection failed")
        return jsonify(error=f"Collection failed: {exc}"), 500
    return jsonify({"message": "Collection run finished.", **result})


@admin_bp.get("/alerts")
@admin_required
def admin_alerts():
    try:
        limit = max(1, min(int(request.args.get("limit", 50)), 200))
    except (TypeError, ValueError):
        limit = 50
    alerts = Alert.query.order_by(Alert.created_at.desc()).limit(limit).all()
    items = []
    for a in alerts:
        item = a.to_dict()
        item["user_name"] = a.user.name if a.user else None
        item["user_email"] = a.user.email if a.user else None
        items.append(item)
    return jsonify({"alerts": items, "count": len(items)})


@admin_bp.post("/alerts/broadcast")
@admin_required
def broadcast_alert():
    from .services import alerts as alert_service
    data = request.get_json(silent=True) or {}
    message = str(data.get("message") or "").strip()[:280]
    try:
        location = db.session.get(Location, int(data.get("location_id")))
    except (TypeError, ValueError):
        location = None
    if not location:
        return jsonify(error="Select a valid location."), 400
    if len(message) < 5:
        return jsonify(error="Write a message of at least 5 characters."), 400
    count = alert_service.broadcast(location, message)
    return jsonify({"message": f"Alert sent to {count} user(s) in {location.name}.", "recipients": count})


@admin_bp.get("/system")
@admin_required
def system_status():
    config = current_app.config
    from .services import scheduler as sched
    jobs = []
    if sched.scheduler.running:
        for job in sched.scheduler.get_jobs():
            jobs.append({"id": job.id, "next_run": job.next_run_time.isoformat() if job.next_run_time else None})
    return jsonify({
        "openweather_configured": bool(config.get("OPENWEATHER_API_KEY")),
        "open_meteo_enabled": bool(config.get("ALLOW_OPEN_METEO")),
        "google_maps_configured": bool(config.get("GOOGLE_MAPS_API_KEY")),
        "firebase_configured": bool(config.get("FIREBASE_CREDENTIALS_PATH") and config.get("FIREBASE_PROJECT_ID")),
        "smtp_configured": alert_service.smtp_configured(config),
        "allow_demo_data": bool(config.get("ALLOW_DEMO_DATA")),
        "scheduler_running": bool(sched.scheduler.running),
        "jobs": jobs,
    })


# ---------------------------------------------------------------------------
# Email (SMTP) configuration
# ---------------------------------------------------------------------------

@admin_bp.get("/smtp")
@admin_required
def get_smtp():
    from .services.settings import smtp_public
    return jsonify(smtp=smtp_public(current_app.config))


@admin_bp.put("/smtp")
@admin_required
def update_smtp():
    from .services.settings import save_smtp, smtp_public
    data = request.get_json(silent=True) or {}
    host = (data.get("host") or "").strip()
    user = (data.get("user") or "").strip()
    from_address = (data.get("from_address") or "").strip() or user
    try:
        port = int(data.get("port") or 587)
        if not (1 <= port <= 65535):
            raise ValueError
    except (TypeError, ValueError):
        return jsonify(error="Port must be a number between 1 and 65535."), 400
    if host and ("/" in host or " " in host or len(host) > 255):
        return jsonify(error="Enter only the server name, for example smtp.gmail.com."), 400
    if host and not user:
        return jsonify(error="Enter the email account (username) used to send mail."), 400
    password = data.get("password")
    password = None if (password is None or password == "") else str(password).replace(" ", "")
    save_smtp(host, port, user, password, from_address, bool(data.get("tls", True)))
    return jsonify(message="Email settings saved." if host else "Email sending turned off.",
                   smtp=smtp_public(current_app.config))


@admin_bp.post("/smtp/test")
@admin_required
def test_smtp():
    data = request.get_json(silent=True) or {}
    to = (data.get("to") or current_user.email or "").strip()
    if "@" not in to:
        return jsonify(error="Enter a valid email address to send the test to."), 400
    ok, error = alert_service.send_email_detailed(
        current_app.config, to, "AirGuard test email",
        "This is a test email from AirGuard. Email alerts and password reset are working.",
        alert_service.email_html("AirGuard", "Test email", "#0f766e",
                                 paragraphs=["Email alerts, daily status and password reset will be sent from this account."]))
    if not ok:
        return jsonify(error=error), 400
    return jsonify(message=f"Test email sent to {to}. Check the inbox (and spam folder).")
