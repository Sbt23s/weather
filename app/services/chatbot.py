"""AirGuard assistant: a bilingual (English / Tamil) rule-based health and weather chatbot.

It answers from the live database (AQI readings, forecasts, weather) and from the
same CPCB / WHO style health rules the Decision Tree is trained on, so its advice is
always consistent with the app. No external LLM key is needed.
"""
from __future__ import annotations

import re

from ..models import AqiReading, Forecast, Location
from .aqi import band_for
from .ml.risk import RISK_LABELS, risk_level_for

# --- vocabulary -----------------------------------------------------------------

TAMIL_PLACE_NAMES = {
    "gandhipuram": ["காந்திபுரம்", "gandipuram", "kandhipuram"],
    "peelamedu": ["பீளமேடு", "pilamedu"],
    "ukkadam": ["உக்கடம்", "ukadam"],
    "singanallur": ["சிங்காநல்லூர்", "singanallore"],
    "saibaba colony": ["சாய்பாபா காலனி", "sai baba colony", "saibaba"],
    "r.s. puram": ["ஆர்.எஸ். புரம்", "rs puram", "r s puram", "ஆர் எஸ் புரம்"],
    "saravanampatti": ["சரவணம்பட்டி", "saravanampatty"],
    "koundampalayam": ["கவுண்டம்பாளையம்", "goundampalayam"],
    "thudiyalur": ["துடியலூர்", "thudiyalore"],
    "vadavalli": ["வடவள்ளி"],
    "podanur": ["போத்தனூர்", "pothanur"],
    "ganapathy": ["கணபதி", "ganapati"],
    "race course": ["ரேஸ் கோர்ஸ்"],
    "town hall": ["டவுன் ஹால்"],
    "sulur": ["சூலூர்"],
    "mettupalayam": ["மேட்டுப்பாளையம்"],
    "kalapatti": ["கலப்பட்டி"],
    "vilankurichi": ["விளாங்குறிச்சி"],
    "kuniyamuthur": ["குனியமுத்தூர்"],
    "perur": ["பேரூர்"],
    "madukkarai": ["மதுக்கரை"],
    "annur": ["அன்னூர்"],
    "coimbatore airport": ["airport", "விமான நிலையம்"],
}

CONDITIONS = {
    "asthma": ["asthma", "asthuma", "aasthma", "ஆஸ்துமா", "wheez", "இளைப்பு"],
    "heart": ["heart", "cardiac", "bp ", "blood pressure", "இதய", "idhaya"],
    "respiratory": ["respiratory", "copd", "lung", "bronch", "breathing", "breathless", "cough",
                    "சுவாச", "நுரையீரல்", "இருமல்", "moochu", "mooche"],
    "pregnancy": ["pregnan", "pregnent", "expecting", "கர்ப்ப", "garbam"],
    "child": ["child", "kid", "baby", "infant", "toddler", "school", "குழந்தை", "சிறுவ", "பிள்ளை", "pillai"],
    "elder": ["elder", "old age", "old people", "senior", "grandpa", "grandma", "முதியோர்", "முதியவர்", "vayasana"],
    "diabetes": ["diabet", "sugar patient", "நீரிழிவு", "சர்க்கரை"],
    "allergy": ["allerg", "sinus", "eye irritation", "skin", "ஒவ்வாமை", "சைனஸ்"],
    "healthy": ["healthy", "normal person", "normal adult", "ஆரோக்கியமான"],
}

KW = {
    "greeting": ["hi", "hello", "hey", "hii", "vanakkam", "vanakam", "good morning", "good evening",
                 "good afternoon", "வணக்கம்", "ஹலோ", "ஹாய்"],
    "thanks": ["thanks", "thank you", "thx", "nandri", "நன்றி"],
    "bye": ["bye", "goodbye", "see you", "poitu varen", "பை"],
    "about": ["who are you", "what are you", "your name", "நீ யார்", "நீங்கள் யார்", "yaar nee", "yaar neenga",
              "what can you do", "help me", "உதவி"],
    "aqi": ["aqi", "air quality", "air", "pollution", "polluted", "pm2.5", "காற்று தரம்", "காற்றின் தரம்", "மாசு",
            "காற்று மாசு", "kaatru", "masu", "pollute"],
    "weather": ["weather", "temperature", "temp", "rain", "mazhai", "mazhaiya", "humid", "wind", "hot", "cold",
                "sunny", "cloud", "veyil", "climate", "வானிலை", "வெப்பநிலை", "மழை", "காற்று", "வெயில்",
                "ஈரப்பதம்", "குளிர்", "வெப்பம்", "umbrella", "kudai", "mazhai varuma", "rain chance", "மழை வருமா"],
    "forecast": ["forecast", "tomorrow", "next week", "next 7", "7 day", "seven day", "predict", "நாளை", "நாளைக்கு",
                 "முன்னறிவிப்பு", "எதிர்காலம்", "naalaikku", "naalai", "next day", "coming days", "upcoming"],
    "best": ["best place", "cleanest", "best area", "safest place", "least polluted", "good place",
             "சுத்தமான", "நல்ல இடம்", "best location", "clean air"],
    "worst": ["worst", "most polluted", "highest aqi", "dirty", "bad place", "மோசமான", "அதிக மாசு"],
    "mask": ["mask", "n95", "முகக்கவசம்", "மாஸ்க்"],
    "exercise": ["exercise", "walk", "walking", "jog", "jogging", "run", "running", "gym", "morning walk", "yoga", "cycling", "sport", "play", "workout",
                 "நடை", "ஓட்டம்", "உடற்பயிற்சி", "விளையாட"],
    "indoor": ["window", "purifier", "indoor", "home", "house", "room", "plant", "ஜன்னல்", "வீட்டில்", "வீடு"],
    "pollutants": ["pm10", "pm 2.5", "pm2", "no2", "so2", "ozone", "o3", "carbon monoxide", "nitrogen", "sulphur",
                   "pollutant", "particulate", "co level"],
    "scale": ["scale", "category", "categories", "cpcb", "good moderate", "what is aqi", "aqi meaning",
              "aqi means", "what does aqi", "aqi enna", "aqi na enna", "வகை", "அளவு"],
    "safe": ["safe", "safest", "limit", "threshold level", "which aqi", "what aqi", "how much aqi", "aqi for",
             "பாதுகாப்பான", "எவ்வளவு aqi", "evlo aqi"],
    "route": ["route", "road", "travel", "commute", "direction", "path", "green route", "பாதை", "வழி", "பயணம்"],
    "myrisk": ["my risk", "my health", "my profile", "for me", "enakku", "எனக்கு", "என் ஆரோக்கியம்", "என் risk"],
    "app_register": ["register", "sign up", "signup", "create account", "new account", "பதிவு"],
    "app_login": ["login", "log in", "sign in", "signin", "password", "forgot", "reset password", "உள்நுழை"],
    "app_alert": ["alert", "notification", "sms", "email alert", "notify", "threshold", "எச்சரிக்கை"],
    "app_profile": ["profile", "change email", "update age", "edit profile", "my details"],
    "app_admin": ["admin", "add location", "retrain", "smtp", "manage"],
    "app_how": ["how does", "how it works", "how do you", "machine learning", "random forest", "decision tree",
                "model", "accuracy", "algorithm", "data source", "openweather", "எப்படி வேலை"],
}

