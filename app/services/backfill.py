"""Historical daily AQI backfill from Open-Meteo (CAMS model data).

Gives the ML forecast real historical daily records immediately instead of
waiting 60+ days of live collection. Records are stored with
source = "open-meteo-history" and are never mixed with simulated demo data.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

from flask import current_app

from ..extensions import db
from ..models import AqiReading, Location, utcnow
from . import open_meteo

logger = logging.getLogger(__name__)
HISTORY_SOURCE = "open-meteo-history"


def _reading_date_ist(recorded_at_utc_naive):
    """Convert a naive UTC timestamp to its IST calendar date."""
    return (recorded_at_utc_naive + timedelta(hours=5, minutes=30)).date()


def backfill_location(location, days=92, force=False):
    existing_dates = {
        _reading_date_ist(r.recorded_at)
        for r in AqiReading.query.filter(
            AqiReading.location_id == location.id,
            AqiReading.source == HISTORY_SOURCE,
        ).all()
    }
    if not force and len(existing_dates) >= days - 5:
        return {"location": location.name, "inserted": 0, "skipped": True}

    history = open_meteo.fetch_history_daily(location.latitude, location.longitude, days=days)
    now = utcnow()
    inserted = 0
    for row in history:
        try:
            day = date.fromisoformat(row["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if day in existing_dates:
            continue
        # Store at 12:00 IST (06:30 UTC) so it maps to the correct IST date
        recorded_at = datetime.combine(day, time(12, 0)) - timedelta(hours=5, minutes=30)
        if recorded_at >= now:
            continue
        db.session.add(AqiReading(
            location_id=location.id, recorded_at=recorded_at,
            aqi=row["aqi"], category=row["category"], ow_aqi=None,
            pm25=row.get("pm25"), pm10=row.get("pm10"), co=row.get("co"),
            no2=row.get("no2"), so2=row.get("so2"), o3=row.get("o3"),
            temperature=row.get("temperature"), humidity=row.get("humidity"),
            pressure=None, wind_speed=row.get("wind_speed"),
            source=HISTORY_SOURCE,
        ))
        existing_dates.add(day)
        inserted += 1
    if inserted:
        db.session.commit()
    return {"location": location.name, "inserted": inserted, "skipped": False}


def backfill_all(app=None, days=92, force=False):
    locations = Location.query.filter_by(active=True).all()
    total, skipped, errors = 0, 0, []
    for loc in locations:
        try:
            res = backfill_location(loc, days=days, force=force)
            total += res["inserted"]
            if res["skipped"]:
                skipped += 1
        except Exception as exc:
            db.session.rollback()
            logger.warning("History backfill failed for %s: %s", loc.name, exc)
            errors.append({"location": loc.name, "error": str(exc)})
    return {
        "locations": len(locations), "days": days, "inserted": total,
        "skipped": skipped, "errors": errors,
    }
