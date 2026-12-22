"""System settings stored in the database (editable from the admin panel)."""
from __future__ import annotations

from ..extensions import db
from ..models import SystemSetting

DEFAULTS = {
    "default_alert_threshold": "100",
    "collection_interval_minutes": "10",
    "retrain_hour": "2",
}


def seed_settings(config):
    for key, default in DEFAULTS.items():
        existing = db.session.get(SystemSetting, key)
        if existing is None:
            if key == "collection_interval_minutes":
                default = str(config.get("COLLECT_INTERVAL_MINUTES", 10))
            elif key == "retrain_hour":
                default = str(config.get("RETRAIN_HOUR", 2))
            db.session.add(SystemSetting(key=key, value=default))
    db.session.commit()


def get_setting(key, default=None):
    row = db.session.get(SystemSetting, key)
    if row is None:
        return DEFAULTS.get(key, default)
    return row.value


def get_int_setting(key, default=0):
    try:
        return int(float(get_setting(key, default)))
    except (TypeError, ValueError):
        return default


def set_setting(key, value):
    row = db.session.get(SystemSetting, key)
    if row is None:
        row = SystemSetting(key=key, value=str(value))
        db.session.add(row)
    else:
        row.value = str(value)
    db.session.commit()
    return row


def all_settings():
    return {
        "default_alert_threshold": get_int_setting("default_alert_threshold", 100),
        "collection_interval_minutes": get_int_setting("collection_interval_minutes", 10),
        "retrain_hour": get_int_setting("retrain_hour", 2),
    }
