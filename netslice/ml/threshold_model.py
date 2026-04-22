# netslice/ml/threshold_model.py

import numpy as np
import sqlite3
from dataclasses import dataclass


@dataclass
class LearnedThresholds:
    threshold_mbps: float
    drop_rate_ceiling: float
    latency_ceiling_ms: float
    fail_strikes: int
    recovery_strikes: int
    anomaly_k: float
    switch_confidence_threshold: float


class ThresholdModel:
    def __init__(self, db_path: str = "netslice_history.db"):
        self.db_path = db_path
        self.window_size = 200
        self.min_samples = 10

    def get_thresholds(self, nssai: str, hour: int) -> LearnedThresholds:
        samples = self._fetch_samples(nssai, hour)
        if len(samples) < self.min_samples:
            return self._fallback()

        bw   = np.array([s["throughput_mbps"] for s in samples])
        drop = np.array([s["drop_rate"] for s in samples])
        lat  = np.array([s["latency_ms"] for s in samples])
        k    = self._learn_anomaly_k(nssai)

        return LearnedThresholds(
            threshold_mbps              = float(np.mean(bw)   - k * np.std(bw)),
            drop_rate_ceiling           = float(np.mean(drop)  + k * np.std(drop)),
            latency_ceiling_ms          = float(np.mean(lat)   + k * np.std(lat)),
            fail_strikes                = self._learn_fail_strikes(nssai),
            recovery_strikes            = 5,
            anomaly_k                   = k,
            switch_confidence_threshold = 0.65,
        )

    def _fallback(self) -> LearnedThresholds:
        """Fallback thresholds tuned for the synthetic KPI ranges:
           throughput: 0.5–8.0 Mbps  → breach below 3.0
           drop_rate:  0.001–0.05    → breach above 0.03
           latency:    10–80 ms      → breach above 55 ms
        These ensure breaches fire often enough for the agent
        to demonstrate slice-switching while KPI history builds up.
        """
        return LearnedThresholds(
            threshold_mbps=3.0, drop_rate_ceiling=0.03,
            latency_ceiling_ms=55.0, fail_strikes=3,
            recovery_strikes=5, anomaly_k=2.0,
            switch_confidence_threshold=0.65,
        )

    def _fetch_samples(self, nssai: str, hour: int) -> list[dict]:
        conn = sqlite3.connect(self.db_path)
        rows = conn.execute("""
            SELECT throughput_mbps, drop_rate, latency_ms FROM kpi_history
            WHERE nssai = ? AND hour_of_day = ?
            ORDER BY timestamp DESC LIMIT ?
        """, (nssai, hour, self.window_size)).fetchall()
        conn.close()
        return [{"throughput_mbps": r[0], "drop_rate": r[1], "latency_ms": r[2]} for r in rows]

    def _learn_anomaly_k(self, nssai: str) -> float:
        conn = sqlite3.connect(self.db_path)
        outcomes = conn.execute("""
            SELECT was_false_positive, was_false_negative, k_used
            FROM switch_outcomes WHERE nssai = ?
            ORDER BY timestamp DESC LIMIT 100
        """, (nssai,)).fetchall()
        conn.close()

        if len(outcomes) < 20:
            return 2.0

        best_k, best_loss = 2.0, float("inf")
        for k in np.arange(1.0, 3.5, 0.25):
            fp = sum(1 for o in outcomes if o[0] and abs(o[2] - k) < 0.15)
            fn = sum(1 for o in outcomes if o[1] and abs(o[2] - k) < 0.15)
            loss = fp * 2 + fn
            if loss < best_loss:
                best_loss, best_k = loss, k
        return best_k

    def _learn_fail_strikes(self, nssai: str) -> int:
        conn = sqlite3.connect(self.db_path)
        rows = conn.execute("""
            SELECT fail_strikes_used, switch_was_correct FROM switch_outcomes
            WHERE nssai = ? ORDER BY timestamp DESC LIMIT 200
        """, (nssai,)).fetchall()
        conn.close()

        if len(rows) < 30:
            return 3

        from collections import defaultdict
        groups = defaultdict(list)
        for strikes, correct in rows:
            groups[strikes].append(correct)

        for strikes in sorted(groups.keys()):
            if np.mean(groups[strikes]) >= 0.90:
                return int(strikes)
        return 3
