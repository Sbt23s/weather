"""Focused tests: AQI math, ML models, API flow and auth/CSRF."""
import re
from datetime import date, timedelta

import pytest

from config import Config


@pytest.fixture()
def app(tmp_path):
    from app import create_app

    class TestConfig(Config):
        TESTING = True
        SCHEDULER_ENABLED = False
        SECRET_KEY = "test-secret-key"
        SQLALCHEMY_DATABASE_URI = "sqlite:///" + (tmp_path / "test.db").as_posix()
        MODEL_DIR = tmp_path / "models"
        ALLOW_DEMO_DATA = True
        ALLOW_OPEN_METEO = False  # keep demo-mode tests fully offline
        OPENWEATHER_API_KEY = ""
        GOOGLE_MAPS_API_KEY = ""
        MIN_REAL_TRAIN_DAYS = 60

    application = create_app(TestConfig)
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


def csrf_from(html):
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert match, "CSRF meta tag missing"
    return match.group(1)


def login(client, email, password):
    token = csrf_from(client.get("/login").get_data(as_text=True))
    resp = client.post("/login", data={"email": email, "password": password, "csrf_token": token})
    assert resp.status_code == 302
    html = client.get("/dashboard").get_data(as_text=True)
    return csrf_from(html)


# ---------------------------------------------------------------------------
# Unit checks
# ---------------------------------------------------------------------------

def test_cpcb_aqi_calculation_and_bands():
    from app.services.aqi import band_for, compute_cpcb_aqi

    aqi, subs = compute_cpcb_aqi({"pm25": 75, "pm10": 120, "co": 0.8})
    # PM2.5 75 -> sub-index 150; PM10 120 -> 113; CO 0.8 -> 40
    assert subs["pm25"] == 150.0
    assert aqi == 150
    assert band_for(aqi)["category"] == "Moderate"

    aqi2, _ = compute_cpcb_aqi({"pm25": 400})
    assert aqi2 == 460
    assert band_for(aqi2)["category"] == "Severe"
    assert compute_cpcb_aqi({"pm25": 600})[0] == 500

    aqi3, _ = compute_cpcb_aqi({"pm25": 20})
    assert aqi3 == 33
    assert band_for(aqi3)["category"] == "Good"

    assert compute_cpcb_aqi({})[0] is None


def test_risk_model_learns_matrix():
    from app.services.ml.risk import predict_risk, train_risk_model

    bundle = train_risk_model()
    assert bundle["metrics"]["accuracy"] >= 0.98, bundle["metrics"]

    healthy = predict_risk(bundle, 160, age=25)
    asthma = predict_risk(bundle, 160, age=25, asthma=True)
    child = predict_risk(bundle, 160, age=4)
    elderly = predict_risk(bundle, 160, age=70)
    clean = predict_risk(bundle, 30, age=25)

    assert healthy["label"] == "Moderate", healthy
    assert asthma["label"] == "High", asthma
    assert child["label"] == "High", child
    assert elderly["label"] == "High", elderly
    assert clean["label"] == "Low", clean
    assert healthy["advice"]
    assert "not a medical diagnosis" in healthy["disclaimer"]


def test_forecast_model_predicts_seven_days():
    from app.services.ml.forecast import baseline_frame, predict_week, train_forecast_model

    bundle = train_forecast_model([baseline_frame()])
    assert bundle["metrics"]["mae"] is not None
    assert 2 <= len(bundle["models"]) == 7

    points, note = predict_week(bundle, baseline_frame(), calibration_aqi=140)
    assert len(points) == 7
    dates = [date.fromisoformat(p["date"]) for p in points]
    assert dates[0] == date.today() + timedelta(days=1)
    for i, p in enumerate(points):
        assert 5 <= p["predicted_aqi"] <= 500
        assert p["lower_bound"] <= p["predicted_aqi"] <= p["upper_bound"]
        if i:
            assert (dates[i] - dates[i - 1]).days == 1


# ---------------------------------------------------------------------------
# Flow checks
# ---------------------------------------------------------------------------

