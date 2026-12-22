"""Page routes (server-rendered shells; data loads through the JSON API)."""
from __future__ import annotations

from flask import Blueprint, abort, jsonify, redirect, render_template, url_for
from flask_login import current_user, login_required
from sqlalchemy import text

from .extensions import db
from .models import AqiReading, ModelRegistry, utcnow
from .services.settings import all_settings

web_bp = Blueprint("web", __name__)


@web_bp.route("/")
def index():
    if current_user.is_authenticated:
        return redirect(url_for("web.dashboard"))
    return render_template("index.html")


@web_bp.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html")


@web_bp.route("/admin")
@login_required
def admin():
    if not current_user.is_admin:
        abort(403)
    return render_template("admin.html", settings=all_settings())


@web_bp.get("/favicon.ico")
def favicon():
    return redirect(url_for("static", filename="favicon.svg"), code=301)


@web_bp.get("/healthz")
def healthz():
    """Health check for uptime monitors / load balancers."""
    status = {"status": "ok", "time": utcnow().isoformat() + "Z"}
    try:
        db.session.execute(text("SELECT 1"))
        status["database"] = "ok"
    except Exception:
        db.session.rollback()
        status["database"] = "error"
        status["status"] = "degraded"

    latest = AqiReading.query.order_by(AqiReading.recorded_at.desc()).first()
    status["latest_reading"] = (
        {"at": latest.recorded_at.isoformat() + "Z", "source": latest.source} if latest else None
    )
    try:
        from .services import scheduler as sched
        status["scheduler_running"] = bool(sched.scheduler.running)
    except Exception:
        status["scheduler_running"] = False
    status["models"] = {
        row.model_type: {"version": row.version, "data_source": row.data_source}
        for row in ModelRegistry.query.filter_by(active=True).all()
    }
    return jsonify(status), (200 if status["status"] == "ok" else 503)


@web_bp.app_errorhandler(403)
def forbidden(error):
    return render_template("error.html", code=403, title="Access denied",
                           message="You do not have permission to open this page."), 403


@web_bp.app_errorhandler(404)
def not_found(error):
    return render_template("error.html", code=404, title="Page not found",
                           message="The page you requested does not exist."), 404