# --- helpers --------------------------------------------------------------------


def _has_tamil(text):
    return bool(re.search(r"[\u0B80-\u0BFF]", text or ""))


def _norm(text):
    return " " + re.sub(r"\s+", " ", (text or "").lower().strip()) + " "


def _contains(text, words):
    for w in words:
        w = w.lower()
        if _has_tamil(w) or " " in w.strip() or len(w) > 4:
            if w in text:
                return True
        elif re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text):
            return True
    return False


def _intent_hits(text):
    return [name for name, words in KW.items() if _contains(text, words)]


def _find_conditions(text):
    return [c for c, words in CONDITIONS.items() if _contains(text, words)]


def _find_aqi_number(text):
    m = re.search(r"(?:aqi|at|=|is)\s*(?:of|is|=)?\s*(\d{2,3})\b", text) or re.search(r"\b(\d{2,3})\s*aqi\b", text)
    if m:
        v = int(m.group(1))
        if 0 <= v <= 500:
            return v
    return None


def _find_age(text):
    m = (re.search(r"(\d{1,3})\s*(?:years?|yrs?|yr|vayasu|வயது|வயசு)", text)
         or re.search(r"\bage\s*(?:is|of|:)?\s*(\d{1,3})\b", text)
         or re.search(r"(\d{1,3})\s*(?:months?)\b", text))
    if m:
        v = int(m.group(1))
        if "month" in m.group(0):
            return 1
        if 0 < v < 110:
            return v
    return None


def _locations():
    return Location.query.filter_by(active=True).order_by(Location.id.asc()).all()


def _find_location(text, locs):
    best = None
    for loc in locs:
        names = [loc.name.lower()] + [a.lower() for a in TAMIL_PLACE_NAMES.get(loc.name.lower(), [])]
        for nm in names:
            if nm and nm in text:
                if best is None or len(nm) > best[0]:
                    best = (len(nm), loc)
    return best[1] if best else None


def _latest(loc):
    return (AqiReading.query.filter_by(location_id=loc.id)
            .order_by(AqiReading.recorded_at.desc()).first())


def _weather(loc, config):
    try:
        from . import weather as weather_service
        b = weather_service.weather_for_location(loc, config)
        if b and b.get("current"):
            return b
    except Exception:
        pass
    r = _latest(loc)
    if r is not None and r.temperature is not None:
        return {"current": {"temperature": r.temperature, "feels_like": None, "humidity": r.humidity,
                            "wind_speed": r.wind_speed, "precipitation": None, "condition": None},
                "daily": []}
    return None


def _band_ta(category):
    return {"Good": "நல்லது", "Satisfactory": "திருப்தி", "Moderate": "மிதமானது", "Poor": "மோசம்",
            "Very Poor": "மிக மோசம்", "Severe": "கடுமையானது"}.get(category, category)


def _risk_ta(label):
    return {"Low": "குறைவு", "Moderate": "மிதமானது", "High": "அதிகம்", "Very High": "மிக அதிகம்"}.get(label, label)


COND_NAME = {
    "asthma": ("asthma", "ஆஸ்துமா"), "heart": ("heart disease", "இதய நோய்"),
    "respiratory": ("lung / breathing problems", "சுவாச / நுரையீரல் பிரச்சனை"),
    "pregnancy": ("pregnancy", "கர்ப்பம்"), "child": ("children", "குழந்தைகள்"),
    "elder": ("elderly people", "முதியோர்"), "diabetes": ("diabetes", "நீரிழிவு"),
    "allergy": ("allergy / sinus", "ஒவ்வாமை / சைனஸ்"), "healthy": ("healthy adults", "ஆரோக்கியமான பெரியவர்கள்"),
}

# AQI above which each group should avoid outdoor exertion / stay indoors.
THRESHOLDS = {
    "asthma": (50, 100), "heart": (50, 100), "respiratory": (50, 100), "pregnancy": (50, 100),
    "child": (100, 150), "elder": (100, 150), "diabetes": (100, 200), "allergy": (50, 100),
    "healthy": (150, 250),
}

