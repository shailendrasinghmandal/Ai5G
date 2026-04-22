#!/usr/bin/env python3
"""
NetSlice — Full Regression Sanity Check
Tests: Backend API + ML Classifier + Agent Layer (all 3 layers)

Usage:
    GEMINI_API_KEY=test ./venv/bin/python tests/test_full_regression.py
"""

import sys, os, sqlite3, json, tempfile, time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("GEMINI_API_KEY", "test")       # stub LLM in tests
os.environ.setdefault("VALIDATION_DELAY_S", "0")      # skip 15s wait

import numpy as np
import requests

passed = failed = total = 0

def test(name, condition, detail=""):
    global passed, failed, total
    total += 1
    if condition:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}" + (f" — {detail}" if detail else ""))

def section(name):
    print(f"\n{'─'*60}\n  {name}\n{'─'*60}")

def make_db():
    fd, p = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    schema = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "netslice","ml","schema.sql")
    conn = sqlite3.connect(p)
    with open(schema) as f: conn.executescript(f.read())
    conn.close()
    return p

def seed_kpi(db, nssai="1-000001", n=100, hour=14):
    conn = sqlite3.connect(db)
    for _ in range(n):
        conn.execute("INSERT INTO kpi_history VALUES (NULL,?,?,?,?,?,?,?)",
            (datetime.now().isoformat(), nssai,
             max(0, np.random.normal(5,1)), max(0,np.random.normal(0.02,0.005)),
             max(0,np.random.normal(50,10)), np.random.randint(1,20), hour))
    conn.commit(); conn.close()

