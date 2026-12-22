"""Application factory for AirGuard — AQI monitoring + ML health risk platform."""
from __future__ import annotations

import logging
import os
import sqlite3
from datetime import timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from flask import Flask, jsonify, render_template, request
from sqlalchemy import event
from sqlalchemy.engine import Engine

from config import BASE_DIR, INSTANCE_DIR, Config

from .extensions import db, login_manager

logger = logging.getLogger(__name__)


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_connection, connection_record):
    """SQLite production settings: WAL journal, busy timeout, foreign keys."""
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=8000")
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

# Coimbatore monitoring locations (approximate coordinates)
DEFAULT_LOCATIONS = [
    ("Gandhipuram", 11.0170, 76.9670),
    ("Peelamedu", 11.0268, 77.0044),
    ("Ukkadam", 10.9902, 76.9597),
    ("Singanallur", 11.0015, 77.0194),
    ("Saibaba Colony", 11.0320, 76.9470),
    ("R.S. Puram", 11.0087, 76.9500),
    ("Saravanampatti", 11.0790, 77.0000),
    ("Koundampalayam", 11.0550, 76.9310),
    ("Thudiyalur", 11.0810, 76.9440),
    ("Vadavalli", 11.0280, 76.8905),
    ("Podanur", 10.9450, 76.9800),
    ("Ganapathy", 11.0400, 76.9750),
]


def create_app(config_object=Config):
    app = Flask(
        __name__,
        instance_path=str(INSTANCE_DIR),
        instance_relative_config=True,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    app.config.from_object(config_object)
    if app.config.get("SERVERLESS"):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    if not app.config.get("TESTING") and not app.config.get("SERVERLESS"):
        _configure_file_logging()

    db.init_app(app)
    login_manager.init_app(app)

    from .models import User

    @login_manager.user_loader
    def load_user(user_id):
        try:
            return db.session.get(User, int(user_id))
        except (TypeError, ValueError):
            return None

    from .admin_api import admin_bp
    from .api import api_bp
    from .auth import auth_bp
    from .web import web_bp
    from .security import get_csrf_token, validate_csrf

    app.register_blueprint(auth_bp)
    app.register_blueprint(web_bp)
    app.register_blueprint(api_bp, url_prefix="/api")
    app.register_blueprint(admin_bp, url_prefix="/api/admin")

    @app.context_processor
    def inject_globals():
        return {
            "csrf_token": get_csrf_token,
            "app_name": "AirGuard",
        }

    @app.before_request
    def csrf_guard():
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not validate_csrf():
                if request.path.startswith("/api/"):
                    return jsonify(error="Invalid or missing request token. Refresh the page and try again."), 400
                return render_template("error.html", code=400, title="Bad request",
                                       message="The security token is missing or expired. Go back and try again."), 400

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "geolocation=(self)")
        return response

    @app.errorhandler(404)
    def handle_404(error):
        if request.path.startswith("/api/"):
            return jsonify(error="Not found."), 404
        return render_template("error.html", code=404, title="Page not found",
                               message="The page you requested does not exist."), 404

    @app.errorhandler(405)
    def handle_405(error):
        if request.path.startswith("/api/"):
            return jsonify(error="Method not allowed."), 405
        return render_template("error.html", code=405, title="Not allowed",
                               message="This request method is not allowed."), 405

    @app.errorhandler(500)
    def handle_500(error):
        db.session.rollback()
        logger.exception("Unhandled server error")
        if request.path.startswith("/api/"):
            return jsonify(error="Unexpected server error."), 500
        return render_template("error.html", code=500, title="Server error",
                               message="Something went wrong. Try again shortly."), 500

    # Serverless (Vercel): schema, seed data, history and models are prepared once
    # by scripts/bootstrap_cloud.py; requests must not do that work on cold start.
    if not app.config.get("SERVERLESS"):
        with app.app_context():
            db.create_all()
            _add_missing_columns()
            _bootstrap(app)
            if not app.config.get("TESTING"):
                _startup_models_and_data(app)

    if not app.config.get("TESTING"):
        from .services.scheduler import init_scheduler
        init_scheduler(app)

    return app