COND_TIPS = {
    "asthma": (
        "Keep your reliever inhaler with you, avoid morning and evening traffic hours, wear an N95 mask outdoors "
        "when AQI is above 100, and keep windows closed on high-pollution days.",
        "ரிலீவர் இன்ஹேலரை எப்போதும் கையில் வைத்திருங்கள். காலை, மாலை போக்குவரத்து நேரங்களைத் தவிர்க்கவும். "
        "AQI 100-க்கு மேல் வெளியே சென்றால் N95 முகக்கவசம் அணியுங்கள். மாசு அதிகமான நாட்களில் ஜன்னல்களை மூடி வையுங்கள்."),
    "heart": (
        "Avoid heavy exercise and long walks, take it easy outdoors, wear an N95 mask, and see a doctor at once for "
        "chest pain or unusual breathlessness.",
        "கடினமான உடற்பயிற்சி, நீண்ட நடைப்பயிற்சியைத் தவிர்க்கவும். வெளியே மெதுவாகச் செல்லுங்கள், N95 முகக்கவசம் அணியுங்கள். "
        "நெஞ்சு வலி அல்லது அசாதாரண மூச்சுத்திணறல் இருந்தால் உடனே மருத்துவரைப் பாருங்கள்."),
    "respiratory": (
        "Stay indoors when AQI is above 100, use an N95 mask outside, drink warm water, avoid dust and smoke, and "
        "follow your doctor's medicine plan.",
        "AQI 100-க்கு மேல் இருந்தால் வீட்டுக்குள் இருங்கள். வெளியே N95 முகக்கவசம் அணியுங்கள். வெதுவெதுப்பான தண்ணீர் குடியுங்கள். "
        "தூசி, புகையைத் தவிர்த்து மருத்துவர் சொன்ன மருந்துகளைத் தொடருங்கள்."),
    "pregnancy": (
        "Limit outdoor time when AQI is above 100, wear an N95 mask, avoid busy roads and smoke, and talk to your "
        "doctor if you feel breathless or dizzy.",
        "AQI 100-க்கு மேல் வெளியே இருக்கும் நேரத்தைக் குறையுங்கள். N95 முகக்கவசம் அணியுங்கள், நெரிசலான சாலைகள், புகையைத் தவிர்க்கவும். "
        "மூச்சுத்திணறல் அல்லது தலைச்சுற்றல் இருந்தால் மருத்துவரிடம் பேசுங்கள்."),
    "child": (
        "Keep outdoor play and sports short when AQI is above 100, move games indoors above 150, send them to school "
        "with a well-fitting mask on bad days, and watch for cough or wheeze.",
        "AQI 100-க்கு மேல் வெளி விளையாட்டை குறையுங்கள், 150-க்கு மேல் விளையாட்டை வீட்டுக்குள் மாற்றுங்கள். மோசமான நாட்களில் "
        "சரியாகப் பொருந்தும் முகக்கவசத்துடன் பள்ளிக்கு அனுப்புங்கள். இருமல், மூச்சிரைப்பு உள்ளதா என கவனியுங்கள்."),
    "elder": (
        "Avoid walking outdoors in the early morning and late evening on polluted days, keep medicines handy, wear a "
        "mask, and stay hydrated.",
        "மாசு அதிகமான நாட்களில் அதிகாலை, மாலை நேர நடைப்பயிற்சியைத் தவிர்க்கவும். மருந்துகளைக் கைவசம் வைத்திருங்கள், "
        "முகக்கவசம் அணியுங்கள், போதுமான தண்ணீர் குடியுங்கள்."),
    "diabetes": (
        "Pollution can raise inflammation and blood sugar stress. Avoid long outdoor exertion above AQI 100, keep "
        "your routine and medicines on time, and drink enough water.",
        "காற்று மாசு உடலில் அழற்சியையும் சர்க்கரை அழுத்தத்தையும் கூட்டலாம். AQI 100-க்கு மேல் நீண்ட நேரம் வெளியே உடல் உழைப்பைத் தவிர்க்கவும். "
        "மருந்து, உணவு நேரத்தைத் தவறாமல் பின்பற்றுங்கள், தண்ணீர் அதிகம் குடியுங்கள்."),
    "allergy": (
        "Keep windows closed on dusty days, wash your face and eyes after coming home, use a mask outdoors, and keep "
        "antihistamines as your doctor advises.",
        "தூசி நிறைந்த நாட்களில் ஜன்னல்களை மூடுங்கள். வீடு திரும்பியதும் முகம், கண்களைக் கழுவுங்கள். வெளியே முகக்கவசம் அணியுங்கள். "
        "மருத்துவர் சொன்ன ஒவ்வாமை மருந்தை வைத்திருங்கள்."),
    "healthy": (
        "Healthy adults can usually stay active up to AQI 150. Above 200 cut hard outdoor workouts, and above 300 "
        "stay indoors.",
        "ஆரோக்கியமான பெரியவர்கள் AQI 150 வரை சாதாரணமாக செயல்படலாம். 200-க்கு மேல் கடினமான வெளி உடற்பயிற்சியைக் குறையுங்கள், "
        "300-க்கு மேல் வீட்டுக்குள் இருங்கள்."),
}

DISCLAIMER = ("This is general screening guidance, not a medical diagnosis. Please follow your doctor's advice.",
              "இது பொதுவான வழிகாட்டுதல் மட்டுமே, மருத்துவ ஆலோசனை அல்ல. உங்கள் மருத்துவரின் அறிவுரையைப் பின்பற்றுங்கள்.")


def _advice_for_aqi(aqi, group, ta):
    """One-line verdict for a group at an AQI value."""
    caution, avoid = THRESHOLDS.get(group, (100, 200))
    if aqi <= caution:
        return ("Safe: normal outdoor activity is fine.", "பாதுகாப்பானது: சாதாரணமாக வெளியே செல்லலாம்.")[ta]
    if aqi <= avoid:
        return ("Caution: keep outdoor time short and avoid heavy exercise. Wear a mask near traffic.",
                "எச்சரிக்கை: வெளியே இருக்கும் நேரத்தைக் குறையுங்கள், கடின உடற்பயிற்சியைத் தவிர்க்கவும். சாலை அருகே முகக்கவசம் அணியுங்கள்.")[ta]
    if aqi <= 300:
        return ("Avoid going outside if you can. If you must, wear an N95 mask.",
                "முடிந்தால் வெளியே செல்ல வேண்டாம். செல்ல வேண்டுமெனில் N95 முகக்கவசம் அணியுங்கள்.")[ta]
    return ("Stay indoors with windows closed. Go out only for emergencies, with an N95 mask.",
            "ஜன்னல்களை மூடி வீட்டுக்குள்ளேயே இருங்கள். அவசரத்துக்கு மட்டும் N95 முகக்கவசத்துடன் வெளியே செல்லுங்கள்.")[ta]


def _flags(groups):
    return dict(asthma="asthma" in groups, respiratory="respiratory" in groups,
                heart_disease="heart" in groups, pregnancy="pregnancy" in groups)


def _group_age(groups):
    if "child" in groups:
        return 8
    if "elder" in groups:
        return 70
    return 30


# --- reply builders -------------------------------------------------------------