def test_public_pages_and_guard(client, app):
    home = client.get("/")
    assert home.status_code == 200
    assert b"AirGuard" in home.data

    locations = client.get("/api/locations").get_json()
    assert locations["count"] == 12

    protected = client.get("/api/dashboard")
    assert protected.status_code == 401
    assert client.get("/admin").status_code == 302  # redirect to login

    health = client.get("/healthz")
    assert health.status_code == 200
    body = health.get_json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"

    # CSRF must be required for state-changing API calls
    bad = client.post("/api/alerts/read-all")
    assert bad.status_code == 400


def test_login_rate_limit(client, app):
    from app.auth import _reset_rate_limit

    token = csrf_from(client.get("/login").get_data(as_text=True))
    last_status = None
    for _ in range(21):
        resp = client.post("/login", data={"email": "nobody@example.com", "password": "wrong-pass", "csrf_token": token})
        last_status = resp.status_code
    try:
        assert last_status == 429
    finally:
        _reset_rate_limit("login:127.0.0.1")


def test_admin_flow_demo_pipeline(client, app):
    token = login(client, app.config["ADMIN_EMAIL"], app.config["ADMIN_PASSWORD"])
    headers = {"X-CSRF-Token": token}

    collected = client.post("/api/admin/collect", json={"force": True}, headers=headers)
    assert collected.status_code == 200, collected.get_data(as_text=True)
    result = collected.get_json()
    assert result["collected"] == 12
    assert result["forecasts_generated"] == 12

    dash = client.get("/api/dashboard?location_id=1")
    assert dash.status_code == 200
    data = dash.get_json()
    assert data["current"]["aqi"] > 0
    assert data["current"]["source"] == "demo"
    assert data["data_mode"] == "demo"
    assert len(data["forecast"]) == 7
    assert data["risk"]["label"] in ("Low", "Moderate", "High", "Very High")
    assert "sub_indices" in data["current"]

    history = client.get("/api/locations/1/history?hours=24").get_json()
    assert history["count"] >= 1

    forecast = client.get("/api/locations/1/forecast").get_json()
    assert len(forecast["forecast"]) == 7
    assert forecast["model"]["algorithm"].startswith("RandomForestRegressor")

    overview = client.get("/api/admin/overview").get_json()
    assert overview["stats"]["locations"] == 12
    assert overview["stats"]["readings"] >= 12
    assert overview["system"]["scheduler_running"] is False

    models = client.get("/api/admin/models").get_json()
    assert "forecast" in models["active"] and "risk" in models["active"]

    # Add, update and remove a location
    created = client.post("/api/admin/locations",
                          json={"name": "Test Nagar", "district": "Coimbatore", "latitude": 11.0, "longitude": 76.9},
                          headers=headers)
    assert created.status_code == 201
    loc_id = created.get_json()["location"]["id"]
    updated = client.put("/api/admin/locations/%s" % loc_id, json={"active": False}, headers=headers)
    assert updated.status_code == 200
    deleted = client.delete("/api/admin/locations/%s" % loc_id, headers=headers)
    assert deleted.status_code == 200
    assert "deleted" in deleted.get_json()["message"].lower()

    # Settings update
    settings = client.put("/api/admin/settings",
                          json={"default_alert_threshold": 120, "collection_interval_minutes": 15, "retrain_hour": 3},
                          headers=headers)
    assert settings.status_code == 200
    assert settings.get_json()["settings"]["default_alert_threshold"] == 120


