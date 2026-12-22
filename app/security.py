"""CSRF protection and access-control decorators."""
from __future__ import annotations

import hmac
import secrets
from functools import wraps

from flask import jsonify, request, session
from flask_login import current_user


def get_csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def validate_csrf():
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return True
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    expected = session.get("_csrf_token")
    if not sent or not expected:
        return False
    return hmac.compare_digest(str(sent), str(expected))


def api_login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated:
            return jsonify(error="Authentication required. Please sign in."), 401
        return fn(*args, **kwargs)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated:
            return jsonify(error="Authentication required. Please sign in."), 401
        if not current_user.is_admin:
            return jsonify(error="Admin access required."), 403
        return fn(*args, **kwargs)
    return wrapper