class Bot:
    def __init__(self, message, lang, location_id, user, config):
        self.raw = (message or "").strip()[:500]
        self.text = _norm(self.raw)
        self.user = user if (user is not None and getattr(user, "is_authenticated", False)) else None
        self.config = config
        self.locs = _locations()
        self.loc = _find_location(self.text, self.locs)
        self.explicit_loc = self.loc is not None
        if self.loc is None and location_id:
            self.loc = next((l for l in self.locs if l.id == int(location_id)), None)
        if self.loc is None and self.user is not None and getattr(self.user, "default_location_id", None):
            self.loc = next((l for l in self.locs if l.id == self.user.default_location_id), None)
        if self.loc is None and self.locs:
            gp = next((l for l in self.locs if l.name.lower() == "gandhipuram"), None)
            self.loc = gp or self.locs[0]
        if lang == "ta" or (lang == "auto" and _has_tamil(self.raw)):
            self.ta = 1
        else:
            self.ta = 0
        self.sugg = []
        self.age = None

    def t(self, en, ta):
        return ta if self.ta else en

    def out(self, reply, suggestions=None):
        return {"reply": reply, "lang": "ta" if self.ta else "en",
                "suggestions": suggestions if suggestions is not None else self.default_suggestions(),
                "location": self.loc.name if self.loc else None}

    def default_suggestions(self):
        loc = self.loc.name if self.loc else "Gandhipuram"
        if self.ta:
            return [f"{loc} AQI என்ன?", f"{loc} வானிலை", "ஆஸ்துமா உள்ளவர்களுக்கு எந்த AQI பாதுகாப்பானது?", "சுத்தமான காற்று உள்ள இடம் எது?"]
        return [f"AQI in {loc}", f"Weather in {loc}", "Safe AQI for asthma?", "Cleanest area now?"]

    # ---- data blocks
    def _aqi_block(self, loc):
        r = _latest(loc)
        if r is None:
            return None, self.t(f"I have no AQI reading for {loc.name} yet. Please try again in a few minutes.",
                                f"{loc.name}-க்கு இன்னும் AQI தரவு இல்லை. சில நிமிடங்களில் மீண்டும் முயற்சிக்கவும்.")
        band = band_for(r.aqi)
        cat = _band_ta(band["category"]) if self.ta else band["category"]
        pol = []
        for key, label in (("pm25", "PM2.5"), ("pm10", "PM10"), ("no2", "NO₂"), ("so2", "SO₂"), ("o3", "O₃")):
            v = getattr(r, key)
            if v is not None:
                pol.append(f"{label} {v:.0f}")
        when = r.recorded_at.strftime("%d %b, %I:%M %p") + " UTC"
        head = self.t(f"Air quality in {loc.name}: AQI {r.aqi:.0f} ({cat}).",
                      f"{loc.name} காற்று தரம்: AQI {r.aqi:.0f} ({cat}).")
        lines = [head]
        if pol:
            lines.append(self.t("Pollutants (µg/m³): ", "மாசுக்கள் (µg/m³): ") + ", ".join(pol))
        lines.append(self.t("Updated: ", "புதுப்பிப்பு: ") + when)
        return r, "\n".join(lines)

    def _weather_text(self, loc):
        b = _weather(loc, self.config)
        if not b:
            return None, self.t(f"Weather data for {loc.name} is not available right now.",
                                f"{loc.name} வானிலை தரவு இப்போது கிடைக்கவில்லை.")
        c = b["current"]
        lines = [self.t(f"Weather in {loc.name}:", f"{loc.name} வானிலை:")]
        cond = c.get("condition")
        temp = c.get("temperature")
        if temp is not None:
            feels = c.get("feels_like")
            lines.append(self.t(f"• Temperature: {temp:.0f}°C" + (f" (feels like {feels:.0f}°C)" if feels is not None else "")
                                + (f", {cond}" if cond else ""),
                                f"• வெப்பநிலை: {temp:.0f}°C" + (f" (உணர்வு {feels:.0f}°C)" if feels is not None else "")
                                + (f", {cond}" if cond else "")))
        if c.get("humidity") is not None:
            lines.append(self.t(f"• Humidity: {c['humidity']:.0f}%", f"• ஈரப்பதம்: {c['humidity']:.0f}%"))
        if c.get("wind_speed") is not None:
            lines.append(self.t(f"• Wind: {c['wind_speed']:.0f} km/h", f"• காற்றின் வேகம்: {c['wind_speed']:.0f} கிமீ/மணி"))
        if c.get("precipitation") is not None:
            lines.append(self.t(f"• Rain now: {c['precipitation']} mm", f"• இப்போதைய மழை: {c['precipitation']} மிமீ"))
        if c.get("pressure"):
            lines.append(self.t(f"• Pressure: {c['pressure']:.0f} hPa", f"• அழுத்தம்: {c['pressure']:.0f} hPa"))
        days = (b.get("daily") or [])[:4]
        if days:
            lines.append(self.t("Next days:", "அடுத்த நாட்கள்:"))
            for d in days:
                if d.get("tmax") is None:
                    continue
                rain = d.get("precip_prob")
                lines.append(f"  {d['date']}: {d['tmin']:.0f}–{d['tmax']:.0f}°C, {d.get('condition') or ''}"
                             + (self.t(f", rain {rain:.0f}%", f", மழை {rain:.0f}%") if rain is not None else ""))
        tips = []
        if temp is not None and temp >= 35:
            tips.append(self.t("It is hot: drink plenty of water and avoid midday sun.",
                               "வெப்பம் அதிகம்: நிறைய தண்ணீர் குடியுங்கள், மதிய வெயிலைத் தவிர்க்கவும்."))
        today_rain = days[0].get("precip_prob") if days else None
        if (today_rain is not None and today_rain >= 50) or (c.get("precipitation") or 0) > 0:
            tips.append(self.t("Rain is likely: carry an umbrella. Rain also washes pollutants out of the air.",
                               "மழை வர வாய்ப்புள்ளது: குடை எடுத்துச் செல்லுங்கள். மழை காற்றிலுள்ள மாசைக் குறைக்கும்."))
        if tips:
            lines.append("")
            lines.extend(tips)
        return b, "\n".join(lines)

    # ---- intents
    def greeting(self):
        return self.out(self.t(
            "Hello! I am AirGuard Assistant. Ask me about the air quality, weather, forecast, health advice for any "
            "condition (asthma, heart, pregnancy, children, elderly), masks, exercise or how to use this app. "
            "You can type or use the microphone, in English or Tamil.",
            "வணக்கம்! நான் AirGuard உதவியாளர். காற்று தரம், வானிலை, முன்னறிவிப்பு, உடல்நிலைக்கு ஏற்ற ஆலோசனை "
            "(ஆஸ்துமா, இதயம், கர்ப்பம், குழந்தைகள், முதியோர்), முகக்கவசம், உடற்பயிற்சி, அல்லது இந்த செயலியைப் பயன்படுத்துவது பற்றி கேளுங்கள். "
            "தட்டச்சு செய்யலாம் அல்லது மைக்கில் பேசலாம், தமிழிலும் ஆங்கிலத்திலும்."))

    def thanks(self):
        return self.out(self.t("You're welcome! Stay safe and breathe easy. Ask me anything else.",
                               "நன்றி! பாதுகாப்பாக இருங்கள். வேறு ஏதாவது கேட்கலாம்."))

    def bye(self):
        return self.out(self.t("Goodbye! Take care and check the AQI before you go out.",
                               "பிறகு சந்திப்போம்! வெளியே செல்லும் முன் AQI-ஐப் பாருங்கள்."))

    def about(self):
        return self.out(self.t(
            "I am AirGuard Assistant. I can tell you:\n• Live AQI and pollutants for any Coimbatore area\n"
            "• Weather now and the next days\n• 7-day AQI forecast\n• Health advice and safe AQI for asthma, heart, "
            "lung problems, pregnancy, children, elderly, diabetes, allergy\n• Cleanest and most polluted areas\n"
            "• Masks, exercise, windows and purifier tips\n• How to use the app (register, alerts, green route)",
            "நான் AirGuard உதவியாளர். என்னால் சொல்ல முடிவது:\n• கோவையின் எந்தப் பகுதிக்கும் நேரடி AQI, மாசுக்கள்\n"
            "• இப்போதைய வானிலை, அடுத்த நாட்கள்\n• 7 நாள் AQI முன்னறிவிப்பு\n• ஆஸ்துமா, இதயம், நுரையீரல், கர்ப்பம், குழந்தைகள், முதியோர், "
            "நீரிழிவு, ஒவ்வாமை உள்ளவர்களுக்கான ஆலோசனை, பாதுகாப்பான AQI\n• சுத்தமான, மாசு அதிகமான பகுதிகள்\n"
            "• முகக்கவசம், உடற்பயிற்சி, ஜன்னல், ப்யூரிஃபயர் குறிப்புகள்\n• செயலியைப் பயன்படுத்தும் முறை (பதிவு, எச்சரிக்கை, பசுமை பாதை)"))

    def aqi_now(self, with_weather=False):
        r, text = self._aqi_block(self.loc)
        if r is None:
            return self.out(text)
        band = band_for(r.aqi)
        msg = text + "\n\n" + self._plain_advice(r.aqi)
        if with_weather:
            _b, wtext = self._weather_text(self.loc)
            msg += "\n\n" + wtext
        return self.out(msg)

    def _plain_advice(self, aqi):
        band = band_for(aqi)
        if self.user is not None and getattr(self.user, "age", None) is not None:
            groups = []
            for key, attr in (("asthma", "asthma"), ("respiratory", "respiratory"), ("heart", "heart_disease"),
                              ("pregnancy", "pregnancy")):
                if getattr(self.user, attr, False):
                    groups.append(key)
            lvl = risk_level_for(aqi, self.user.age, **_flags(groups))
            label = RISK_LABELS[lvl]
            return self.t(f"Your personal risk at this AQI: {label}.", f"இந்த AQI-ல் உங்கள் தனிப்பட்ட ஆபத்து: {_risk_ta(label)}.")
        return self.t(f"General advice: {band['message']}",
                      "பொது ஆலோசனை: " + _advice_for_aqi(aqi, "healthy", 1))

    def weather(self):
        b, text = self._weather_text(self.loc)
        return self.out(text)

    def forecast(self):
        rows = (Forecast.query.filter_by(location_id=self.loc.id).order_by(Forecast.target_date.asc()).limit(7).all())
        if not rows:
            return self.out(self.t(f"No forecast is available for {self.loc.name} yet.",
                                   f"{self.loc.name}-க்கு இன்னும் முன்னறிவிப்பு இல்லை."))
        lines = [self.t(f"7-day AQI forecast for {self.loc.name} (Random Forest model):",
                        f"{self.loc.name} 7 நாள் AQI முன்னறிவிப்பு (Random Forest மாதிரி):")]
        worst = max(rows, key=lambda f: f.predicted_aqi)
        best = min(rows, key=lambda f: f.predicted_aqi)
        for f in rows:
            cat = _band_ta(f.category) if self.ta else f.category
            lines.append(f"• {f.target_date.isoformat()}: AQI {f.predicted_aqi:.0f} ({cat})")
        lines.append("")
        lines.append(self.t(f"Best day: {best.target_date.isoformat()} (AQI {best.predicted_aqi:.0f}). "
                            f"Most polluted: {worst.target_date.isoformat()} (AQI {worst.predicted_aqi:.0f}).",
                            f"சிறந்த நாள்: {best.target_date.isoformat()} (AQI {best.predicted_aqi:.0f}). "
                            f"மிக மாசு: {worst.target_date.isoformat()} (AQI {worst.predicted_aqi:.0f})."))
        return self.out("\n".join(lines))

    def ranking(self, worst=False):
        data = []
        for loc in self.locs:
            r = _latest(loc)
            if r is not None:
                data.append((r.aqi, loc.name))
        if not data:
            return self.out(self.t("No live readings yet.", "நேரடி தரவு இன்னும் இல்லை."))
        data.sort(reverse=worst)
        top = data[:5]
        title = self.t("Most polluted areas right now:" if worst else "Cleanest areas right now:",
                       "இப்போது மிக மாசு உள்ள பகுதிகள்:" if worst else "இப்போது சுத்தமான காற்று உள்ள பகுதிகள்:")
        lines = [title] + [f"{i + 1}. {n}: AQI {a:.0f}" for i, (a, n) in enumerate(top)]
        if not worst:
            lines.append(self.t("These are the best places to walk or exercise right now.",
                                "இவை இப்போது நடக்க அல்லது உடற்பயிற்சி செய்ய சிறந்த இடங்கள்."))
        return self.out("\n".join(lines))

    def condition_advice(self, groups, aqi_value=None):
        aqi = aqi_value
        used_live = False
        r = None
        if aqi is None:
            r = _latest(self.loc)
            aqi = r.aqi if r is not None else None
            used_live = aqi is not None
        lines = []
        for g in groups[:3]:
            name = COND_NAME[g][self.ta]
            caution, avoid = THRESHOLDS[g]
            lines.append(self.t(f"{name.capitalize()}:", f"{name}:"))
            lines.append(self.t(f"• Safe up to AQI {caution}. Take care between {caution} and {avoid}. Avoid outdoor exertion above {avoid}.",
                                f"• AQI {caution} வரை பாதுகாப்பு. {caution}–{avoid} இடையே கவனமாக இருங்கள். {avoid}-க்கு மேல் வெளி உடல் உழைப்பைத் தவிர்க்கவும்."))
            if aqi is not None:
                prefix = self.t(f"• At AQI {aqi:.0f}" + (f" in {self.loc.name}" if used_live else "") + ": ",
                                f"• AQI {aqi:.0f}" + (f" ({self.loc.name})" if used_live else "") + "-ல்: ")
                lines.append(prefix + _advice_for_aqi(aqi, g, self.ta))
                lvl = risk_level_for(aqi, self.age if self.age is not None else _group_age(groups), **_flags(groups))
                if g == groups[0]:
                    lines.append(self.t(f"• Risk level (Decision Tree rules): {RISK_LABELS[lvl]}",
                                        f"• ஆபத்து நிலை (Decision Tree விதிகள்): {_risk_ta(RISK_LABELS[lvl])}"))
            lines.append("• " + COND_TIPS[g][self.ta])
            lines.append("")
        lines.append(DISCLAIMER[self.ta])
        return self.out("\n".join(lines).strip())

    def safe_aqi(self):
        lines = [self.t("Safe AQI limits for outdoor activity (CPCB / WHO based):",
                        "வெளி செயல்பாட்டுக்கான பாதுகாப்பான AQI அளவுகள் (CPCB / WHO அடிப்படை):")]
        for g in ("asthma", "respiratory", "heart", "pregnancy", "child", "elder", "diabetes", "allergy", "healthy"):
            c, a = THRESHOLDS[g]
            lines.append(self.t(f"• {COND_NAME[g][0].capitalize()}: safe up to {c}, avoid above {a}",
                                f"• {COND_NAME[g][1]}: {c} வரை பாதுகாப்பு, {a}-க்கு மேல் தவிர்க்கவும்"))
        lines.append("")
        lines.append(self.t("Tell me your condition, for example 'asthma', and I will give exact advice for the current AQI.",
                            "உங்கள் உடல்நிலையைச் சொல்லுங்கள், எ.கா. 'ஆஸ்துமா', தற்போதைய AQI-க்கு ஏற்ற ஆலோசனை தருகிறேன்."))
        return self.out("\n".join(lines), self._cond_suggestions())

    def _cond_suggestions(self):
        if self.ta:
            return ["ஆஸ்துமா", "இதய நோய்", "கர்ப்பம்", "குழந்தைகள்"]
        return ["Asthma advice", "Heart patient advice", "Pregnancy advice", "Children advice"]

    def my_risk(self):
        if self.user is None:
            return self.out(self.t("Please sign in and complete your profile (age and health conditions) so I can give "
                                   "your personal risk. Meanwhile tell me your condition, like asthma or pregnancy.",
                                   "உங்கள் தனிப்பட்ட ஆபத்தைச் சொல்ல உள்நுழைந்து சுயவிவரத்தை (வயது, உடல்நிலை) நிரப்புங்கள். "
                                   "அதுவரை உங்கள் உடல்நிலையை (எ.கா. ஆஸ்துமா, கர்ப்பம்) சொல்லுங்கள்."), self._cond_suggestions())
        r = _latest(self.loc)
        if r is None:
            return self.out(self.t("No reading yet for your area.", "உங்கள் பகுதிக்கு இன்னும் தரவு இல்லை."))
        age = self.user.age if self.user.age is not None else 30
        groups = [k for k, a in (("asthma", "asthma"), ("respiratory", "respiratory"), ("heart", "heart_disease"),
                                 ("pregnancy", "pregnancy")) if getattr(self.user, a, False)]
        lvl = risk_level_for(r.aqi, age, **_flags(groups))
        label = RISK_LABELS[lvl]
        names = ", ".join(COND_NAME[g][self.ta] for g in groups) or self.t("no listed conditions", "குறிப்பிட்ட நோய்கள் இல்லை")
        lines = [self.t(f"Hi {self.user.name}! In {self.loc.name} the AQI is {r.aqi:.0f}.",
                        f"{self.user.name}, {self.loc.name}-ல் AQI {r.aqi:.0f}."),
                 self.t(f"Your profile: age {age}, {names}.", f"உங்கள் சுயவிவரம்: வயது {age}, {names}."),
                 self.t(f"Your risk level: {label}.", f"உங்கள் ஆபத்து நிலை: {_risk_ta(label)}.")]
        primary = groups[0] if groups else ("child" if age < 13 else "elder" if age >= 65 else "healthy")
        lines.append(_advice_for_aqi(r.aqi, primary, self.ta))
        lines.append(DISCLAIMER[self.ta])
        return self.out("\n".join(lines))

    def mask(self):
        return self.out(self.t(
            "Masks:\n• AQI above 100: an N95 / FFP2 mask helps. Cloth and surgical masks do not stop fine PM2.5.\n"
            "• The mask must fit tightly over nose and chin.\n• Sensitive people (asthma, heart, pregnancy, elderly, "
            "children): wear it from AQI 100. Healthy adults: from AQI 200.\n• Replace when damp or dirty. "
            "Children need small child-size masks.",
            "முகக்கவசம்:\n• AQI 100-க்கு மேல் N95 / FFP2 முகக்கவசம் உதவும். துணி, சர்ஜிக்கல் மாஸ்க் நுண் PM2.5-ஐத் தடுக்காது.\n"
            "• மூக்கு, தாடையை இறுக்கமாக மூட வேண்டும்.\n• உணர்திறன் உள்ளவர்கள் (ஆஸ்துமா, இதயம், கர்ப்பம், முதியோர், குழந்தைகள்) "
            "AQI 100 முதல் அணியுங்கள். ஆரோக்கியமான பெரியவர்கள் AQI 200 முதல்.\n• ஈரமானால் அல்லது அழுக்கானால் மாற்றுங்கள். "
            "குழந்தைகளுக்கு சிறிய அளவு மாஸ்க் வேண்டும்."))

    def exercise(self):
        r = _latest(self.loc)
        now = ""
        if r is not None:
            now = self.t(f"Right now in {self.loc.name} the AQI is {r.aqi:.0f}: ", f"இப்போது {self.loc.name}-ல் AQI {r.aqi:.0f}: ") + \
                _advice_for_aqi(r.aqi, "healthy", self.ta) + "\n\n"
        return self.out(now + self.t(
            "Exercise guide:\n• AQI 0–100: exercise outdoors normally.\n• 101–150: lighter activity, shorter time. "
            "Sensitive people exercise indoors.\n• 151–200: move workouts indoors.\n• 200+: no outdoor exercise.\n"
            "Best time is usually early morning after rain or late evening away from traffic.",
            "உடற்பயிற்சி வழிகாட்டி:\n• AQI 0–100: வெளியே சாதாரணமாகச் செய்யலாம்.\n• 101–150: லேசான பயிற்சி, குறைந்த நேரம். "
            "உணர்திறன் உள்ளவர்கள் வீட்டுக்குள் செய்யவும்.\n• 151–200: பயிற்சியை வீட்டுக்குள் மாற்றுங்கள்.\n• 200-க்கு மேல்: வெளியே பயிற்சி வேண்டாம்.\n"
            "மழைக்குப் பின் அதிகாலை அல்லது போக்குவரத்து இல்லாத மாலை நேரம் சிறந்தது."))

    def indoor(self):
        return self.out(self.t(
            "Indoor air tips:\n• On high-AQI days keep windows and doors closed, especially in traffic hours.\n"
            "• Ventilate when AQI is low (often after rain or at midday).\n• A HEPA air purifier helps in bedrooms.\n"
            "• Avoid burning incense, mosquito coils, and smoking indoors.\n• Wet-mop instead of dry sweeping to avoid dust.\n"
            "• Indoor plants help a little but do not replace a purifier.",
            "வீட்டுக்குள் காற்று குறிப்புகள்:\n• AQI அதிகமான நாட்களில் ஜன்னல், கதவுகளை மூடி வையுங்கள், குறிப்பாக போக்குவரத்து நேரத்தில்.\n"
            "• AQI குறைவாக உள்ள நேரத்தில் (மழைக்குப் பின் அல்லது மதியம்) காற்றோட்டம் விடுங்கள்.\n• படுக்கையறையில் HEPA ப்யூரிஃபயர் உதவும்.\n"
            "• ஊதுபத்தி, கொசு சுருள், வீட்டுக்குள் புகைப்பிடித்தலைத் தவிர்க்கவும்.\n• தூசி எழாமல் ஈரத்துணியால் துடையுங்கள்.\n"
            "• வீட்டுச் செடிகள் சிறிது உதவும், ஆனால் ப்யூரிஃபயருக்கு மாற்று அல்ல."))

    def pollutants(self):
        return self.out(self.t(
            "Pollutants we track:\n• PM2.5: very fine dust that enters lungs and blood. Biggest health risk.\n"
            "• PM10: coarse dust and smoke. Irritates nose, throat, eyes.\n• NO₂: from vehicles. Triggers asthma.\n"
            "• SO₂: from industry and fuel. Irritates airways.\n• CO: from incomplete burning. Reduces oxygen in blood.\n"
            "• O₃ (ozone): sunny-day gas. Causes cough and chest pain.\n"
            "The AQI shown is the highest sub-index among them (CPCB method).",
            "நாங்கள் கண்காணிக்கும் மாசுக்கள்:\n• PM2.5: நுரையீரல், இரத்தத்தில் நுழையும் மிக நுண்ணிய தூசி. மிகப்பெரிய ஆபத்து.\n"
            "• PM10: பெரிய தூசி, புகை. மூக்கு, தொண்டை, கண்களை எரிச்சலூட்டும்.\n• NO₂: வாகனப் புகை. ஆஸ்துமாவைத் தூண்டும்.\n"
            "• SO₂: தொழிற்சாலை, எரிபொருள். சுவாசப்பாதையை எரிச்சலூட்டும்.\n• CO: முழுமையாக எரியாததால் உருவாகும். இரத்தத்தில் ஆக்சிஜனைக் குறைக்கும்.\n"
            "• O₃ (ஓசோன்): வெயில் நாட்களில் உருவாகும். இருமல், நெஞ்சு வலி தரும்.\n"
            "காட்டப்படும் AQI என்பது இவற்றில் அதிகமான துணை-குறியீடு (CPCB முறை)."))

    def scale(self):
        return self.out(self.t(
            "AQI (Air Quality Index) turns pollution into one number. CPCB India scale:\n"
            "• 0–50 Good\n• 51–100 Satisfactory\n• 101–200 Moderate\n• 201–300 Poor\n• 301–400 Very Poor\n• 401–500 Severe\n"
            "The higher the number, the greater the health risk.",
            "AQI (காற்றுத் தரக் குறியீடு) மாசை ஒரே எண்ணாகக் காட்டுகிறது. இந்திய CPCB அளவு:\n"
            "• 0–50 நல்லது\n• 51–100 திருப்தி\n• 101–200 மிதமானது\n• 201–300 மோசம்\n• 301–400 மிக மோசம்\n• 401–500 கடுமையானது\n"
            "எண் அதிகமானால் உடல்நல ஆபத்தும் அதிகம்."))

    def route(self):
        return self.out(self.t(
            "Green Route: open 'Green route' in the sidebar, choose your start and destination, and AirGuard compares "
            "the available roads by pollution exposure and recommends the cleanest one. Travel tip: avoid main traffic "
            "corridors in peak hours and wear a mask on busy roads when AQI is above 100.",
            "பசுமை பாதை: பக்கப்பட்டியில் 'Green route'-ஐத் திறந்து, தொடக்க இடம், சேரும் இடத்தைத் தேர்ந்தெடுங்கள். AirGuard "
            "சாலைகளை மாசு பாதிப்பு அடிப்படையில் ஒப்பிட்டு மிகச் சுத்தமான பாதையைப் பரிந்துரைக்கும். குறிப்பு: உச்ச நேரத்தில் "
            "முக்கிய சாலைகளைத் தவிர்க்கவும், AQI 100-க்கு மேல் நெரிசலான சாலையில் முகக்கவசம் அணியுங்கள்."))

    def app_help(self, kind):
        en = {
            "app_register": "To register: click 'Get started' on the home page, enter name, email, password, age, area and choose your health conditions (or 'None of these'). Then sign in.",
            "app_login": "To sign in use your email and password on the Sign in page. Forgot your password? Click 'Forgot password' and we e-mail a reset link valid for 1 hour.",
            "app_alert": "Alerts: open 'Alerts' or your profile and set your AQI threshold (0 turns it off; 76–100 is sensible for sensitive people, 150 for healthy adults). You then get an in-app alert plus e-mail or SMS when the AQI crosses it.",
            "app_profile": "Profile: open the dashboard, click 'Edit profile' to change age, conditions, area and alert settings. You can also change your sign-in e-mail with your current password.",
            "app_admin": "Admin: the Admin panel lets administrators add locations (coordinates are found automatically), manage users, view and retrain ML models, collect data now and set up e-mail (SMTP).",
            "app_how": "How it works: live air and weather data is collected every 10 minutes into a cloud database. A Random Forest model forecasts the AQI for 7 days, and a Decision Tree gives your personal health risk from AQI, age and conditions. Alerts and the green route use the same data.",
        }
        ta = {
            "app_register": "பதிவு செய்ய: முகப்புப் பக்கத்தில் 'Get started'-ஐ அழுத்தி பெயர், மின்னஞ்சல், கடவுச்சொல், வயது, பகுதி, உடல்நிலையை (அல்லது 'None of these') தேர்ந்தெடுத்து, பிறகு உள்நுழையுங்கள்.",
            "app_login": "உள்நுழைய மின்னஞ்சல், கடவுச்சொல் கொடுக்கவும். கடவுச்சொல் மறந்துவிட்டால் 'Forgot password' அழுத்தவும், 1 மணி நேரம் செல்லுபடியாகும் இணைப்பு மின்னஞ்சலில் வரும்.",
            "app_alert": "எச்சரிக்கை: 'Alerts' அல்லது சுயவிவரத்தில் உங்கள் AQI எல்லையை அமையுங்கள் (0 = நிறுத்தம்; உணர்திறன் உள்ளவர்களுக்கு 76–100, ஆரோக்கியமானவர்களுக்கு 150 சரி). AQI அதைத் தாண்டினால் செயலி எச்சரிக்கை, மின்னஞ்சல் அல்லது SMS வரும்.",
            "app_profile": "சுயவிவரம்: டாஷ்போர்டில் 'Edit profile'-ஐ அழுத்தி வயது, உடல்நிலை, பகுதி, எச்சரிக்கை அமைப்புகளை மாற்றலாம். தற்போதைய கடவுச்சொல்லுடன் உள்நுழை மின்னஞ்சலையும் மாற்றலாம்.",
            "app_admin": "நிர்வாகி: Admin panel-ல் இடங்களைச் சேர்க்கலாம் (ஆயத்தொலைவுகள் தானாக வரும்), பயனர்களை நிர்வகிக்கலாம், ML மாதிரிகளைப் பார்த்து மீண்டும் பயிற்றுவிக்கலாம், தரவு சேகரிக்கலாம், மின்னஞ்சல் (SMTP) அமைக்கலாம்.",
            "app_how": "எப்படி வேலை செய்கிறது: நேரடி காற்று, வானிலை தரவு 10 நிமிடத்துக்கு ஒருமுறை கிளவுட் டேட்டாபேஸில் சேமிக்கப்படுகிறது. Random Forest மாதிரி 7 நாள் AQI-ஐ கணிக்கிறது, Decision Tree AQI, வயது, உடல்நிலையிலிருந்து உங்கள் ஆபத்தைத் தருகிறது. எச்சரிக்கை, பசுமை பாதை இதே தரவைப் பயன்படுத்துகின்றன.",
        }
        return self.out((ta if self.ta else en)[kind])

    def fallback(self):
        return self.out(self.t(
            "I did not fully understand that, but I can help with: AQI or weather of any Coimbatore area, 7-day "
            "forecast, health advice for asthma, heart, lung, pregnancy, children, elderly, safe AQI limits, masks, "
            "exercise, or using this app. Try one of the suggestions below.",
            "இதை முழுமையாகப் புரிந்துகொள்ளவில்லை. நான் உதவக்கூடியவை: கோவையின் எந்தப் பகுதிக்கும் AQI அல்லது வானிலை, 7 நாள் முன்னறிவிப்பு, "
            "ஆஸ்துமா, இதயம், நுரையீரல், கர்ப்பம், குழந்தைகள், முதியோருக்கான ஆலோசனை, பாதுகாப்பான AQI, முகக்கவசம், உடற்பயிற்சி, செயலி உதவி. "
            "கீழே உள்ள பரிந்துரைகளில் ஒன்றை முயற்சிக்கவும்."))