def test_user_registration_profile_route_and_alerts(client, app):
    # Register a sensitive user near Gandhipuram (location id 1)
    reg_page = client.get("/register").get_data(as_text=True)
    token = csrf_from(reg_page)
    resp = client.post("/register", data={
        "csrf_token": token, "name": "Asha Kumar", "email": "asha@example.com",
        "password": "StrongPass123", "confirm_password": "StrongPass123",
        "age": "8", "default_location_id": "1", "asthma": "on",
    })
    assert resp.status_code == 302, resp.get_data(as_text=True)[:400]

    dash_html = client.get("/dashboard").get_data(as_text=True)
    token = csrf_from(dash_html)

    # Gandhipuram page loads
    assert client.get("/dashboard?location_id=1").status_code == 200

    # Profile update (low threshold so an alert is certain)
    updated = client.put("/api/me/profile", json={
        "age": 8, "asthma": True, "alert_threshold": 10, "default_location_id": 1,
    }, headers={"X-CSRF-Token": token})
    assert updated.status_code == 200
    assert updated.get_json()["user"]["alert_threshold"] == 10

    # Collect data, generate forecasts and alerts
    with app.app_context():
        from app.services.collector import collect_all
        result = collect_all(app, run_alerts=True, refresh_forecasts=True, force=True)
        assert result["collected"] == 12
        assert result["alerts_created"] >= 1

    alerts = client.get("/api/alerts").get_json()
    assert alerts["unread"] >= 1
    alert_id = alerts["alerts"][0]["id"]
    read = client.post("/api/alerts/%s/read" % alert_id, headers={"X-CSRF-Token": token})
    assert read.status_code == 200
    assert read.get_json()["alert"]["read"] is True

    risk = client.get("/api/health-risk?location_id=1").get_json()
    assert risk["risk"]["group"] == "Child"
    assert risk["risk"]["sensitive"] is True
    assert risk["risk"]["label"] in ("Low", "Moderate", "High", "Very High")
    if risk["risk"]["level"] >= 2:
        assert "asthma" in " ".join(risk["risk"]["advice"]).lower()

    # Green route between two locations (OSRM or straight-line fallback)
    route = client.post("/api/route", json={"origin_location_id": 1, "destination_location_id": 2},
                        headers={"X-CSRF-Token": token})
    assert route.status_code == 200, route.get_data(as_text=True)
    data = route.get_json()
    assert len(data["routes"]) >= 1
    best = [r for r in data["routes"] if r["recommended"]]
    assert len(best) == 1
    assert best[0]["distance_km"] > 0
    assert best[0]["polyline"]

    # User cannot access admin API
    forbidden = client.get("/api/admin/overview")
    assert forbidden.status_code == 403

    # Logout works via POST with CSRF
    out = client.post("/logout", data={"csrf_token": token})
    assert out.status_code == 302


def test_sms_phone_and_admin_broadcast(client, app, monkeypatch):
    from app.services import alerts as alert_service

    assert alert_service.normalize_phone("98765 43210") == "+919876543210"
    assert alert_service.normalize_phone("+14155550123") == "+14155550123"
    assert alert_service.normalize_phone("12345") is None

    sent = []
    monkeypatch.setattr(alert_service, "_send_sms", lambda cfg, phone, text: sent.append((phone, text)) or True)

    token = login(client, app.config["ADMIN_EMAIL"], app.config["ADMIN_PASSWORD"])
    headers = {"X-CSRF-Token": token}
    client.post("/api/admin/collect", json={"force": True}, headers=headers)

    bad = client.put("/api/me/profile", json={"phone": "abc"}, headers=headers)
    assert bad.status_code == 400
    ok = client.put("/api/me/profile", json={"phone": "98765 43210", "notify_sms": True,
                                             "default_location_id": 1}, headers=headers)
    assert ok.status_code == 200, ok.get_data(as_text=True)
    assert ok.get_json()["user"]["phone"] == "+919876543210"

    res = client.post("/api/admin/alerts/broadcast",
                      json={"location_id": 1, "message": "Danger! Air pollution high in Gandhipuram!"},
                      headers=headers)
    assert res.status_code == 200, res.get_data(as_text=True)
    assert res.get_json()["recipients"] >= 1
    assert sent and sent[0][0] == "+919876543210"
    alerts = client.get("/api/admin/alerts").get_json()["alerts"]
    assert alerts[0]["sms_sent"] is True
    assert client.post("/api/admin/alerts/broadcast", json={"location_id": 1, "message": "x"},
                       headers=headers).status_code == 400


