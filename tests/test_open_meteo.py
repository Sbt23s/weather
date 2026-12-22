"""Tests for the Open-Meteo provider, history backfill and real-data training."""
import re
from datetime import date, timedelta

import pytest

from config import Config


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self):
        return self._payload


def _csrf_from(html):
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert match
    return match.group(1)


@pytest.fixture()
def app(tmp_path):
    from app import create_app

    class TestConfig(Config):
        TESTING = True
        SCHEDULER_ENABLED = False
        SECRET_KEY = "test-secret-openmeteo"
        SQLALCHEMY_DATABASE_URI = "sqlite:///" + (tmp_path / "openmeteo.db").as_posix()
        MODEL_DIR = tmp_path / "models"
        ALLOW_DEMO_DATA = True
        ALLOW_OPEN_METEO = False  # real network calls are monkeypatched below
        OPENWEATHER_API_KEY = ""
        MIN_REAL_TRAIN_DAYS = 60

    return create_app(TestConfig)


def test_open_meteo_current_and_history_parsing(monkeypatch):
    from app.services import open_meteo
    from app.services.aqi import compute_cpcb_aqi

    def fake_get(url, params, timeout=15, **kwargs):
        if url == open_meteo.AIR_URL and "current" in params:
            return _FakeResponse(200, {"current": {
                "pm2_5": 41.0, "pm10": 43.8, "carbon_monoxide": 325.0,
                "nitrogen_dioxide": 13.2, "sulphur_dioxide": 9.3, "ozone": 102.0,
            }})
        if url == open_meteo.WEATHER_URL and "current" in params:
            return _FakeResponse(200, {"current": {
                "temperature_2m": 25.8, "relative_humidity_2m": 57,
                "surface_pressure": 964.9, "wind_speed_10m": 8.1,
            }})
        if url == open_meteo.AIR_URL and "hourly" in params:
            times, pm25, pm10, co, no2, so2, o3 = [], [], [], [], [], [], []
            for day in ("2026-12-18", "2026-12-19"):
                for hour in range(24):
                    times.append(f"{day}T{hour:02d}:00")
                    pm25.append(60.0)
                    pm10.append(110.0)
                    co.append(800.0)
                    no2.append(30.0)
                    so2.append(10.0)
                    o3.append(40.0)
            return _FakeResponse(200, {"hourly": {
                "time": times, "pm2_5": pm25, "pm10": pm10, "carbon_monoxide": co,
                "nitrogen_dioxide": no2, "sulphur_dioxide": so2, "ozone": o3,
            }})
        if url == open_meteo.WEATHER_URL and "daily" in params:
            return _FakeResponse(200, {"daily": {
                "time": ["2026-12-18", "2026-12-19"],
                "temperature_2m_mean": [26.5, 27.0],
                "relative_humidity_2m_mean": [70, 65],
                "wind_speed_10m_max": [8.0, 7.5],
            }})
        raise AssertionError("Unexpected request: " + url)

    monkeypatch.setattr(open_meteo.requests, "get", fake_get)

    air = open_meteo.fetch_current(11.0, 76.9)
    assert air["pm25"] == 41.0
    assert air["co"] == 0.325  # 325 ug/m3 -> 0.325 mg/m3

    weather = open_meteo.fetch_weather_current(11.0, 76.9)
    assert weather["temperature"] == 25.8
    assert weather["humidity"] == 57.0

    rows = open_meteo.fetch_history_daily(11.0, 76.9, days=30)
    assert [r["date"] for r in rows] == ["2026-12-18", "2026-12-19"]
    expected, _ = compute_cpcb_aqi({"pm25": 60, "pm10": 110, "co": 0.8, "no2": 30, "so2": 10, "o3": 40})
    assert rows[0]["aqi"] == float(expected)
    assert rows[0]["category"] == "Moderate"
    assert rows[0]["pm25"] == 60.0
    assert rows[0]["temperature"] == 26.5
    assert rows[0]["humidity"] == 70.0


def _fake_history_factory():
    today = date.today()

    def fake_history(lat, lon, days=92, timeout=30):
        rows = []
        for i in range(90):
            d = today - timedelta(days=90 - i)
            base = 70.0 + (i % 40)
            rows.append({
                "date": d.isoformat(), "aqi": base, "category": "Moderate",
                "pm25": round(base * 0.45, 2), "pm10": round(base * 0.9, 2),
                "co": 0.5, "no2": 25.0, "so2": 9.0, "o3": 45.0,
                "temperature": 27.0 + (i % 5) * 0.4, "humidity": 68.0, "wind_speed": 2.5,
            })
        return rows

    return fake_history


def test_backfill_trains_real_forecast_model(app, monkeypatch):
    from app.extensions import db
    from app.models import AqiReading, Forecast
    from app.services import backfill
    from app.services.ml import registry

    monkeypatch.setattr(backfill.open_meteo, "fetch_history_daily", _fake_history_factory())

    with app.app_context():
        result = backfill.backfill_all(app, days=90)
        assert result["locations"] == 12
        assert result["inserted"] == 12 * 90
        assert result["errors"] == []
        assert AqiReading.query.filter_by(source="open-meteo-history").count() == 12 * 90

        # Running again must not duplicate records
        again = backfill.backfill_all(app, days=90)
        assert again["inserted"] == 0
        assert again["skipped"] == 12

        # Forecast model now trains on real history
        row = registry.train_forecast()
        assert row.data_source == "live_history"
        assert row.metrics["mae"] is not None
        bundle, _ = registry.load_artifact("forecast")
        assert bundle["source"] == "live_history"
        assert bundle["real_days"] >= 60

        generated = registry.generate_forecasts()
        assert generated == 12
        assert Forecast.query.count() == 12 * 7
        first = Forecast.query.first()
        assert first.data_source.startswith("live_history")
        assert first.model_version == row.version

        # Stored history maps to the correct IST date
        sample = AqiReading.query.filter_by(source="open-meteo-history").order_by(AqiReading.recorded_at.asc()).first()
        assert (sample.recorded_at + timedelta(hours=5, minutes=30)).hour == 12


def test_admin_backfill_endpoint(app, monkeypatch):
    from app.services import backfill

    monkeypatch.setattr(backfill.open_meteo, "fetch_history_daily", _fake_history_factory())
    app.config["ALLOW_OPEN_METEO"] = True  # enable the admin endpoint for this test
    client = app.test_client()
    token = _csrf_from(client.get("/login").get_data(as_text=True))
    resp = client.post("/login", data={"email": app.config["ADMIN_EMAIL"],
                                       "password": app.config["ADMIN_PASSWORD"], "csrf_token": token})
    assert resp.status_code == 302
    token = _csrf_from(client.get("/dashboard").get_data(as_text=True))

    res = client.post("/api/admin/backfill", json={"days": 30, "retrain": False},
                      headers={"X-CSRF-Token": token})
    assert res.status_code == 200, res.get_data(as_text=True)
    body = res.get_json()
    assert body["backfill"]["inserted"] == 12 * 90
    assert body["retrained"] is False

    with app.app_context():
        from app.models import AqiReading
        assert AqiReading.query.filter_by(source="open-meteo-history").count() == 12 * 90

    forecast = client.get("/api/locations/1/forecast").get_json()
    assert forecast["forecast"] == []  # no retrain was requested