def _add_missing_columns():
    """Tiny forward-only migration so existing databases gain new columns."""
    from sqlalchemy import inspect, text
    dialect = db.engine.dialect.name
    false = "FALSE" if dialect == "postgresql" else "0"
    blob = {"postgresql": "BYTEA", "mysql": "LONGBLOB"}.get(dialect, "BLOB")
    wanted = {
        "users": {"phone": "VARCHAR(20) NULL", "notify_sms": f"BOOLEAN NOT NULL DEFAULT {false}"},
        "alerts": {"sms_sent": f"BOOLEAN NOT NULL DEFAULT {false}"},
        "model_registry": {"artifact_blob": f"{blob} NULL"},
    }
    inspector = inspect(db.engine)
    for table, cols in wanted.items():
        existing = {c["name"] for c in inspector.get_columns(table)}
        for name, ddl in cols.items():
            if name not in existing:
                db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                db.session.commit()
                logger.info("Migrated: added %s.%s", table, name)


def _bootstrap(app):
    """Seed settings, default admin and default locations (idempotent)."""
    from .models import Location, User
    from .services.settings import seed_settings

    seed_settings(app.config)

    admin_email = app.config["ADMIN_EMAIL"].strip().lower()
    admin = User.query.filter_by(email=admin_email).first()
    if admin is None:
        admin = User(name=app.config.get("ADMIN_NAME", "System Admin"), email=admin_email,
                     role="admin", age=30, alert_threshold=100)
        admin.set_password(app.config["ADMIN_PASSWORD"])
        db.session.add(admin)
        logger.info("Seeded admin account: %s", admin_email)

    if Location.query.count() == 0:
        for name, lat, lon in DEFAULT_LOCATIONS:
            db.session.add(Location(name=name, district="Coimbatore", latitude=lat, longitude=lon))
        logger.info("Seeded %s Coimbatore locations", len(DEFAULT_LOCATIONS))

    db.session.commit()


def _configure_file_logging():
    """Write application logs to instance/logs/app.log with rotation."""
    log_dir = INSTANCE_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    target = os.path.abspath(str(log_dir / "app.log"))
    root = logging.getLogger()
    for handler in root.handlers:
        if isinstance(handler, RotatingFileHandler) and os.path.abspath(getattr(handler, "baseFilename", "")) == target:
            return
    handler = RotatingFileHandler(target, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
    root.addHandler(handler)


def _startup_models_and_data(app):
    """Bootstrap models, live readings, historical backfill and real-data training."""
    from .models import AqiReading, Location, ModelRegistry, utcnow
    from .services.ml import registry

    try:
        registry.ensure_models()
    except Exception:
        logger.exception("Startup model training failed")

    # Fresh reading on startup when the newest reading is older than the interval
    interval = max(1, int(app.config.get("COLLECT_INTERVAL_MINUTES", 10)))
    latest = AqiReading.query.order_by(AqiReading.recorded_at.desc()).first()
    if latest is None or (utcnow() - latest.recorded_at) > timedelta(minutes=interval):
        try:
            from .services.collector import collect_all
            result = collect_all(app, run_alerts=False,
                                 refresh_forecasts=latest is None, force=latest is None)
            logger.info("Startup collection: collected=%s skipped=%s errors=%s",
                        result.get("collected"), result.get("skipped"), len(result.get("errors", [])))
        except Exception:
            logger.exception("Startup data collection failed")

    # Historical backfill from Open-Meteo when real history is missing, then
    # train the forecast model on real history instead of the synthetic baseline.
    if not app.config.get("ALLOW_OPEN_METEO", True):
        return
    forecast_row = (ModelRegistry.query.filter_by(model_type="forecast", active=True)
                    .order_by(ModelRegistry.id.desc()).first())
    active_ids = [loc.id for loc in Location.query.filter_by(active=True).all()]
    backfilled_ids = {
        row[0] for row in db.session.query(AqiReading.location_id)
        .filter(AqiReading.source == "open-meteo-history").distinct().all()
    }
    needs_backfill = any(loc_id not in backfilled_ids for loc_id in active_ids)
    baseline = forecast_row is None or forecast_row.data_source != "live_history"
    if needs_backfill or baseline:
        try:
            from .services.backfill import backfill_all
            result = backfill_all(app, days=int(app.config.get("BACKFILL_DAYS", 90)), force=False)
            logger.info("Startup history backfill: inserted=%s skipped=%s errors=%s",
                        result.get("inserted"), result.get("skipped"), len(result.get("errors", [])))
            if result.get("inserted", 0) > 0 or baseline:
                row = registry.train_forecast()
                generated = registry.generate_forecasts()
                logger.info("Forecast model updated: source=%s forecasts=%s",
                            row.data_source, generated)
        except Exception:
            logger.exception("Startup history backfill/retrain failed")
