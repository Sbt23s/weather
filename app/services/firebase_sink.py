"""Optional Firebase Firestore cloud sink (REST API + service account auth).

When FIREBASE_CREDENTIALS_PATH and FIREBASE_PROJECT_ID are set, each stored
AQI reading is mirrored to the Firestore collection `aqi_readings`.
Small, dependency-light alternative to firebase-admin: uses google-auth and
the Firestore REST API.
"""
from __future__ import annotations

import logging
import threading

import requests

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_cached_creds = None
_cached_path = None


def is_configured(config):
    return bool(config.get("FIREBASE_CREDENTIALS_PATH") and config.get("FIREBASE_PROJECT_ID"))


def _to_firestore_value(value):
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": str(value)}


def push_reading(reading_dict, config):
    """Mirror a reading to Firestore. Never raises; returns True on success."""
    if not is_configured(config):
        return False
    try:
        from google.auth.transport.requests import Request as GoogleRequest
        from google.oauth2 import service_account

        creds_path = config["FIREBASE_CREDENTIALS_PATH"]
        global _cached_creds, _cached_path
        with _lock:
            if _cached_creds is None or _cached_path != creds_path:
                _cached_creds = service_account.Credentials.from_service_account_file(
                    creds_path, scopes=["https://www.googleapis.com/auth/datastore"]
                )
                _cached_path = creds_path
            creds = _cached_creds
        if not creds.valid:
            creds.refresh(GoogleRequest())

        project = config["FIREBASE_PROJECT_ID"]
        doc_id = f"loc{reading_dict['location_id']}_{reading_dict['id']}"
        url = (
            f"https://firestore.googleapis.com/v1/projects/{project}"
            f"/databases/(default)/documents/aqi_readings?documentId={doc_id}"
        )
        fields = {k: _to_firestore_value(v) for k, v in reading_dict.items()}
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"},
            json={"fields": fields},
            timeout=8,
        )
        if resp.status_code >= 400:
            logger.warning("Firestore mirror failed (%s): %s", resp.status_code, resp.text[:200])
            return False
        return True
    except Exception as exc:  # never break collection because of the mirror
        logger.warning("Firestore mirror error: %s", exc)
        return False
