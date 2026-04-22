# netslice/monitor/state_machine.py

from netslice.ml.threshold_model import ThresholdModel
from netslice.ml.switch_classifier import SwitchClassifier
from datetime import datetime
from dataclasses import dataclass


@dataclass
class KpiSample:
    nssai: str
    throughput_mbps: float
    drop_rate: float
    latency_ms: float
    pdu_session_count: int


@dataclass
class SwitchEvent:
    trigger_sample: KpiSample
    current_nssai: str
    breach_type: str
    breach_duration_s: float
    consecutive_failures: int
    switch_confidence: float
    learned_thresholds: dict


class SwitchStateMachine:
    def __init__(self, db_path: str = "netslice_history.db"):
        self.threshold_model    = ThresholdModel(db_path=db_path)
        self.switch_classifier  = SwitchClassifier()
        self.switch_classifier.load_if_exists()
        self.fail_count         = 0
        self.recovery_count     = 0

    def tick(self, sample: KpiSample) -> SwitchEvent | None:
        hour       = datetime.now().hour
        thresholds = self.threshold_model.get_thresholds(sample.nssai, hour)

        breaching = (
            sample.throughput_mbps < thresholds.threshold_mbps or
            sample.drop_rate       > thresholds.drop_rate_ceiling or
            sample.latency_ms      > thresholds.latency_ceiling_ms
        )

        if breaching:
            self.fail_count     += 1
            self.recovery_count  = 0

            if self.fail_count >= thresholds.fail_strikes:
                features = {
                    "throughput_deviation":  (sample.throughput_mbps - thresholds.threshold_mbps),
                    "drop_rate_deviation":   (sample.drop_rate - thresholds.drop_rate_ceiling),
                    "latency_deviation":     (sample.latency_ms - thresholds.latency_ceiling_ms),
                    "hour_of_day":           hour,
                    "consecutive_fail_count": self.fail_count,
                    "slice_load_ratio":      sample.pdu_session_count / 100,
                }
                confidence = self.switch_classifier.predict_proba(features)

                if confidence >= thresholds.switch_confidence_threshold:
                    return SwitchEvent(
                        trigger_sample       = sample,
                        current_nssai        = sample.nssai,
                        breach_type          = self._identify_breach(sample, thresholds),
                        breach_duration_s    = self.fail_count * 8,
                        consecutive_failures = self.fail_count,
                        switch_confidence    = confidence,
                        learned_thresholds   = thresholds.__dict__,
                    )
        else:
            self.recovery_count += 1
            self.fail_count      = 0

        return None

    def _identify_breach(self, sample, thresholds) -> str:
        """Identify which KPI breached the threshold."""
        breaches = []
        if sample.throughput_mbps < thresholds.threshold_mbps:
            breaches.append("throughput")
        if sample.drop_rate > thresholds.drop_rate_ceiling:
            breaches.append("drop_rate")
        if sample.latency_ms > thresholds.latency_ceiling_ms:
            breaches.append("latency")
        return "+".join(breaches) if breaches else "unknown"
