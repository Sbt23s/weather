"""Application configuration, loaded from environment / .env file."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# On Vercel the project directory is read-only; only /tmp is writable.
SERVERLESS = bool(os.getenv("VERCEL"))
INSTANCE_DIR = Path("/tmp/instance") if SERVERLESS else BASE_DIR / "instance"
INSTANCE_DIR.mkdir(parents=True, exist_ok=True)


def _bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _port():
    """Read PORT and fall back to 5000 when it is missing, 0 or invalid."""
    try:
        value = int(os.getenv("PORT", "5000"))
    except (TypeError, ValueError):
        return 5000
    return value if 1 <= value <= 65535 else 5000


def _normalise_db_url(url):
    """Accept postgres:// and postgresql:// (Neon/Vercel) and use the psycopg2 driver."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-insecure-secret-change-me")
    HOST = os.getenv("HOST", "").strip() or "127.0.0.1"
    PORT = _port()
    DEBUG = _bool("FLASK_DEBUG", False)

    # Database ------------------------------------------------------------
    _default_db = "sqlite:///" + (INSTANCE_DIR / "aqi.db").as_posix()
    SQLALCHEMY_DATABASE_URI = _normalise_db_url(os.getenv("DATABASE_URL", "").strip()) or _default_db
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = (
        {"pool_pre_ping": True, "pool_size": 1, "max_overflow": 2, "pool_recycle": 240}
        if SERVERLESS else {"pool_pre_ping": True}
    )
    SERVERLESS = SERVERLESS
    CRON_SECRET = os.getenv("CRON_SECRET", "").strip()

    # Admin seed ----------------------------------------------------------
    ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@aqi.local")
    ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "Admin@12345")
    ADMIN_NAME = os.getenv("ADMIN_NAME", "System Admin")

    # External services ---------------------------------------------------
    OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY", "").strip()
    ALLOW_DEMO_DATA = _bool("ALLOW_DEMO_DATA", True)
    # Keyless real-time + historical provider (Open-Meteo / CAMS). Used when no
    # OpenWeather key is configured, or as fallback when OpenWeather fails.
    ALLOW_OPEN_METEO = _bool("ALLOW_OPEN_METEO", True)
    BACKFILL_DAYS = int(os.getenv("BACKFILL_DAYS", "90") or 90)
    GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()

    # Firebase Firestore sink (optional)
    FIREBASE_CREDENTIALS_PATH = os.getenv("FIREBASE_CREDENTIALS_PATH", "").strip()
    FIREBASE_PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID", "").strip()

    # SMTP (optional)
    SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER = os.getenv("SMTP_USER", "").strip()
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM = os.getenv("SMTP_FROM", "alerts@aqi.local")
    SMTP_TLS = _bool("SMTP_TLS", True)

    # SMS (optional): SMS_PROVIDER = twilio | fast2sms
    SMS_PROVIDER = os.getenv("SMS_PROVIDER", "").strip().lower()
    TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
    TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
    TWILIO_FROM_NUMBER = os.getenv("TWILIO_FROM_NUMBER", "").strip()
    FAST2SMS_API_KEY = os.getenv("FAST2SMS_API_KEY", "").strip()

    # Scheduler -----------------------------------------------------------
    SCHEDULER_ENABLED = _bool("SCHEDULER_ENABLED", not SERVERLESS)
    COLLECT_INTERVAL_MINUTES = int(os.getenv("COLLECT_INTERVAL_MINUTES", "10"))
    RETRAIN_HOUR = int(os.getenv("RETRAIN_HOUR", "2"))

    # ML settings ---------------------------------------------------------
    MODEL_DIR = INSTANCE_DIR / "models"
    MIN_REAL_TRAIN_DAYS = 60
    FORECAST_DAYS = 7
    ALERT_COOLDOWN_HOURS = 6
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", SERVERLESS)
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 24 * 14  # 14 days
