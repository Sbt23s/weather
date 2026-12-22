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


# ---------------------------------------------------------------------------
# SMTP (email) settings: editable by the admin, override the environment values
# ---------------------------------------------------------------------------

SMTP_KEYS = ("smtp_host", "smtp_port", "smtp_user", "smtp_password", "smtp_from", "smtp_tls")


def _fernet():
    import base64
    import hashlib

    from cryptography.fernet import Fernet
    from flask import current_app
    key = hashlib.sha256(("smtp:" + str(current_app.config["SECRET_KEY"])).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_secret(value):
    return "enc:" + _fernet().encrypt(value.encode()).decode() if value else ""


def decrypt_secret(value):
    if not value:
        return ""
    if not value.startswith("enc:"):
        return value
    try:
        return _fernet().decrypt(value[4:].encode()).decode()
    except Exception:
        return ""  # SECRET_KEY changed: the admin must enter the password again


def smtp_effective(config):
    """SMTP settings the app should use: admin-panel values first, then .env values."""
    cfg = {
        "SMTP_HOST": config.get("SMTP_HOST", ""), "SMTP_PORT": config.get("SMTP_PORT", 587),
        "SMTP_USER": config.get("SMTP_USER", ""), "SMTP_PASSWORD": config.get("SMTP_PASSWORD", ""),
        "SMTP_FROM": config.get("SMTP_FROM", ""), "SMTP_TLS": config.get("SMTP_TLS", True),
    }
    try:
        host = db.session.get(SystemSetting, "smtp_host")
        if host is not None and host.value:
            def val(k, d=""):
                row = db.session.get(SystemSetting, k)
                return row.value if row is not None and row.value is not None else d
            cfg["SMTP_HOST"] = host.value
            cfg["SMTP_PORT"] = int(val("smtp_port", "587") or 587)
            cfg["SMTP_USER"] = val("smtp_user")
            cfg["SMTP_PASSWORD"] = decrypt_secret(val("smtp_password"))
            cfg["SMTP_FROM"] = val("smtp_from") or cfg["SMTP_USER"]
            cfg["SMTP_TLS"] = val("smtp_tls", "1") in ("1", "true", "True")
    except Exception:
        db.session.rollback()
    return cfg


def smtp_public(config):
    """What the admin form shows (the password itself is never sent to the browser)."""
    cfg = smtp_effective(config)
    return {
        "host": cfg["SMTP_HOST"], "port": int(cfg["SMTP_PORT"] or 587), "user": cfg["SMTP_USER"],
        "from_address": cfg["SMTP_FROM"], "tls": bool(cfg["SMTP_TLS"]),
        "password_set": bool(cfg["SMTP_PASSWORD"]), "configured": bool(cfg["SMTP_HOST"]),
    }


def save_smtp(host, port, user, password, from_address, tls):
    set_setting("smtp_host", host)
    set_setting("smtp_port", port)
    set_setting("smtp_user", user)
    if password is not None:  # None = keep the saved password
        set_setting("smtp_password", encrypt_secret(password))
    set_setting("smtp_from", from_address)
    set_setting("smtp_tls", "1" if tls else "0")
