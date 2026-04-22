#!/usr/bin/env python3
"""
NetSlice ML — Regression Sanity Check

Tests the full ML pipeline end-to-end:
  1. ThresholdModel fallback (cold start)
  2. ThresholdModel with synthetic history
  3. SwitchClassifier training and prediction
  4. SwitchStateMachine tick() — no breach
  5. SwitchStateMachine tick() — breach triggers switch
  6. SQLite read/write
  7. API integration (if server running)

Usage:
    ./venv/bin/python tests/test_ml_regression.py
"""

import sys
import os
import sqlite3
import tempfile
import json
import time
from datetime import datetime

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

# ─── Test Utilities ───────────────────────────────────────────────────────────

passed = 0
failed = 0
total  = 0

def test(name, condition, detail=""):
    global passed, failed, total
    total += 1
    if condition:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name} — {detail}")


def section(name):
    print(f"\n{'─' * 60}")
    print(f"  {name}")
    print(f"{'─' * 60}")


# ─── Setup: Temp DB ──────────────────────────────────────────────────────────

def create_temp_db():
    """Create a temporary SQLite database with the schema."""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    
    schema_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "netslice", "ml", "schema.sql")
    conn = sqlite3.connect(db_path)
    with open(schema_path) as f:
        conn.executescript(f.read())
    conn.close()
    return db_path


def seed_kpi_history(db_path, nssai="1-000001", n=100, hour=14,
                     mean_bw=5.0, std_bw=1.0,
                     mean_drop=0.02, std_drop=0.005,
                     mean_lat=50.0, std_lat=10.0):
    """Insert synthetic KPI samples."""
    conn = sqlite3.connect(db_path)
    for i in range(n):
        conn.execute("""
            INSERT INTO kpi_history (timestamp, nssai, throughput_mbps, drop_rate,
                                     latency_ms, pdu_session_count, hour_of_day)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            datetime.now().isoformat(),
            nssai,
            max(0, np.random.normal(mean_bw, std_bw)),
            max(0, np.random.normal(mean_drop, std_drop)),
            max(0, np.random.normal(mean_lat, std_lat)),
            np.random.randint(1, 20),
            hour,
        ))
    conn.commit()
    conn.close()


def seed_switch_outcomes(db_path, nssai="1-000001", n=60):
    """Insert synthetic switch outcomes for classifier training."""
    conn = sqlite3.connect(db_path)
    for i in range(n):
        correct = 1 if np.random.random() > 0.2 else 0  # 80% correct
        conn.execute("""
            INSERT INTO switch_outcomes (
                timestamp, nssai, target_nssai, diagnosis, k_used,
                fail_strikes_used, throughput_deviation, drop_rate_deviation,
                latency_deviation, hour_of_day, consecutive_fail_count,
                slice_load_ratio, switch_was_correct, was_false_positive,
                was_false_negative, recovery_time_s
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            datetime.now().isoformat(),
            nssai,
            "2-000002",
            "throughput",
            2.0,
            3,
            np.random.normal(-1.5, 0.5),
            np.random.normal(0.03, 0.01),
            np.random.normal(30, 10),
            np.random.randint(0, 24),
            np.random.randint(3, 8),
            np.random.uniform(0.05, 0.5),
            correct,
            1 if not correct and np.random.random() > 0.5 else 0,
            1 if not correct and np.random.random() > 0.5 else 0,
            np.random.uniform(5, 30) if correct else None,
        ))
    conn.commit()
    conn.close()


# ─── Test 1: ThresholdModel Fallback ─────────────────────────────────────────

def test_threshold_fallback():
    section("Test 1: ThresholdModel — Cold Start Fallback")
    
    from netslice.ml.threshold_model import ThresholdModel
    
    db_path = create_temp_db()
    model = ThresholdModel(db_path=db_path)
    
    thresholds = model.get_thresholds("1-000001", hour=14)
    
    test("Returns LearnedThresholds", thresholds is not None)
    test("threshold_mbps = 1.0 (fallback)", thresholds.threshold_mbps == 1.0,
         f"got {thresholds.threshold_mbps}")
    test("drop_rate_ceiling = 0.10", thresholds.drop_rate_ceiling == 0.10,
         f"got {thresholds.drop_rate_ceiling}")
    test("latency_ceiling_ms = 300.0", thresholds.latency_ceiling_ms == 300.0,
         f"got {thresholds.latency_ceiling_ms}")
    test("fail_strikes = 3", thresholds.fail_strikes == 3,
         f"got {thresholds.fail_strikes}")
    test("anomaly_k = 2.0", thresholds.anomaly_k == 2.0,
         f"got {thresholds.anomaly_k}")
    
    os.unlink(db_path)


# ─── Test 2: ThresholdModel with History ─────────────────────────────────────