def test_forgot_password_and_email_status(app, client, monkeypatch):
    """Reset link is emailed, works once, changes the password; welcome email carries the status."""
    from app.extensions import db
    from app.models import AqiReading, Location, User, utcnow
    from app.services import alerts

    sent = []
    monkeypatch.setattr(alerts, "_send_email",
                        lambda config, to, subject, body, html=None: sent.append((to, subject, body)) or True)
    app.config["SMTP_HOST"] = "smtp.test"

    with app.app_context():
        loc = Location.query.first()
        db.session.add(AqiReading(location_id=loc.id, aqi=160, category="Moderate", pm25=80, pm10=120,
                                  recorded_at=utcnow(), source="openweather"))
        db.session.commit()
        loc_id = loc.id

    page = client.get("/register").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    r = client.post("/register", data={"csrf_token": token, "name": "Mail Test", "email": "mail@test.local",
                                       "password": "OldPassw0rd!", "confirm_password": "OldPassw0rd!",
                                       "age": "70", "asthma": "on", "default_location_id": str(loc_id)})
    assert r.status_code == 302
    assert any(s[0] == "mail@test.local" and "Welcome" in s[1] and "AQI now" in s[2] for s in sent)
    with app.app_context():
        assert User.query.filter_by(email="mail@test.local").first().notify_email is True
    meta = csrf_from(client.get("/dashboard").get_data(as_text=True))
    out = client.post("/logout", data={"csrf_token": meta})
    assert out.status_code == 302
    assert client.get("/dashboard").status_code == 302, "still signed in after logout"

    # unknown account gets the same answer and no email
    sent.clear()
    resp = client.get("/forgot-password")
    page = resp.get_data(as_text=True)
    assert resp.status_code == 200, (resp.status_code, resp.headers.get("Location"))
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    r = client.post("/forgot-password", data={"csrf_token": token, "email": "nobody@test.local"})
    assert r.status_code == 200 and not sent

    r = client.post("/forgot-password", data={"csrf_token": token, "email": "mail@test.local"})
    assert r.status_code == 200 and "reset link is on its way" in r.get_data(as_text=True)
    link = re.search(r"http\S*/reset-password/\S+", sent[0][2]).group(0)
    path = link[link.index("/reset-password/"):]

    assert client.get(path).status_code == 200
    page = client.get(path).get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    r = client.post(path, data={"csrf_token": token, "password": "short", "confirm_password": "short"})
    assert r.status_code == 400
    r = client.post(path, data={"csrf_token": token, "password": "NewPassw0rd!", "confirm_password": "NewPassw0rd!"})
    assert r.status_code == 302
    assert client.get(path).status_code == 302  # single-use: link is dead now

    page = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    assert client.post("/login", data={"csrf_token": token, "email": "mail@test.local",
                                       "password": "OldPassw0rd!"}).status_code == 401
    assert client.post("/login", data={"csrf_token": token, "email": "mail@test.local",
                                       "password": "NewPassw0rd!"}).status_code == 302

    with app.app_context():
        assert alerts.send_daily_digest() == 1