def answer(message, lang="auto", location_id=None, user=None, config=None):
    bot = Bot(message, lang, location_id, user, config or {})
    if not bot.raw:
        return bot.greeting()
    text = bot.text
    hits = _intent_hits(text)
    groups = _find_conditions(text)
    number = _find_aqi_number(text)
    age = _find_age(text)
    if age is not None and age < 13 and "child" not in groups:
        groups.append("child")
    elif age is not None and age >= 65 and "elder" not in groups:
        groups.append("elder")
    bot.age = age

    def has(*names):
        return any(n in hits for n in names)

    # explicit, high-priority intents first
    if has("thanks") and not has("aqi", "weather") and len(text.split()) <= 4:
        return bot.thanks()
    if has("bye") and len(text.split()) <= 3:
        return bot.bye()
    if has("greeting") and len(text.split()) <= 3 and not groups:
        return bot.greeting()
    if has("about") and not groups and not has("aqi", "weather"):
        return bot.about()
    if has("myrisk") and (bot.user is not None or not groups):
        return bot.my_risk()
    if has("scale") and not groups and not number:
        return bot.scale()
    if has("pollutants"):
        return bot.pollutants()
    if has("mask"):
        return bot.mask()
    if has("best") and not has("route"):
        return bot.ranking(False)
    if has("worst"):
        return bot.ranking(True)
    if groups or (number and has("aqi", "safe")):
        if groups:
            return bot.condition_advice(groups, number)
    if has("safe") and not has("weather") and not bot.explicit_loc:
        return bot.safe_aqi()
    if has("route"):
        return bot.route()
    if has("exercise"):
        return bot.exercise()
    if has("indoor"):
        return bot.indoor()
    if has("forecast") and not has("weather"):
        return bot.forecast()
    if has("weather") and has("aqi"):
        return bot.aqi_now(with_weather=True)
    if has("weather"):
        return bot.weather()
    if has("aqi"):
        return bot.aqi_now()
    for kind in ("app_alert", "app_register", "app_login", "app_profile", "app_admin", "app_how"):
        if has(kind):
            return bot.app_help(kind)
    if bot.explicit_loc:
        return bot.aqi_now(with_weather=True)
    if has("greeting"):
        return bot.greeting()
    if has("thanks"):
        return bot.thanks()
    if has("bye"):
        return bot.bye()
    return bot.fallback()
