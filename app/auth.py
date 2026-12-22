"""Authentication routes: register, login, logout."""
from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from datetime import timedelta
from urllib.parse import urlparse

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_user, logout_user
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .extensions import db
from .models import Location, User, utcnow
from .services.settings import get_int_setting

auth_bp = Blueprint("auth", __name__)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Simple in-memory protection against password guessing / mass signups
_attempts = defaultdict(deque)


def _rate_limited(key, limit, window_seconds):
    now = time.time()
    bucket = _attempts[key]
    while bucket and now - bucket[0] > window_seconds:
        bucket.popleft()
    if len(bucket) >= limit:
        return True
    bucket.append(now)
    return False


def _reset_rate_limit(key):
    _attempts.pop(key, None)


def _safe_next(target):
    if not target:
        return None
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or not target.startswith("/") or target.startswith("//"):
        return None
    return target


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("web.dashboard"))
    locations = Location.query.filter_by(active=True).order_by(Location.name.asc()).all()
    form = {"name": "", "email": "", "age": "", "default_location_id": ""}

    if request.method == "POST":
        if _rate_limited("register:" + (request.remote_addr or "unknown"), 10, 600):
            flash("Too many sign-up attempts. Wait a few minutes and try again.", "error")
            return render_template("register.html", locations=locations, form=form), 429
        form["name"] = (request.form.get("name") or "").strip()
        form["email"] = (request.form.get("email") or "").strip().lower()
        form["age"] = (request.form.get("age") or "").strip()
        form["default_location_id"] = request.form.get("default_location_id") or ""
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm_password") or ""

        errors = []
        if len(form["name"]) < 2 or len(form["name"]) > 120:
            errors.append("Enter your name (2 to 120 characters).")
        if not EMAIL_RE.match(form["email"]) or len(form["email"]) > 255:
            errors.append("Enter a valid email address.")
        if User.query.filter_by(email=form["email"]).first():
            errors.append("An account with this email already exists.")
        if len(password) < 8:
            errors.append("Password must have at least 8 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")

        conditions = [request.form.get(k) for k in ("asthma", "respiratory", "heart_disease", "pregnancy")]
        if not any(conditions) and not request.form.get("no_conditions"):
            errors.append('Select your health conditions, or choose "None of these".')

        age = None
        if form["age"]:
            try:
                age = int(form["age"])
                if not (0 < age <= 120):
                    raise ValueError
            except ValueError:
                errors.append("Age must be a whole number between 1 and 120.")

        location = None
        if form["default_location_id"]:
            try:
                location = db.session.get(Location, int(form["default_location_id"]))
            except ValueError:
                location = None
            if not location or not location.active:
                errors.append("Select a valid location.")

        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("register.html", locations=locations, form=form), 400

        user = User(
            name=form["name"], email=form["email"], role="user", age=age,
            default_location_id=location.id if location else None,
            alert_threshold=get_int_setting("default_alert_threshold", 100),
            asthma=bool(request.form.get("asthma")),
            respiratory=bool(request.form.get("respiratory")),
            heart_disease=bool(request.form.get("heart_disease")),
            pregnancy=bool(request.form.get("pregnancy")),
            other_conditions=(request.form.get("other_conditions") or "").strip()[:500],
            notify_email=True,
        )
        user.set_password(password)
        db.session.add(user)
        db.session.commit()

        try:  # welcome email with the current air quality status (when SMTP is set up)
            from .services import alerts as alert_service
            alert_service.send_welcome(user)
        except Exception:
            current_app.logger.exception("Welcome email failed")

        session.clear()
        login_user(user, remember=True)
        session.permanent = True
        flash("Welcome to AirGuard. Your account is ready.", "success")
        return redirect(url_for("web.dashboard"))

    return render_template("register.html", locations=locations, form=form)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("web.dashboard"))
    next_url = _safe_next(request.args.get("next") or request.form.get("next"))
    email = ""

    if request.method == "POST":
        rate_key = "login:" + (request.remote_addr or "unknown")
        if _rate_limited(rate_key, 20, 600):
            flash("Too many sign-in attempts. Wait a few minutes and try again.", "error")
            return render_template("login.html", email=email, next_url=next_url), 429
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        remember = bool(request.form.get("remember"))
        user = User.query.filter_by(email=email).first()
        if user is None or not user.check_password(password):
            flash("Email or password is not correct.", "error")
            return render_template("login.html", email=email, next_url=next_url), 401
        if not user.is_active:
            flash("This account is disabled. Contact the administrator.", "error")
            return render_template("login.html", email=email, next_url=next_url), 403
        _reset_rate_limit(rate_key)
        session.clear()
        login_user(user, remember=remember, duration=timedelta(days=14))
        session.permanent = True
        user.last_login_at = utcnow()
        db.session.commit()
        flash(f"Signed in as {user.name}.", "success")
        return redirect(next_url or url_for("web.dashboard"))

    return render_template("login.html", email=email, next_url=next_url)


@auth_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    logout_user()  # after clear(): it flags the remember-me cookie for deletion in the session
    flash("You have signed out.", "info")
    return redirect(url_for("web.index"))


# ---------------------------------------------------------------------------
# Forgot / reset password (signed, expiring, single-use links sent by email)
# ---------------------------------------------------------------------------

RESET_MAX_AGE = 3600


def _serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="password-reset")


def _make_reset_token(user):
    # the password hash fragment makes the link single-use: it stops working once the password changes
    return _serializer().dumps({"id": user.id, "h": user.password_hash[-16:]})


def _user_from_token(token):
    try:
        data = _serializer().loads(token, max_age=RESET_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    user = db.session.get(User, data.get("id"))
    if not user or not user.is_active or user.password_hash[-16:] != data.get("h"):
        return None
    return user


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for("web.dashboard"))
    from .services import alerts as alert_service
    configured = alert_service.smtp_configured(current_app.config)
    sent = False
    if request.method == "POST":
        if _rate_limited("forgot:" + (request.remote_addr or "unknown"), 5, 900):
            flash("Too many requests. Wait a few minutes and try again.", "error")
            return render_template("forgot_password.html", configured=configured, sent=False), 429
        email = (request.form.get("email") or "").strip().lower()
        if not configured:
            flash("Password reset email is not available right now. Please contact the administrator.", "error")
        elif not EMAIL_RE.match(email):
            flash("Enter a valid email address.", "error")
        else:
            user = User.query.filter_by(email=email, is_active=True).first()
            if user:
                link = url_for("auth.reset_password", token=_make_reset_token(user), _external=True)
                alert_service.send_password_reset(user, link)
            sent = True  # same answer whether or not the account exists
    return render_template("forgot_password.html", configured=configured, sent=sent)


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    user = _user_from_token(token)
    if user is None:
        flash("This reset link is invalid or has expired. Request a new one.", "error")
        return redirect(url_for("auth.forgot_password"))
    if request.method == "POST":
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm_password") or ""
        if len(password) < 8:
            flash("Password must have at least 8 characters.", "error")
        elif password != confirm:
            flash("Passwords do not match.", "error")
        else:
            user.set_password(password)
            db.session.commit()
            flash("Your password was changed. Sign in with the new password.", "success")
            return redirect(url_for("auth.login"))
        return render_template("reset_password.html", token=token), 400
    return render_template("reset_password.html", token=token)
