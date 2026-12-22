"""Personalized health risk classifier.

A Decision Tree Classifier learns a transparent risk matrix built from
CPCB/WHO-style guidance. Inputs: current AQI, age and health conditions.
Output: Low / Moderate / High / Very High risk + advice.

NOTE: This is a screening aid, NOT a medical diagnosis.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, classification_report
from sklearn.model_selection import train_test_split
from sklearn.tree import DecisionTreeClassifier, export_text

RISK_LABELS = ["Low", "Moderate", "High", "Very High"]
FEATURES = ["aqi", "age", "asthma", "respiratory", "heart_disease", "pregnancy"]
DISCLAIMER = ("This risk level is a screening guide from CPCB/WHO-based rules learned by a "
              "machine learning model. It is not a medical diagnosis. Follow your doctor's advice.")
ARTIFACT_NAME = "risk_latest.joblib"


def risk_level_for(aqi, age, asthma=False, respiratory=False, heart_disease=False, pregnancy=False):
    """Guidance matrix used to label training data (CPCB/WHO-style screening).

    Base risk from AQI:
        0-100 -> Low, 101-200 -> Moderate, 201-300 -> High, 301+ -> Very High
    Adjustments:
        +1 level for sensitive conditions when AQI > 50 (asthma, respiratory,
           heart disease, pregnancy).
        +1 level for children under 13 and adults 65+ when AQI > 100.
    Examples at AQI 160: healthy adult -> Moderate, asthma -> High, child -> High.
    """
    aqi = max(0.0, float(aqi))
    age = int(age) if age is not None else 30

    if aqi <= 100:
        level = 0
    elif aqi <= 200:
        level = 1
    elif aqi <= 300:
        level = 2
    else:
        level = 3

    sensitive = bool(asthma or respiratory or heart_disease or pregnancy)
    child_or_elder = age < 13 or age >= 65
    if sensitive and aqi > 50:
        level += 1
    if child_or_elder and aqi > 100:
        level += 1
    return min(3, level)


def build_training_data():
    rows = []
    ages = list(range(1, 21)) + list(range(20, 41, 5)) + [50, 60, 65, 70, 75, 80, 85, 90]
    aqi_values = list(range(5, 501, 5))
    for aqi in aqi_values:
        for age in ages:
            for mask in range(16):
                asthma = bool(mask & 1)
                respiratory = bool(mask & 2)
                heart = bool(mask & 4)
                pregnancy = bool(mask & 8)
                rows.append({
                    "aqi": aqi,
                    "age": age,
                    "asthma": int(asthma),
                    "respiratory": int(respiratory),
                    "heart_disease": int(heart),
                    "pregnancy": int(pregnancy),
                    "target": risk_level_for(aqi, age, asthma, respiratory, heart, pregnancy),
                })
    return pd.DataFrame(rows)


def describe_person(age, conditions):
    """e.g. 'an older adult (89) with asthma and heart disease'."""
    if age is None:
        who = "an adult"
    elif age < 13:
        who = f"a child ({age})"
    elif age >= 65:
        who = f"an older adult ({age})"
    else:
        who = f"an adult ({age})"
    names = {"asthma": "asthma", "respiratory": "a respiratory condition",
             "heart_disease": "heart disease", "pregnancy": "pregnancy"}
    found = [names[k] for k in names if conditions.get(k)]
    if found:
        who += " with " + (found[0] if len(found) == 1 else ", ".join(found[:-1]) + " and " + found[-1])
    return who


def _advice(level, aqi, age, conditions):
    labels = [RISK_LABELS[level]]
    advice = []
    child = age is not None and age < 13
    elder = age is not None and age >= 65
    sensitive = any(conditions.get(k) for k in ("asthma", "respiratory", "heart_disease", "pregnancy"))

    if level == 0:
        advice.append("Air quality is safe for you. Normal outdoor activity is fine.")
    elif level == 1:
        if child or elder or sensitive:
            advice.append("Short outings are fine. Avoid busy roads, smoke and long exercise outdoors.")
            advice.append("Go out in the morning or after rain, when the air is usually cleaner.")
        else:
            advice.append("You can go outside. Limit long or heavy outdoor exercise and watch for symptoms.")
    elif level == 2:
        advice.append("Reduce time outdoors. Wear a well-fitted N95 mask if you must go out.")
    else:
        advice.append("Stay indoors with windows closed. Use an air purifier if you have one.")

    if level >= 1:
        if conditions.get("asthma"):
            advice.append("Asthma: carry your reliever inhaler and stop and rest if you start wheezing.")
        if conditions.get("respiratory"):
            advice.append("Respiratory condition: stay away from heavy traffic and smoky areas.")
        if conditions.get("heart_disease"):
            advice.append("Heart condition: avoid climbing stairs or walking fast outdoors; pollution adds strain on the heart.")
        if conditions.get("pregnancy"):
            advice.append("Pregnancy: avoid being outdoors during peak traffic hours.")
        if child:
            advice.append("Child: keep outdoor play short, and indoors when the air is poor.")
        if elder:
            advice.append("Older adult: have someone with you on outings and keep your medicines close.")
    if level >= 2:
        advice.append("Seek medical help if you have chest pain, wheezing or severe breathlessness.")
    if level >= 1:
        advice.append("Check the 7-day forecast below to plan safer days to go out.")
    return labels, advice


def train_risk_model():
    df = build_training_data()
    X = df[FEATURES]
    y = df["target"]
    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42, stratify=y)
    model = DecisionTreeClassifier(max_depth=10, min_samples_leaf=5, random_state=42)
    model.fit(X_train, y_train)
    preds = model.predict(X_test)
    metrics = {
        "accuracy": round(float(accuracy_score(y_test, preds)), 4),
        "test_samples": int(len(y_test)),
        "train_samples": int(len(y_train)),
        "per_class": {RISK_LABELS[i]: round(float(v), 4)
                      for i, v in enumerate(_per_class_recall(y_test, preds))},
    }
    # Refit on all data for production use
    model.fit(X, y)
    return {
        "model": model,
        "features": FEATURES,
        "classes": [RISK_LABELS[int(c)] for c in model.classes_],
        "metrics": metrics,
        "n_samples": int(len(df)),
        "feature_importances": {f: round(float(v), 4) for f, v in zip(FEATURES, model.feature_importances_)},
        "tree_rules": export_text(model, feature_names=FEATURES, max_depth=4),
    }


def _per_class_recall(y_true, y_pred):
    from sklearn.metrics import recall_score
    return recall_score(y_true, y_pred, average=None, labels=[0, 1, 2, 3], zero_division=0)


def _action(level, aqi, group, sensitive):
    """One-line headline action (Wear a Mask / Do Not Go Outside / Stay at Home)."""
    vulnerable_age = group in ("Child", "Older adult")
    if level == 0:
        return "Safe to go outside"
    if level == 1:
        if aqi >= 100:
            return "Wear a Mask"
        if vulnerable_age or sensitive:
            return "Short outings only, avoid busy roads"
        return "Go outside, avoid heavy exercise"
    if level == 2:
        if vulnerable_age:
            return "Stay at Home"
        if sensitive:
            return "Do Not Go Outside - High Risk"
        return "Wear an N95 Mask, limit time outside"
    return "Stay at Home - Very High Risk" if vulnerable_age else "Do Not Go Outside - Very High Risk"


def predict_risk(bundle, aqi, age=30, asthma=False, respiratory=False, heart_disease=False, pregnancy=False):
    features = pd.DataFrame([[float(aqi), float(age if age is not None else 30),
                               int(bool(asthma)), int(bool(respiratory)),
                               int(bool(heart_disease)), int(bool(pregnancy))]],
                            columns=FEATURES)
    level = int(bundle["model"].predict(features)[0])
    level = max(0, min(3, level))
    conditions = {"asthma": bool(asthma), "respiratory": bool(respiratory),
                  "heart_disease": bool(heart_disease), "pregnancy": bool(pregnancy)}
    _, advice = _advice(level, aqi, age, conditions)
    sensitive = bool(asthma or respiratory or heart_disease or pregnancy)
    group = "Child" if (age is not None and age < 13) else ("Older adult" if (age is not None and age >= 65) else "Adult")
    return {
        "level": level,
        "label": RISK_LABELS[level],
        "aqi": round(float(aqi), 1),
        "age": age,
        "group": group,
        "sensitive": sensitive,
        "conditions": conditions,
        "summary": f"For {describe_person(age, conditions)}, at AQI {round(float(aqi))} your risk is {RISK_LABELS[level].lower()}.",
        "action": _action(level, float(aqi), group, sensitive),
        "advice": advice,
        "disclaimer": DISCLAIMER,
    }