def seed_outcomes(db, nssai="1-000001", n=80):
    conn = sqlite3.connect(db)
    for _ in range(n):
        c = 1 if np.random.random()>0.2 else 0
        conn.execute("""INSERT INTO switch_outcomes VALUES
            (NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (datetime.now().isoformat(), nssai, "2-000002","throughput",2.0,3,
             np.random.normal(-1.5,0.5), np.random.normal(0.03,0.01),
             np.random.normal(30,10), np.random.randint(0,24),
             np.random.randint(3,8), np.random.uniform(0.05,0.5),
             c, 1-c, 0, 12.5 if c else None))
    conn.commit(); conn.close()

# ══════════════════════════════════════════════════════════════════════════════
# LAYER 1 — BACKEND API
# ══════════════════════════════════════════════════════════════════════════════

def test_backend():
    section("Layer 1 — Backend API")
    try:
        r = requests.get("http://localhost:9999/api/v1/health", timeout=3)
        test("Health endpoint returns 200", r.status_code == 200)
        test("Status is ok", r.json().get("status") == "ok")

        r = requests.get("http://localhost:9999/api/v1/stats", timeout=3)
        test("Stats returns 200", r.status_code == 200)
        d = r.json()
        test("Has slices array", isinstance(d.get("slices"), list))
        test("Has 2 slices", len(d.get("slices",[])) == 2,
             f"got {len(d.get('slices',[]))}")
        test("Slice 1 is eMBB",  any(s["sst"]==1 and s["sd"]=="000001" for s in d["slices"]))
        test("Slice 2 is URLLC", any(s["sst"]==2 and s["sd"]=="000002" for s in d["slices"]))

        r = requests.get("http://localhost:9999/api/v1/subscriber/001010000000001", timeout=3)
        test("Subscriber endpoint 200", r.status_code == 200)
        sub = r.json()
        test("Subscriber has IMSI", sub.get("imsi") == "001010000000001")
        test("Subscriber has 2 slices", len(sub.get("slice",[])) == 2)

        r = requests.patch("http://localhost:9999/api/v1/subscriber/001010000000001",
                           json={"slice":{"sst":2,"sd":"000002"}}, timeout=3)
        test("Switch to URLLC returns 200", r.status_code == 200)
        # restore
        requests.patch("http://localhost:9999/api/v1/subscriber/001010000000001",
                       json={"slice":{"sst":1,"sd":"000001"}}, timeout=3)

        r = requests.get("http://localhost:9999/api/v1/ml/status", timeout=5)
        test("ML status endpoint 200", r.status_code == 200)
        ml = r.json()
        test("Has kpi_samples_total", "kpi_samples_total" in ml)
        test("Has classifier_trained", "classifier_trained" in ml)

    except Exception as e:
        test("API server reachable", False, str(e))

# ══════════════════════════════════════════════════════════════════════════════
# LAYER 2 — ML CLASSIFIER
# ══════════════════════════════════════════════════════════════════════════════

def test_ml():
    section("Layer 2 — ML Models")
    from netslice.ml.threshold_model import ThresholdModel
    from netslice.ml.switch_classifier import SwitchClassifier
    from netslice.monitor.state_machine import SwitchStateMachine, KpiSample

    # ThresholdModel fallback
    db = make_db()
    m = ThresholdModel(db_path=db)
    t = m.get_thresholds("1-000001", 14)
    test("TM fallback: threshold_mbps=1.0",      t.threshold_mbps == 1.0)
    test("TM fallback: drop_rate_ceiling=0.10",  t.drop_rate_ceiling == 0.10)
    test("TM fallback: latency_ceiling=300.0",   t.latency_ceiling_ms == 300.0)
    test("TM fallback: fail_strikes=3",          t.fail_strikes == 3)
    os.unlink(db)

    # ThresholdModel learned
    db = make_db()
    seed_kpi(db, n=100)
    m = ThresholdModel(db_path=db)
    t = m.get_thresholds("1-000001", 14)
    test("TM learned: threshold differs from fallback", t.threshold_mbps != 1.0)
    test("TM learned: anomaly_k is float", isinstance(t.anomaly_k, float))
    os.unlink(db)

    # SwitchClassifier
    db = make_db()
    seed_outcomes(db, n=80)
    clf = SwitchClassifier()
    test("Untrained returns 1.0", clf.predict_proba({"throughput_deviation":-2,
        "drop_rate_deviation":0.05,"latency_deviation":50,"hour_of_day":14,
        "consecutive_fail_count":5,"slice_load_ratio":0.3}) == 1.0)
    clf.train(db_path=db)
    test("Classifier trained flag", clf.trained)
    p = clf.predict_proba({"throughput_deviation":-2,"drop_rate_deviation":0.05,
        "latency_deviation":50,"hour_of_day":14,"consecutive_fail_count":5,
        "slice_load_ratio":0.3})
    test("Trained prob in [0,1]", 0 <= p <= 1, f"got {p}")
    os.unlink(db)

    # StateMachine normal
    db = make_db()
    sm = SwitchStateMachine(db_path=db)
    ev = sm.tick(KpiSample("1-000001", 10.0, 0.01, 30.0, 5))
    test("No event on healthy KPIs", ev is None)
    test("fail_count = 0", sm.fail_count == 0)

    # StateMachine breach — use a temp dir so no stale pkl interferes
    import tempfile as _tf
    tmp_dir = _tf.mkdtemp()
    db2 = os.path.join(tmp_dir, "test.db")
    conn2 = sqlite3.connect(db2)
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "netslice","ml","schema.sql")) as f:
        conn2.executescript(f.read())
    conn2.close()

    orig_dir = os.getcwd()
    os.chdir(tmp_dir)   # switch_classifier.pkl will be written here, not project root
    sm2 = SwitchStateMachine(db_path=db2)
    deg = KpiSample("1-000001", 0.1, 0.30, 500.0, 5)
    sm2.tick(deg); sm2.tick(deg)
    ev3 = sm2.tick(deg)
    os.chdir(orig_dir)

    test("Breach fires after 3 strikes", ev3 is not None,
         f"fail_count={sm2.fail_count}, classifier.trained={sm2.switch_classifier.trained}")
    if ev3:
        test("Event.breach_type non-empty", bool(ev3.breach_type))
        test("Event.confidence >= 0.65", ev3.switch_confidence >= 0.65,
             f"got {ev3.switch_confidence:.3f}")
        test("Event.consecutive_failures = 3", ev3.consecutive_failures == 3)

    import shutil
    shutil.rmtree(tmp_dir, ignore_errors=True)

# ══════════════════════════════════════════════════════════════════════════════
# LAYER 3 — AGENT LAYER
# ══════════════════════════════════════════════════════════════════════════════

def test_agent():
    section("Layer 3 — Agent (LangGraph + Stub LLM)")
    from netslice.agent.state import SliceInfo, SliceDecision, NetworkAgentState
    from netslice.agent.graph import route_after_diagnose, route_after_execute, build_graph
    from netslice.agent.nodes import _stub_llm, diagnose, select_slice, execute
    from netslice.agent.tools import _parse_nssai, _normalize_nssai
    from netslice.agent.runner import run_agent
    from langgraph.graph import END

    # ── State dataclasses ──
    si = SliceInfo("2-000002", 0.3, 5.0, 0.8, "", 2, None)
    test("SliceInfo instantiates", si.nssai == "2-000002")
    sd = SliceDecision("2-000002","switch_slice","congestion",0.9,"test")
    test("SliceDecision instantiates", sd.action_type == "switch_slice")

    # ── Routing logic ──
    s_transient = {"diagnosis":"transient","execution_status":None,"retry_count":0,
                   "decision":None,"event":{},"candidates":[],"failed_candidates":[],
                   "selected":None,"post_validation_passed":None}
    s_congestion = dict(s_transient, diagnosis="congestion")
    test("Route diagnose: transient → END",    route_after_diagnose(s_transient) == END)
    test("Route diagnose: congestion → select", route_after_diagnose(s_congestion) == "select_slice")

    s_success  = dict(s_transient, execution_status="success",  retry_count=0)
    s_failed   = dict(s_transient, execution_status="failed",   retry_count=1)
    s_maxretry = dict(s_transient, execution_status="failed",   retry_count=3)
    s_nocand   = dict(s_transient, execution_status="no_candidates", retry_count=0)
    test("Route execute: success → validate",      route_after_execute(s_success)  == "validate")
    test("Route execute: failed → select_slice",   route_after_execute(s_failed)   == "select_slice")
    test("Route execute: max retry → END",         route_after_execute(s_maxretry) == END)
    test("Route execute: no_candidates → END",     route_after_execute(s_nocand)   == END)

    # ── Stub LLM ──
    diag_ctx = {"current_kpi":{"throughput_mbps":0.2,"drop_rate":0.25,"latency_ms":400},
                "learned_baseline":{"threshold_mbps":1.0,"drop_rate_ceiling":0.1,
                                    "latency_ceiling_ms":300}}
    r = _stub_llm(DIAGNOSIS_PROMPT_FRAGMENT, diag_ctx)
    test("Stub diagnosis returns valid key", r["diagnosis"] in
         {"congestion","qos_fault","session_fault","transient"})
    test("Stub diagnosis confidence in [0,1]", 0 <= r["confidence"] <= 1)
    test("Stub diagnosis has reason", bool(r.get("reason")))

    sel_ctx = {"diagnosis":"congestion","current_nssai":"1-000001","failed_candidates":[],
               "candidates":[{"nssai":"2-000002","current_load":0.2,
                               "avg_throughput_mbps":6.0,"historical_success_rate":0.8,
                               "five_qi":2}]}
    r2 = _stub_llm(SELECTION_PROMPT_FRAGMENT, sel_ctx)
    test("Stub selection picks a nssai", bool(r2.get("target_nssai")))
    test("Stub selection action_type valid", r2["action_type"] in
         {"switch_slice","update_qos","reestablish_pdu","no_candidates"})

    # ── Tool helpers ──
    sst, sd = _parse_nssai("1-000001")
    test("_parse_nssai '1-000001'", sst == 1 and sd == "000001")
    sst2, sd2 = _parse_nssai("SST=2,SD=000002")
    test("_parse_nssai 'SST=2,SD=000002'", sst2 == 2 and sd2 == "000002")
    test("_normalize_nssai", _normalize_nssai("SST=1,SD=000001") == "1-000001")

    # ── Full graph run (stub mode, no real UE) ──
    db = make_db()
    seed_kpi(db, n=100)
    os.environ["SQLITE_DB"] = db

    event = {
        "current_nssai":        "1-000001",
        "imsi":                 "001010000000001",
        "trigger_sample":       {"throughput_mbps":0.2,"drop_rate":0.25,"latency_ms":400},
        "learned_thresholds":   {"threshold_mbps":1.0,"drop_rate_ceiling":0.1,
                                 "latency_ceiling_ms":300,"anomaly_k":2.0},
        "breach_type":          "throughput+drop_rate",
        "consecutive_failures": 3,
        "timestamp":            datetime.now().isoformat(),
        "hour_of_day":          datetime.now().hour,
    }
    result = run_agent(event)

    test("Graph returns NetworkAgentState", isinstance(result, dict))
    test("diagnosis is set", result.get("diagnosis") in
         {"congestion","qos_fault","session_fault","transient"})
    if result.get("diagnosis") != "transient":
        test("decision is set",          result.get("decision") is not None)
        test("execution_status is set",  result.get("execution_status") in
             {"success","failed","no_candidates"})
    test("retry_count is int", isinstance(result.get("retry_count"), int))

    # ── SQLite outcome logged ──
    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT COUNT(*) FROM switch_outcomes").fetchone()[0]
    conn.close()
    if result.get("post_validation_passed") is not None:
        test("Outcome logged to SQLite", rows > 0, f"rows={rows}")
    else:
        test("Graph completed without error", True)

    os.unlink(db)
    os.environ.pop("SQLITE_DB", None)


# Minimal prompt fragments for stub detection
DIAGNOSIS_PROMPT_FRAGMENT = "classify the fault"
SELECTION_PROMPT_FRAGMENT  = "select the best alternative"


# ══════════════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════════════

def main():
    print("╔══════════════════════════════════════════════════════╗")
    print("║   NetSlice — Full Regression Sanity Check            ║")
    print("║   Backend + ML Classifier + Agent Layer              ║")
    print("╚══════════════════════════════════════════════════════╝")

    test_backend()
    test_ml()
    test_agent()

    print(f"\n{'═'*60}")
    print(f"  Results: {passed}/{total} passed, {failed} failed")
    print(f"{'═'*60}")
    if failed:
        print("\n  ⚠ Some tests failed.\n")
        sys.exit(1)
    else:
        print("\n  ✓ All tests passed — full stack is healthy.\n")
        sys.exit(0)

if __name__ == "__main__":
    main()
