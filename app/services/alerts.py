"""Alert evaluation and optional email delivery."""
from __future__ import annotations

import logging
import smtplib
import re
import requests
from datetime import timedelta
from email.message import EmailMessage

from flask import current_app

from ..extensions import db
from ..models import Alert, AqiReading, Location, User, utcnow
from .ml import registry, risk as risk_ml

logger = logging.getLogger(__name__)


def _send_email(config, to_email, subject, body):
    host = config.get("SMTP_HOST")
    if not host:
        return False
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = config.get("SMTP_FROM", "alerts@aqi.local")
        msg["To"] = to_email
        msg.set_content(body)
        with smtplib.SMTP(host, int(config.get("SMTP_PORT", 587)), timeout=15) as server:
            if config.get("SMTP_TLS", True):
                server.starttls()
            if config.get("SMTP_USER"):
                server.login(config["SMTP_USER"], config.get("SMTP_PASSWORD", ""))
            server.send_message(msg)
        return True
    except Exception as exc:
        logger.warning("Alert email failed for %s: %s", to_email, exc)
        return False


def normalize_phone(raw):
    """Return an E.164 number (+91 default for 10-digit Indian numbers) or None."""
    digits = re.sub(r"[^\d+]", "", str(raw or ""))
    if re.fullmatch(r"[6-9]\d{9}", digits):
        return "+91" + digits
    if re.fullmatch(r"\+\d{10,14}", digits):
        return digits
    return None


def sms_configured(config):
    provider = config.get("SMS_PROVIDER")
    if provider == "twilio":
        return bool(config.get("TWILIO_ACCOUNT_SID") and config.get("TWILIO_AUTH_TOKEN")
                    and config.get("TWILIO_FROM_NUMBER"))
    if provider == "fast2sms":
        return bool(config.get("FAST2SMS_API_KEY"))
    return False


def _send_sms(config, phone, text):
    number = normalize_phone(phone)
    if not number or not sms_configured(config):
        return False
    text = text[:300]
    try:
        if config.get("SMS_PROVIDER") == "twilio":
            sid = config["TWILIO_ACCOUNT_SID"]
            r = requests.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                              auth=(sid, config["TWILIO_AUTH_TOKEN"]), timeout=15,
                              data={"To": number, "From": config["TWILIO_FROM_NUMBER"], "Body": text})
            ok = r.status_code in (200, 201)
        else:
            r = requests.post("https://www.fast2sms.com/dev/bulkV2", timeout=15,
                              headers={"authorization": config["FAST2SMS_API_KEY"]},
                              data={"route": "q", "message": text, "numbers": number[-10:], "flash": 0})
            ok = r.status_code == 200 and bool(r.json().get("return"))
        if not ok:
            logger.warning("SMS provider rejected message to %s: %s", number, r.text[:200])
        return ok
    except Exception as exc:
        logger.warning("SMS failed for %s: %s", number, exc)
        return False


def deliver(alert, user):
    """Send an alert over the channels the user opted into."""
    config = current_app.config
    if user.notify_email and user.email:
        if _send_email(config, user.email, f"[AirGuard] AQI alert: {alert.category}", alert.message):
            alert.email_sent = True
    if user.notify_sms and user.phone:
        if _send_sms(config, user.phone, "AirGuard: " + alert.message):
            alert.sms_sent = True
    db.session.commit()


def broadcast(location, message, sender_label="Admin"):
    """Admin alert to every active user whose default area is `location`."""
    latest = (AqiReading.query.filter_by(location_id=location.id)
              .order_by(AqiReading.recorded_at.desc()).first())
    aqi = latest.aqi if latest else 0
    category = latest.category if latest else "Unknown"
    users = User.query.filter_by(is_active=True, default_location_id=location.id).all()
    sent = 0
    for user in users:
        alert = Alert(user_id=user.id, location_id=location.id, aqi=aqi, category=category,
                      risk_label="Notice", message=message)
        db.session.add(alert)
        db.session.commit()
        deliver(alert, user)
        sent += 1
    return sent


def evaluate_alerts():
    """Create alerts for users whose location AQI crosses their threshold or
    whose personal health risk is High / Very High. Returns number created."""
    bundle = registry.risk_bundle()
    cooldown = int(current_app.config.get("ALERT_COOLDOWN_HOURS", 6))
    now = utcnow()
    created = 0

    users = (User.query.filter(User.is_active.is_(True), User.default_location_id.isnot(None))
             .all())
    for user in users:
        location = db.session.get(Location, user.default_location_id)
        if not location or not location.active:
            continue
        latest = (AqiReading.query.filter_by(location_id=location.id)
                  .order_by(AqiReading.recorded_at.desc()).first())
        if not latest:
            continue
        if (now - latest.recorded_at) > timedelta(hours=2):
            continue  # stale reading, do not alert

        age = user.age if user.age is not None else 30
        risk = risk_ml.predict_risk(bundle, latest.aqi, age=age, asthma=user.asthma,
                                    respiratory=user.respiratory,
                                    heart_disease=user.heart_disease, pregnancy=user.pregnancy)
        threshold = user.alert_threshold or 100
        triggered = latest.aqi >= threshold or risk["label"] in ("High", "Very High")
        if not triggered:
            continue

        last = (Alert.query.filter_by(user_id=user.id, location_id=location.id)
                .order_by(Alert.created_at.desc()).first())
        if last and (now - last.created_at) < timedelta(minutes=60):
            continue
        if last and last.category == latest.category and (now - last.created_at) < timedelta(hours=cooldown):
            continue

        advice = " ".join(risk["advice"][:2])
        lead = f"Danger! Air pollution high in {location.name}! " if latest.aqi >= 150 else ""
        message = (f"{lead}Air pollution alert for {location.name}: AQI {round(latest.aqi)} "
                   f"({latest.category}). Your personal risk level is {risk['label']}. {advice}")
        alert = Alert(user_id=user.id, location_id=location.id, aqi=latest.aqi,
                      category=latest.category, risk_label=risk["label"], message=message)
        db.session.add(alert)
        db.session.commit()
        created += 1

        deliver(alert, user)
    return created
