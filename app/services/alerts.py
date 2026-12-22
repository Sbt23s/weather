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


def smtp_configured(config):
    from .settings import smtp_effective
    return bool(smtp_effective(config).get("SMTP_HOST"))


def send_email_detailed(config, to_email, subject, body, html=None):
    """Send one email. Returns (ok, error_message)."""
    from .settings import smtp_effective
    config = smtp_effective(config)
    host = config.get("SMTP_HOST")
    if not host:
        return False, "Email is not configured."
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = config.get("SMTP_FROM") or config.get("SMTP_USER") or "alerts@aqi.local"
        msg["To"] = to_email
        msg.set_content(body)
        if html:
            msg.add_alternative(html, subtype="html")
        port = int(config.get("SMTP_PORT", 587))
        server = smtplib.SMTP_SSL(host, port, timeout=15) if port == 465 else smtplib.SMTP(host, port, timeout=15)
        with server:
            if port != 465 and config.get("SMTP_TLS", True):
                server.starttls()
            if config.get("SMTP_USER"):
                server.login(config["SMTP_USER"], config.get("SMTP_PASSWORD", ""))
            server.send_message(msg)
        return True, ""
    except smtplib.SMTPAuthenticationError:
        return False, "The mail server rejected the username or password. For Gmail use an App Password."
    except Exception as exc:
        logger.warning("Email failed for %s: %s", to_email, exc)
        return False, f"{type(exc).__name__}: {exc}"[:300]


def _send_email(config, to_email, subject, body, html=None):
    ok, _error = send_email_detailed(config, to_email, subject, body, html)
    return ok


def email_html(title, headline, color, rows=None, paragraphs=None, button=None, footer=None):
    """Small, client-safe HTML email (inline styles only)."""
    rows_html = "".join(
        f'<tr><td style="padding:6px 0;color:#64748b;font-size:13px">{k}</td>'
        f'<td style="padding:6px 0;text-align:right;font-weight:600;color:#0f172a">{v}</td></tr>'
        for k, v in (rows or []))
    paras = "".join(f'<p style="margin:12px 0;color:#334155;line-height:1.55">{p}</p>' for p in (paragraphs or []))
    btn = (f'<p style="margin:20px 0"><a href="{button[1]}" style="background:#0f766e;color:#fff;'
           f'padding:11px 20px;border-radius:8px;text-decoration:none;font-weight:600">{button[0]}</a></p>'
           if button else "")
    foot = footer or "AirGuard - health guidance is informational and not a medical diagnosis."
    return (f'<div style="background:#f1f5f9;padding:24px;font-family:Segoe UI,Arial,sans-serif">'
            f'<div style="max-width:520px;margin:auto;background:#fff;border-radius:12px;overflow:hidden">'
            f'<div style="background:{color};color:#fff;padding:18px 22px"><div style="font-size:12px;opacity:.85">{title}</div>'
            f'<div style="font-size:20px;font-weight:700;margin-top:4px">{headline}</div></div>'
            f'<div style="padding:20px 22px"><table style="width:100%;border-collapse:collapse">{rows_html}</table>'
            f'{paras}{btn}</div>'
            f'<div style="padding:12px 22px;background:#f8fafc;color:#94a3b8;font-size:12px">{foot}</div>'
            f'</div></div>')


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
        color = "#dc2626" if (alert.aqi or 0) >= 150 else "#f59e0b"
        area = alert.location.name if getattr(alert, "location", None) else "your area"
        html = email_html("AirGuard air quality alert", f"AQI {round(alert.aqi or 0)} - {alert.category} in {area}", color,
                          rows=[("Area", area), ("AQI", round(alert.aqi or 0)), ("Category", alert.category),
                                ("Your risk level", alert.risk_label or "-")],
                          paragraphs=[alert.message])
        if _send_email(config, user.email, f"[AirGuard] AQI alert: {alert.category} in {area}", alert.message, html):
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


