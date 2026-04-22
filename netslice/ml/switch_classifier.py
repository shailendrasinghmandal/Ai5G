# netslice/ml/switch_classifier.py

import numpy as np
import sqlite3
import joblib
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler


class SwitchClassifier:
    def __init__(self):
        self.model   = LogisticRegression(C=1.0, max_iter=500)
        self.scaler  = StandardScaler()
        self.trained = False

    def train(self, db_path: str = "netslice_history.db"):
        conn = sqlite3.connect(db_path)
        rows = conn.execute("""
            SELECT throughput_deviation, drop_rate_deviation, latency_deviation,
                   hour_of_day, consecutive_fail_count, slice_load_ratio,
                   switch_was_correct
            FROM switch_outcomes
        """).fetchall()
        conn.close()

        if len(rows) < 50:
            return

        X = np.array([r[:6] for r in rows])
        y = np.array([r[6]  for r in rows])
        self.scaler.fit(X)
        self.model.fit(self.scaler.transform(X), y)
        self.trained = True
        joblib.dump((self.model, self.scaler), "switch_classifier.pkl")

    def load_if_exists(self, path: str = "switch_classifier.pkl"):
        try:
            self.model, self.scaler = joblib.load(path)
            self.trained = True
        except FileNotFoundError:
            pass

    def predict_proba(self, features: dict) -> float:
        if not self.trained:
            return 1.0  # always trigger if no model yet

        X = np.array([[
            features["throughput_deviation"],
            features["drop_rate_deviation"],
            features["latency_deviation"],
            features["hour_of_day"],
            features["consecutive_fail_count"],
            features["slice_load_ratio"],
        ]])
        return float(self.model.predict_proba(self.scaler.transform(X))[0][1])
