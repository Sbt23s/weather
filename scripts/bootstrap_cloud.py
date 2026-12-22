"""One-off / nightly job for the cloud database (Neon Postgres).

  python scripts/bootstrap_cloud.py            # create tables, seed, backfill history, train, forecast
  python scripts/bootstrap_cloud.py --retrain  # backfill missing history, retrain models, regenerate forecasts

Reads DATABASE_URL and OPENWEATHER_API_KEY from the environment / .env.
"""
import os
import sys

os.environ["SCHEDULER_ENABLED"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import _add_missing_columns, _bootstrap, create_app  # noqa: E402
from app.extensions import db  # noqa: E402


def main():
    app = create_app()
    with app.app_context():
        print("Database:", db.engine.url.render_as_string(hide_password=True))
        db.create_all()
        _add_missing_columns()
        _bootstrap(app)
        from app.services.backfill import backfill_all
        from app.services.collector import collect_all
        from app.services.ml import registry

        print("Backfill:", backfill_all(app, days=int(app.config.get("BACKFILL_DAYS", 90)), force=False))
        print("Collect:", collect_all(app, run_alerts=False, refresh_forecasts=False, force=True))
        result = registry.retrain_all()
        print("Models:", result["risk"]["version"], result["forecast"]["version"],
              "forecasts:", result["forecasts_generated"])


if __name__ == "__main__":
    main()
