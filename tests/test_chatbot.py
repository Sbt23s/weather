"""Tests for the bilingual AirGuard chat assistant."""
import re

from datetime import date, timedelta

import pytest

from test_core import app, csrf_from  # noqa: F401  (app fixture)


@pytest.fixture()
def client(app):
    """Test client with a live-looking reading and 7-day forecast for every location."""
    from app.extensions import db
    from app.models import AqiReading, Forecast, Location
    from app.services.aqi import category_for
    with app.app_context():
        for i, loc in enumerate(Location.query.order_by(Location.id).all()):
            aqi = 60 + i * 15
            db.session.add(AqiReading(location_id=loc.id, aqi=aqi, category=category_for(aqi), pm25=40 + i, pm10=70 + i,
                                      no2=20, so2=8, o3=50, co=0.5, temperature=29, humidity=60, pressure=1010,
                                      wind_speed=8, source="openweather"))
            for d in range(1, 8):
                v = aqi + d * 3
                db.session.add(Forecast(location_id=loc.id, target_date=date.today() + timedelta(days=d),
                                        predicted_aqi=v, category=category_for(v), model_version="t", data_source="t"))
        db.session.commit()
    return app.test_client()


def ask(client, token, message, lang="auto", **extra):
    r = client.post("/api/chat", json={"message": message, "lang": lang, **extra}, headers={"X-CSRF-Token": token})
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def token_for(client):
    return csrf_from(client.get("/").get_data(as_text=True))


def test_widget_on_every_page(client):
    for path in ("/", "/login", "/register"):
        html = client.get(path).get_data(as_text=True)
        assert "js/chatbot.js" in html
    assert client.get("/static/js/chatbot.js").status_code == 200


def test_chat_needs_csrf_and_limits_length(client):
    assert client.post("/api/chat", json={"message": "hi"}).status_code in (400, 403)
    t = token_for(client)
    too_long = client.post("/api/chat", json={"message": "x" * 501}, headers={"X-CSRF-Token": t})
    assert too_long.status_code == 400


def test_greeting_and_empty_message(client):
    t = token_for(client)
    d = ask(client, t, "")
    assert "AirGuard" in d["reply"] and d["suggestions"]
    assert "AirGuard" in ask(client, t, "hello")["reply"]
    ta = ask(client, t, "வணக்கம்")
    assert ta["lang"] == "ta" and "வணக்கம்" in ta["reply"]


def test_aqi_and_weather_for_named_location(client):
    t = token_for(client)
    d = ask(client, t, "What is the AQI in Peelamedu?")
    assert "Peelamedu" in d["reply"] and re.search(r"AQI \d+", d["reply"])
    w = ask(client, t, "weather in Gandhipuram")
    assert "Gandhipuram" in w["reply"] and ("Temperature" in w["reply"] or "not available" in w["reply"])
    both = ask(client, t, "air quality and weather in Ukkadam")
    assert "Ukkadam" in both["reply"]


def test_tamil_in_and_out(client):
    t = token_for(client)
    d = ask(client, t, "காந்திபுரம் காற்று தரம் என்ன?")
    assert d["lang"] == "ta" and "காந்திபுரம்" not in d["reply"] or "Gandhipuram" in d["reply"]
    assert "Gandhipuram" in d["reply"] and "காற்று தரம்" in d["reply"]
    w = ask(client, t, "கோவை வானிலை எப்படி இருக்கு")
    assert w["lang"] == "ta"
    forced = ask(client, t, "AQI in Peelamedu", lang="ta")
    assert forced["lang"] == "ta" and "காற்று தரம்" in forced["reply"]


def test_forecast_and_rankings(client):
    t = token_for(client)
    f = ask(client, t, "forecast for Gandhipuram")
    assert "7-day" in f["reply"] and f["reply"].count("AQI") >= 3
    best = ask(client, t, "which is the cleanest area now")
    assert "Cleanest" in best["reply"] and "1." in best["reply"]
    worst = ask(client, t, "most polluted place")
    assert "Most polluted" in worst["reply"]


def test_health_conditions_en_and_ta(client):
    t = token_for(client)
    for cond, word in (("asthma", "asthma"), ("heart patient", "heart"), ("pregnant woman", "pregnancy"),
                       ("my child school", "children"), ("old age grandfather", "elderly"),
                       ("diabetes", "diabetes"), ("copd lung problem", "lung")):
        d = ask(client, t, f"what aqi is safe for {cond}")
        assert word in d["reply"].lower(), (cond, d["reply"])
        assert "Safe up to AQI" in d["reply"] and "not a medical diagnosis" in d["reply"]
    ta = ask(client, t, "ஆஸ்துமா உள்ளவர்களுக்கு எந்த AQI பாதுகாப்பு")
    assert ta["lang"] == "ta" and "ஆஸ்துமா" in ta["reply"] and "பாதுகாப்பு" in ta["reply"]
    exact = ask(client, t, "asthma patient at aqi 160")
    assert "AQI 160" in exact["reply"] and "High" in exact["reply"]
    healthy = ask(client, t, "healthy adult aqi is 60")
    assert "Safe" in healthy["reply"]
    multi = ask(client, t, "I have asthma and I am pregnant")
    assert "Asthma" in multi["reply"] and "Pregnancy" in multi["reply"]


def test_general_topics(client):
    t = token_for(client)
    assert "N95" in ask(client, t, "should I wear a mask?")["reply"]
    assert "Exercise" in ask(client, t, "can I go jogging today")["reply"]
    assert "purifier" in ask(client, t, "keep windows open at home?")["reply"].lower()
    assert "PM2.5" in ask(client, t, "what is PM10 and NO2")["reply"]
    assert "Severe" in ask(client, t, "what is AQI scale")["reply"]
    assert "Green Route" in ask(client, t, "green route help")["reply"]
    assert "Safe AQI limits" in ask(client, t, "which aqi is safe")["reply"]
    assert "Random Forest" in ask(client, t, "how does it work, which model")["reply"]
    assert "register" in ask(client, t, "how to register")["reply"].lower()
    assert "reset" in ask(client, t, "forgot password")["reply"].lower()
    assert "threshold" in ask(client, t, "how to set alert")["reply"].lower()
    assert "welcome" in ask(client, t, "thank you")["reply"].lower()
    assert "Goodbye" in ask(client, t, "bye")["reply"]
    assert "did not fully understand" in ask(client, t, "zzqq blorf")["reply"]
    assert "AirGuard Assistant" in ask(client, t, "who are you")["reply"]


def test_logged_in_personal_risk(client, app):
    from test_core import login
    from app.extensions import db
    from app.models import User
    with app.app_context():
        u = User(name="Meena", email="meena@example.com", age=30, asthma=True)
        u.set_password("Passw0rd!x")
        db.session.add(u)
        db.session.commit()
    csrf = login(client, "meena@example.com", "Passw0rd!x")
    d = ask(client, csrf, "what is my risk")
    assert "Meena" in d["reply"] and "risk level" in d["reply"]
    assert "asthma" in d["reply"].lower()


def test_location_context_and_rate_limit(client, app):
    t = token_for(client)
    locs = client.get("/api/locations").get_json()["locations"]
    target = next(l for l in locs if l["name"] == "Thudiyalur")
    d = ask(client, t, "AQI now", location_id=target["id"])
    assert "Thudiyalur" in d["reply"]
    from app import api
    api._chat_hits.clear()
    codes = [client.post("/api/chat", json={"message": "hi"}, headers={"X-CSRF-Token": t}).status_code for _ in range(45)]
    assert 429 in codes
    api._chat_hits.clear()