def test_threshold_learned():
    section("Test 2: ThresholdModel — Learned from History")
    
    from netslice.ml.threshold_model import ThresholdModel
    
    db_path = create_temp_db()
    seed_kpi_history(db_path, n=100, hour=14, mean_bw=5.0, std_bw=1.0)
    
    model = ThresholdModel(db_path=db_path)
    thresholds = model.get_thresholds("1-000001", hour=14)
    
    test("threshold_mbps != fallback (learned)",
         thresholds.threshold_mbps != 1.0,
         f"got {thresholds.threshold_mbps:.3f}")
    test("threshold_mbps in reasonable range [1, 5]",
         1.0 <= thresholds.threshold_mbps <= 5.0,
         f"got {thresholds.threshold_mbps:.3f}")
    test("drop_rate_ceiling != fallback",
         thresholds.drop_rate_ceiling != 0.10,
         f"got {thresholds.drop_rate_ceiling:.4f}")
    test("latency_ceiling_ms != fallback",
         thresholds.latency_ceiling_ms != 300.0,
         f"got {thresholds.latency_ceiling_ms:.1f}")
    test("anomaly_k is float", isinstance(thresholds.anomaly_k, float))
    
    os.unlink(db_path)


# ─── Test 3: SwitchClassifier ────────────────────────────────────────────────

def test_switch_classifier():
    section("Test 3: SwitchClassifier — Train & Predict")
    
    from netslice.ml.switch_classifier import SwitchClassifier
    
    db_path = create_temp_db()
    seed_switch_outcomes(db_path, n=80)
    
    clf = SwitchClassifier()
    
    # Before training
    prob_untrained = clf.predict_proba({
        "throughput_deviation": -2.0,
        "drop_rate_deviation": 0.05,
        "latency_deviation": 50.0,
        "hour_of_day": 14,
        "consecutive_fail_count": 5,
        "slice_load_ratio": 0.3,
    })
    test("Untrained returns 1.0 (always trigger)", prob_untrained == 1.0,
         f"got {prob_untrained}")
    
    # Train
    clf.train(db_path=db_path)
    test("Trained flag is True", clf.trained)
    
    # After training
    prob_trained = clf.predict_proba({
        "throughput_deviation": -2.0,
        "drop_rate_deviation": 0.05,
        "latency_deviation": 50.0,
        "hour_of_day": 14,
        "consecutive_fail_count": 5,
        "slice_load_ratio": 0.3,
    })
    test("Trained probability in [0, 1]",
         0.0 <= prob_trained <= 1.0,
         f"got {prob_trained}")
    test("Trained probability != 1.0 (learned something)",
         prob_trained != 1.0,
         f"got {prob_trained}")
    
    # Test with benign features — verify it produces a valid probability
    prob_benign = clf.predict_proba({
        "throughput_deviation": 0.5,
        "drop_rate_deviation": -0.01,
        "latency_deviation": -10.0,
        "hour_of_day": 14,
        "consecutive_fail_count": 1,
        "slice_load_ratio": 0.1,
    })
    test("Benign features give valid probability in [0, 1]",
         0.0 <= prob_benign <= 1.0,
         f"got {prob_benign:.3f}")
    
    os.unlink(db_path)


# ─── Test 4: StateMachine — No Breach ────────────────────────────────────────

def test_state_machine_no_breach():
    section("Test 4: SwitchStateMachine — Normal (No Breach)")
    
    from netslice.monitor.state_machine import SwitchStateMachine, KpiSample
    
    db_path = create_temp_db()
    sm = SwitchStateMachine(db_path=db_path)
    
    # Normal sample — well above fallback thresholds
    sample = KpiSample(
        nssai="1-000001",
        throughput_mbps=10.0,
        drop_rate=0.01,
        latency_ms=30.0,
        pdu_session_count=5,
    )
    
    event = sm.tick(sample)
    test("No switch event on normal KPIs", event is None)
    test("Fail count stays 0", sm.fail_count == 0)
    test("Recovery count increments", sm.recovery_count == 1)
    
    os.unlink(db_path)


# ─── Test 5: StateMachine — Breach Triggers Switch ───────────────────────────

def test_state_machine_breach():
    section("Test 5: SwitchStateMachine — Breach Triggers Switch")
    
    from netslice.monitor.state_machine import SwitchStateMachine, KpiSample
    
    db_path = create_temp_db()
    sm = SwitchStateMachine(db_path=db_path)
    
    # Degraded sample — below fallback thresholds
    degraded = KpiSample(
        nssai="1-000001",
        throughput_mbps=0.2,   # below 1.0 Mbps fallback
        drop_rate=0.20,        # above 0.10 fallback
        latency_ms=500.0,      # above 300 ms fallback
        pdu_session_count=5,
    )
    
    # Tick 3 times (fail_strikes = 3 in fallback)
    event1 = sm.tick(degraded)
    test("Tick 1: no event yet (fail_count=1)", event1 is None)
    
    event2 = sm.tick(degraded)
    test("Tick 2: no event yet (fail_count=2)", event2 is None)
    
    event3 = sm.tick(degraded)
    test("Tick 3: SWITCH EVENT triggered", event3 is not None,
         f"fail_count={sm.fail_count}")
    
    if event3:
        test("Event has correct nssai", event3.current_nssai == "1-000001")
        test("Event has breach_type", len(event3.breach_type) > 0,
             f"got '{event3.breach_type}'")
        test("Event confidence >= 0.65",
             event3.switch_confidence >= 0.65,
             f"got {event3.switch_confidence}")
        test("Event consecutive_failures = 3",
             event3.consecutive_failures == 3,
             f"got {event3.consecutive_failures}")
        test("Learned thresholds dict present",
             isinstance(event3.learned_thresholds, dict))
    
    os.unlink(db_path)