def _user_status(user, location=None):
    """Current AQI, personal risk and short forecast for a user's area (or None)."""
    location = location or (db.session.get(Location, user.default_location_id) if user.default_location_id
                            else Location.query.filter_by(active=True).order_by(Location.id.asc()).first())
    if not location:
        return None
    latest = (AqiReading.query.filter_by(location_id=location.id)
              .order_by(AqiReading.recorded_at.desc()).first())
    if not latest:
        return None
    bundle = registry.risk_bundle()
    risk = risk_ml.predict_risk(bundle, latest.aqi, age=user.age if user.age is not None else 30,
                                asthma=user.asthma, respiratory=user.respiratory,
                                heart_disease=user.heart_disease, pregnancy=user.pregnancy)
    from ..models import Forecast
    forecast = (Forecast.query.filter_by(location_id=location.id)
                .order_by(Forecast.target_date.asc()).limit(3).all())
    return {"location": location, "reading": latest, "risk": risk, "forecast": forecast}


def _status_email(user, status, heading):
    loc, reading, risk = status["location"], status["reading"], status["risk"]
    color = {"Low": "#16a34a", "Moderate": "#f59e0b", "High": "#ea580c", "Very High": "#dc2626"}.get(risk["label"], "#0f766e")
    rows = [("Area", loc.name), ("AQI now", f"{round(reading.aqi)} ({reading.category})"),
            ("Your health risk", risk["label"]), ("What to do", risk["action"])]
    for f in status["forecast"]:
        rows.append((f"Forecast {f.target_date.strftime('%a %d %b')}", f"AQI {round(f.predicted_aqi)} ({f.category})"))
    paras = [risk["summary"]] + risk["advice"][:3]
    text = (f"{heading}\n\nArea: {loc.name}\nAQI now: {round(reading.aqi)} ({reading.category})\n"
            f"Your health risk: {risk['label']}\nWhat to do: {risk['action']}\n\n" + "\n".join(paras))
    return text, email_html("AirGuard status", heading, color, rows=rows, paragraphs=paras)


def send_status_email(user, heading="Your air quality status"):
    """Email the user's current status. Returns True when sent."""
    config = current_app.config
    if not smtp_configured(config) or not user.email:
        return False
    status = _user_status(user)
    if not status:
        return False
    text, html = _status_email(user, status, heading)
    return _send_email(config, user.email, f"[AirGuard] {heading}: AQI {round(status['reading'].aqi)} in {status['location'].name}",
                       text, html)


def send_welcome(user):
    config = current_app.config
    if not smtp_configured(config) or not user.email:
        return False
    status = _user_status(user)
    if status:
        text, html = _status_email(user, status, f"Welcome to AirGuard, {user.name.split()[0]}")
        text += ("\n\nYou will get an email whenever air quality becomes unhealthy for you, plus a daily morning "
                 "status. You can change this anytime in your profile.")
        return _send_email(config, user.email, "Welcome to AirGuard - your air quality status", text, html)
    return _send_email(config, user.email, "Welcome to AirGuard",
                       f"Hi {user.name}, your AirGuard account is ready. You will receive air quality alerts by email.")


def send_daily_digest():
    """Morning status email to every user who enabled email notifications."""
    if not smtp_configured(current_app.config):
        return 0
    sent = 0
    for user in User.query.filter_by(is_active=True, notify_email=True).all():
        try:
            if send_status_email(user, "Your morning air quality status"):
                sent += 1
        except Exception:
            logger.exception("Digest failed for user %s", user.id)
    return sent


def send_password_reset(user, link):
    config = current_app.config
    text = (f"Hi {user.name},\n\nUse this link to set a new AirGuard password (valid for 1 hour):\n{link}\n\n"
            "If you did not ask for this, ignore this email; your password stays the same.")
    html = email_html("AirGuard account", "Reset your password", "#0f766e",
                      paragraphs=[f"Hi {user.name}, we received a request to reset your password. "
                                  "The link works for 1 hour and only once.",
                                  "If you did not ask for this, ignore this email."],
                      button=("Set a new password", link))
    return _send_email(config, user.email, "AirGuard password reset", text, html)
