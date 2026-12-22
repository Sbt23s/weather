"""Background scheduler: 10-minute collection, nightly retraining."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
scheduler = BackgroundScheduler(timezone=IST)


def _job_collect(app):
    with app.app_context():
        try:
            from .collector import collect_all
            result = collect_all(app)
            logger.info("Scheduled collection: %s", result)
        except Exception:
            logger.exception("Scheduled collection crashed")


def _job_retrain(app):
    with app.app_context():
        try:
            from .ml import registry
            result = registry.retrain_all()
            logger.info("Scheduled retrain complete: %s", result.get("forecasts_generated"))
        except Exception:
            logger.exception("Scheduled retrain crashed")


def _job_digest(app):
    with app.app_context():
        try:
            from .alerts import send_daily_digest
            logger.info("Daily status emails sent: %s", send_daily_digest())
        except Exception:
            logger.exception("Daily digest crashed")


def init_scheduler(app):
    if not app.config.get("SCHEDULER_ENABLED", True):
        logger.info("Scheduler disabled by configuration.")
        return None
    if scheduler.running:
        return scheduler
    interval = max(1, int(app.config.get("COLLECT_INTERVAL_MINUTES", 10)))
    retrain_hour = int(app.config.get("RETRAIN_HOUR", 2))
    scheduler.add_job(
        _job_collect, "interval", minutes=interval, args=[app], id="collect_aqi",
        replace_existing=True, max_instances=1, coalesce=True, misfire_grace_time=120,
        next_run_time=datetime.now(IST) + timedelta(seconds=10),
    )
    scheduler.add_job(
        _job_retrain, "cron", hour=retrain_hour, minute=0, args=[app], id="retrain_models",
        replace_existing=True, max_instances=1, coalesce=True, misfire_grace_time=3600,
    )
    scheduler.add_job(
        _job_digest, "cron", hour=7, minute=0, args=[app], id="daily_digest",
        replace_existing=True, max_instances=1, coalesce=True, misfire_grace_time=3600,
    )
    scheduler.start()
    logger.info("Scheduler started: collect every %s min, retrain at %02d:00 IST", interval, retrain_hour)
    return scheduler


def shutdown_scheduler():
    if scheduler.running:
        scheduler.shutdown(wait=False)
