"""Database models."""
from datetime import datetime, timezone

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db


def utcnow():
    """Naive UTC timestamp (stored consistently across SQLite and MySQL)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default="user", nullable=False)  # user | admin
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    age = db.Column(db.Integer)
    gender = db.Column(db.String(20))
    asthma = db.Column(db.Boolean, default=False, nullable=False)
    respiratory = db.Column(db.Boolean, default=False, nullable=False)
    heart_disease = db.Column(db.Boolean, default=False, nullable=False)
    pregnancy = db.Column(db.Boolean, default=False, nullable=False)
    other_conditions = db.Column(db.Text, default="", nullable=False)

    default_location_id = db.Column(db.Integer, db.ForeignKey("locations.id"))
    alert_threshold = db.Column(db.Integer, default=100, nullable=False)
    notify_email = db.Column(db.Boolean, default=False, nullable=False)
    phone = db.Column(db.String(20))
    notify_sms = db.Column(db.Boolean, default=False, nullable=False)

    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    last_login_at = db.Column(db.DateTime)

    default_location = db.relationship("Location", foreign_keys=[default_location_id])

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_admin(self):
        return self.role == "admin"

    def to_dict(self, private=False):
        data = {
            "id": self.id,
            "name": self.name,
            "role": self.role,
            "age": self.age,
            "gender": self.gender,
            "asthma": self.asthma,
            "respiratory": self.respiratory,
            "heart_disease": self.heart_disease,
            "pregnancy": self.pregnancy,
            "default_location_id": self.default_location_id,
            "alert_threshold": self.alert_threshold,
            "notify_email": self.notify_email,
            "notify_sms": self.notify_sms,
            "created_at": self.created_at.isoformat() + "Z" if self.created_at else None,
        }
        if private:
            data["email"] = self.email
            data["phone"] = self.phone or ""
            data["other_conditions"] = self.other_conditions or ""
            data["is_active"] = self.is_active
        return data


class Location(db.Model):
    __tablename__ = "locations"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    district = db.Column(db.String(120), default="Coimbatore", nullable=False)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "district": self.district,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "active": self.active,
        }


class AqiReading(db.Model):
    __tablename__ = "aqi_readings"
    __table_args__ = (
        db.Index("ix_reading_location_time", "location_id", "recorded_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    location_id = db.Column(db.Integer, db.ForeignKey("locations.id"), nullable=False)
    recorded_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)

    aqi = db.Column(db.Float, nullable=False)  # CPCB-computed AQI
    category = db.Column(db.String(32), nullable=False)
    ow_aqi = db.Column(db.Integer)  # OpenWeather 1-5 scale (raw)

    pm25 = db.Column(db.Float)
    pm10 = db.Column(db.Float)
    co = db.Column(db.Float)  # mg/m3
    no2 = db.Column(db.Float)
    so2 = db.Column(db.Float)
    o3 = db.Column(db.Float)

    temperature = db.Column(db.Float)
    humidity = db.Column(db.Float)
    pressure = db.Column(db.Float)
    wind_speed = db.Column(db.Float)

    source = db.Column(db.String(32), default="openweather", nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    location = db.relationship("Location")

    def to_dict(self):
        return {
            "id": self.id,
            "location_id": self.location_id,
            "recorded_at": self.recorded_at.isoformat() + "Z",
            "aqi": round(self.aqi, 1),
            "category": self.category,
            "ow_aqi": self.ow_aqi,
            "pm25": self.pm25,
            "pm10": self.pm10,
            "co": self.co,
            "no2": self.no2,
            "so2": self.so2,
            "o3": self.o3,
            "temperature": self.temperature,
            "humidity": self.humidity,
            "pressure": self.pressure,
            "wind_speed": self.wind_speed,
            "source": self.source,
        }


class Forecast(db.Model):
    __tablename__ = "forecasts"
    __table_args__ = (
        db.Index("ix_forecast_location_date", "location_id", "target_date"),
    )

    id = db.Column(db.Integer, primary_key=True)
    location_id = db.Column(db.Integer, db.ForeignKey("locations.id"), nullable=False)
    generated_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    target_date = db.Column(db.Date, nullable=False)
    predicted_aqi = db.Column(db.Float, nullable=False)
    lower_bound = db.Column(db.Float)
    upper_bound = db.Column(db.Float)
    category = db.Column(db.String(32), nullable=False)
    model_version = db.Column(db.String(64))
    data_source = db.Column(db.String(64))

    location = db.relationship("Location")

    def to_dict(self):
        return {
            "date": self.target_date.isoformat(),
            "predicted_aqi": round(self.predicted_aqi, 1),
            "lower_bound": round(self.lower_bound, 1) if self.lower_bound is not None else None,
            "upper_bound": round(self.upper_bound, 1) if self.upper_bound is not None else None,
            "category": self.category,
            "model_version": self.model_version,
            "data_source": self.data_source,
            "generated_at": self.generated_at.isoformat() + "Z",
        }


class Alert(db.Model):
    __tablename__ = "alerts"
    __table_args__ = (
        db.Index("ix_alert_user_time", "user_id", "created_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    location_id = db.Column(db.Integer, db.ForeignKey("locations.id"))
    aqi = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(32), nullable=False)
    risk_label = db.Column(db.String(32), nullable=False)
    message = db.Column(db.Text, nullable=False)
    email_sent = db.Column(db.Boolean, default=False, nullable=False)
    sms_sent = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    read_at = db.Column(db.DateTime)

    user = db.relationship("User")
    location = db.relationship("Location")

    def to_dict(self):
        return {
            "id": self.id,
            "user_id": self.user_id,
            "location_id": self.location_id,
            "location_name": self.location.name if self.location else None,
            "aqi": round(self.aqi, 1),
            "category": self.category,
            "risk_label": self.risk_label,
            "message": self.message,
            "email_sent": self.email_sent,
            "sms_sent": self.sms_sent,
            "read": self.read_at is not None,
            "created_at": self.created_at.isoformat() + "Z",
        }


class ModelRegistry(db.Model):
    __tablename__ = "model_registry"

    id = db.Column(db.Integer, primary_key=True)
    model_type = db.Column(db.String(32), nullable=False)  # forecast | risk
    version = db.Column(db.String(64), nullable=False)
    algorithm = db.Column(db.String(64), nullable=False)
    trained_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    n_samples = db.Column(db.Integer)
    data_source = db.Column(db.String(64))
    metrics = db.Column(db.JSON)
    artifact_path = db.Column(db.String(512))
    artifact_blob = db.Column(db.LargeBinary().with_variant(db.LargeBinary(length=2**26), "mysql"))
    active = db.Column(db.Boolean, default=True, nullable=False)

    def to_dict(self):
        return {
            "id": self.id,
            "model_type": self.model_type,
            "version": self.version,
            "algorithm": self.algorithm,
            "trained_at": self.trained_at.isoformat() + "Z",
            "n_samples": self.n_samples,
            "data_source": self.data_source,
            "metrics": self.metrics,
            "active": self.active,
        }


class SystemSetting(db.Model):
    __tablename__ = "system_settings"

    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.Text, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class RouteQuery(db.Model):
    """Stored green-route calculations for admin analytics (optional history)."""

    __tablename__ = "route_queries"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    origin_name = db.Column(db.String(120))
    destination_name = db.Column(db.String(120))
    recommended_exposure = db.Column(db.Float)
    routes_count = db.Column(db.Integer)
    provider = db.Column(db.String(32))
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