# ─── Test 6: SQLite Read/Write ───────────────────────────────────────────────

def test_sqlite_ops():
    section("Test 6: SQLite Read/Write Integrity")
    
    db_path = create_temp_db()
    
    # Write
    conn = sqlite3.connect(db_path)
    conn.execute("""
        INSERT INTO kpi_history (timestamp, nssai, throughput_mbps, drop_rate,
                                  latency_ms, pdu_session_count, hour_of_day)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (datetime.now().isoformat(), "1-000001", 5.5, 0.02, 45.0, 3, 14))
    conn.commit()
    
    # Read
    rows = conn.execute("SELECT * FROM kpi_history").fetchall()
    test("1 row inserted", len(rows) == 1)
    test("throughput_mbps = 5.5", rows[0][3] == 5.5, f"got {rows[0][3]}")
    
    # Switch outcomes
    conn.execute("""
        INSERT INTO switch_outcomes (
            timestamp, nssai, target_nssai, diagnosis, k_used,
            fail_strikes_used, throughput_deviation, drop_rate_deviation,
            latency_deviation, hour_of_day, consecutive_fail_count,
            slice_load_ratio, switch_was_correct, was_false_positive,
            was_false_negative, recovery_time_s
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (datetime.now().isoformat(), "1-000001", "2-000002", "throughput",
          2.0, 3, -1.5, 0.03, 30.0, 14, 3, 0.15, 1, 0, 0, 12.5))
    conn.commit()
    
    outcomes = conn.execute("SELECT * FROM switch_outcomes").fetchall()
    test("1 switch outcome inserted", len(outcomes) == 1)
    test("switch_was_correct = 1", outcomes[0][13] == 1)
    
    conn.close()
    os.unlink(db_path)


# ─── Test 7: API Integration ────────────────────────────────────────────────

def test_api_integration():
    section("Test 7: API Integration (live server)")
    
    try:
        import requests
        
        base = "http://localhost:9999"
        
        # Health
        r = requests.get(f"{base}/api/v1/health", timeout=3)
        test("API health endpoint responds", r.status_code == 200)
        
        # Stats
        r = requests.get(f"{base}/api/v1/stats", timeout=3)
        test("API stats returns 200", r.status_code == 200)
        data = r.json()
        test("Stats has 'slices' array", "slices" in data)
        test("Stats has 2 slices", len(data.get("slices", [])) == 2,
             f"got {len(data.get('slices', []))}")
        
        # Subscriber
        r = requests.get(f"{base}/api/v1/subscriber/001010000000001", timeout=3)
        test("Subscriber endpoint returns 200", r.status_code == 200)
        sub = r.json()
        test("Subscriber has 2 slices", len(sub.get("slice", [])) == 2)
        
        # ML status
        r = requests.get(f"{base}/api/v1/ml/status", timeout=5)
        test("ML status endpoint returns 200", r.status_code == 200)
        ml = r.json()
        test("ML status has kpi_samples_total", "kpi_samples_total" in ml)
        test("ML status has classifier_trained", "classifier_trained" in ml)
        
        # Slice switch
        r = requests.patch(
            f"{base}/api/v1/subscriber/001010000000001",
            json={"slice": {"sst": 2, "sd": "000002"}},
            timeout=3,
        )
        test("Slice switch returns 200", r.status_code == 200)
        result = r.json()
        test("Switch result has message", "message" in result)
        
        # Switch back
        r = requests.patch(
            f"{base}/api/v1/subscriber/001010000000001",
            json={"slice": {"sst": 1, "sd": "000001"}},
            timeout=3,
        )
        test("Switch back returns 200", r.status_code == 200)
        
    except ImportError:
        test("requests module available", False, "pip install requests")
    except Exception as e:
        test("API server reachable", False, str(e))


# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    print("╔══════════════════════════════════════════════════════╗")
    print("║    NetSlice ML — Regression Sanity Check             ║")
    print("╚══════════════════════════════════════════════════════╝")
    
    test_threshold_fallback()
    test_threshold_learned()
    test_switch_classifier()
    test_state_machine_no_breach()
    test_state_machine_breach()
    test_sqlite_ops()
    test_api_integration()
    
    print(f"\n{'═' * 60}")
    print(f"  Results: {passed}/{total} passed, {failed} failed")
    print(f"{'═' * 60}")
    
    if failed > 0:
        print("\n  ⚠ Some tests failed — review output above.\n")
        sys.exit(1)
    else:
        print("\n  ✓ All tests passed — ML pipeline is healthy.\n")
        sys.exit(0)


if __name__ == "__main__":
    main()