def test_admin_smtp_settings_and_change_email(app, client, monkeypatch):
    """Admin configures SMTP in the panel (password encrypted, never returned); users change their own email."""
    from app.extensions import db
    from app.models import SystemSetting, User
    from app.services import alerts

    delivered = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=0):
            delivered.append(("connect", host, port))
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): pass
        def login(self, user, pw): delivered.append(("login", user, pw))
        def send_message(self, msg): delivered.append(("send", msg["To"], msg["Subject"]))

    monkeypatch.setattr(alerts.smtplib, "SMTP", FakeSMTP)

    def login(email, password):
        page = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        r = client.post("/login", data={"csrf_token": token, "email": email, "password": password})
        assert r.status_code == 302
        return csrf_from(client.get("/dashboard").get_data(as_text=True))

    csrf = login(app.config["ADMIN_EMAIL"], app.config["ADMIN_PASSWORD"])
    h = {"X-CSRF-Token": csrf}
    assert client.get("/api/admin/smtp").get_json()["smtp"]["configured"] is False
    assert client.put("/api/admin/smtp", json={"host": "smtp.gmail.com", "port": 70000, "user": "a@b.co"}, headers=h).status_code == 400
    r = client.put("/api/admin/smtp", json={"host": "smtp.gmail.com", "port": 587, "user": "sender@gmail.com",
                                            "password": "abcd efgh ijkl mnop", "tls": True}, headers=h)
    assert r.status_code == 200
    smtp = r.get_json()["smtp"]
    assert smtp["configured"] and smtp["password_set"] and "password" not in smtp
    with app.app_context():
        stored = db.session.get(SystemSetting, "smtp_password").value
        assert stored.startswith("enc:") and "abcd" not in stored
    r = client.post("/api/admin/smtp/test", json={"to": "me@test.local"}, headers=h)
    assert r.status_code == 200, r.get_json()
    assert ("login", "sender@gmail.com", "abcdefghijklmnop") in delivered
    assert ("send", "me@test.local", "AirGuard test email") in delivered
    # blank password keeps the saved one
    client.put("/api/admin/smtp", json={"host": "smtp.gmail.com", "port": 587, "user": "sender@gmail.com", "password": ""}, headers=h)
    assert client.get("/api/admin/smtp").get_json()["smtp"]["password_set"] is True
    client.post("/logout", data={"csrf_token": csrf})

    # a user changes their own login email
    page = client.get("/register").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    client.post("/register", data={"csrf_token": token, "name": "Em Change", "email": "old@test.local",
                                   "password": "Passw0rd!123", "confirm_password": "Passw0rd!123",
                                   "no_conditions": "on"})
    csrf = csrf_from(client.get("/dashboard").get_data(as_text=True))
    h = {"X-CSRF-Token": csrf}
    assert client.post("/api/me/email", json={"new_email": "new@test.local", "current_password": "wrong"}, headers=h).status_code == 400
    assert client.post("/api/me/email", json={"new_email": "not-an-email", "current_password": "Passw0rd!123"}, headers=h).status_code == 400
    assert client.post("/api/me/email", json={"new_email": app.config["ADMIN_EMAIL"], "current_password": "Passw0rd!123"}, headers=h).status_code == 400
    r = client.post("/api/me/email", json={"new_email": "new@test.local", "current_password": "Passw0rd!123"}, headers=h)
    assert r.status_code == 200 and r.get_json()["user"]["email"] == "new@test.local"
    assert ("send", "old@test.local", "Your AirGuard email was changed") in delivered
    with app.app_context():
        assert User.query.filter_by(email="new@test.local").first() is not None


def test_register_requires_health_condition_choice(app, client):
    page = client.get("/register").get_data(as_text=True)
    assert "None of these" in page
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    base = {"csrf_token": token, "name": "Cond Test", "email": "cond@test.local",
            "password": "Passw0rd!123", "confirm_password": "Passw0rd!123", "age": "30"}
    r = client.post("/register", data=base)
    assert r.status_code == 400 and "None of these" in r.get_data(as_text=True)
    assert client.post("/register", data={**base, "no_conditions": "on"}).status_code == 302


def test_admin_locations_list_presets_and_auto_prime(app, client, monkeypatch):
    from app import admin_api
    from app.models import Location

    primed = []
    monkeypatch.setattr(admin_api, "_prime_location",
                        lambda loc, days=90: primed.append(loc.name) or {"reading": True, "history": 5})
    monkeypatch.setattr(admin_api.ml_registry, "generate_forecasts", lambda: 0)

    page = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    client.post("/login", data={"csrf_token": token, "email": app.config["ADMIN_EMAIL"],
                                "password": app.config["ADMIN_PASSWORD"]})
    h = {"X-CSRF-Token": csrf_from(client.get("/dashboard").get_data(as_text=True))}

    overview = client.get("/api/admin/overview").get_json()
    assert len(overview["locations"]) == 12 and all("latitude" in l and "readings" in l for l in overview["locations"])

    r = client.post("/api/admin/locations", json={"name": "Test Nagar", "latitude": 11.01, "longitude": 76.95}, headers=h)
    assert r.status_code == 201 and "live AQI" in r.get_json()["message"] and primed == ["Test Nagar"]

    r = client.post("/api/admin/locations/presets", headers=h)
    assert r.status_code == 200 and len(r.get_json()["added"]) == len(admin_api.COIMBATORE_AREAS)
    r = client.post("/api/admin/locations/presets", headers=h)
    assert r.get_json()["added"] == []
    with app.app_context():
        assert Location.query.count() == 12 + 1 + len(admin_api.COIMBATORE_AREAS)
