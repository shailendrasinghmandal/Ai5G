#!/usr/bin/env python3
"""
NetSlice Monitoring Daemon

Polls the NetSlice API server for KPI stats, feeds them through the
SwitchStateMachine (ThresholdModel + SwitchClassifier), logs KPI history
to SQLite, and triggers slice switches via the API when needed.

Usage:
    ./venv/bin/python netslice/monitor/daemon.py [--interval 8] [--api http://localhost:9999]
"""

import sys
import os
import time
import json
import sqlite3
import argparse
import signal
import random
from datetime import datetime
from dataclasses import asdict

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import requests
from netslice.monitor.state_machine import SwitchStateMachine, KpiSample
from netslice.ml.switch_classifier import SwitchClassifier

# ─── Configuration ────────────────────────────────────────────────────────────

DEFAULT_API_BASE = "http://localhost:9999"
DEFAULT_INTERVAL = 8  # seconds between ticks
DEFAULT_DB_PATH  = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "netslice_history.db")
SUBSCRIBER_IMSI  = "001010000000001"

# Slice mapping
SLICES = {
    "1-000001": {"sst": 1, "sd": "000001", "name": "eMBB"},
    "2-000002": {"sst": 2, "sd": "000002", "name": "URLLC"},
}
TARGET_SLICE = {
    "1-000001": "2-000002",  # eMBB degrades → switch to URLLC
    "2-000002": "1-000001",  # URLLC degrades → switch to eMBB
}

# ─── Globals ──────────────────────────────────────────────────────────────────

running = True
retrain_counter = 0


def signal_handler(sig, frame):
    global running
    print("\n[daemon] Shutting down gracefully...")
    running = False


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


# ─── KPI Collection ──────────────────────────────────────────────────────────

def fetch_kpi(api_base: str) -> list[dict]:
    """Fetch slice KPI data from the NetSlice API."""
    try:
        resp = requests.get(f"{api_base}/api/v1/stats", timeout=5)
        resp.raise_for_status()
        data = resp.json()

        kpis = []
        for sl in data.get("slices", []):
            nssai = f"{sl['sst']}-{sl['sd']}"

            # Derive synthetic KPIs from available metrics
            # In production these would come from real UPF/gNB counters
            upf = data.get("live_metrics", {}).get("upf", {})
            rx_bytes = upf.get("rx_bytes", 0)
            tx_bytes = upf.get("tx_bytes", 0)
            total_bytes = rx_bytes + tx_bytes

            # Throughput estimate (Mbps) — use cumulative bytes / rough window
            throughput_mbps = (total_bytes * 8) / 1_000_000 if total_bytes > 0 else random.uniform(0.5, 5.0)

            # Synthetic drop_rate and latency (in production: from gNB/UPF counters)
            drop_rate = random.uniform(0.001, 0.05)
            latency_ms = random.uniform(10, 50) if sl["sst"] == 2 else random.uniform(20, 100)

            kpis.append({
                "nssai": nssai,
                "throughput_mbps": throughput_mbps,
                "drop_rate": drop_rate,
                "latency_ms": latency_ms,
                "pdu_session_count": sl.get("pdu_sessions", 0),
            })
        return kpis
    except Exception as e:
        print(f"[daemon] Error fetching KPIs: {e}")
        return []


# ─── SQLite Logging ──────────────────────────────────────────────────────────

def log_kpi(db_path: str, kpi: dict):
    """Insert a KPI sample into kpi_history."""
    conn = sqlite3.connect(db_path)
    conn.execute("""
        INSERT INTO kpi_history (timestamp, nssai, throughput_mbps, drop_rate,
                                  latency_ms, pdu_session_count, hour_of_day)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        datetime.now().isoformat(),
        kpi["nssai"],
        kpi["throughput_mbps"],
        kpi["drop_rate"],
        kpi["latency_ms"],
        kpi["pdu_session_count"],
        datetime.now().hour,
    ))
    conn.commit()
    conn.close()


def log_switch_outcome(db_path: str, event, target_nssai: str,
                       was_correct: bool = True):
    """Log a switch outcome for future model training."""
    conn = sqlite3.connect(db_path)
    thresholds = event.learned_thresholds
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
        event.current_nssai,
        target_nssai,
        event.breach_type,
        thresholds.get("anomaly_k", 2.0),
        thresholds.get("fail_strikes", 3),
        event.trigger_sample.throughput_mbps - thresholds.get("threshold_mbps", 1.0),
        event.trigger_sample.drop_rate - thresholds.get("drop_rate_ceiling", 0.1),
        event.trigger_sample.latency_ms - thresholds.get("latency_ceiling_ms", 300.0),
        datetime.now().hour,
        event.consecutive_failures,
        event.trigger_sample.pdu_session_count / 100,
        1 if was_correct else 0,
        0,  # was_false_positive — updated retroactively
        0,  # was_false_negative — updated retroactively
        None,  # recovery_time_s — updated retroactively
    ))
    conn.commit()
    conn.close()


# ─── Slice Switching ─────────────────────────────────────────────────────────

def trigger_switch(api_base: str, imsi: str, target_nssai: str) -> bool:
    """Call the PATCH endpoint to switch the subscriber to a new slice."""
    slice_info = SLICES.get(target_nssai)
    if not slice_info:
        print(f"[daemon] Unknown target slice: {target_nssai}")
        return False

    try:
        resp = requests.patch(
            f"{api_base}/api/v1/subscriber/{imsi}",
            json={"slice": {"sst": slice_info["sst"], "sd": slice_info["sd"]}},
            timeout=5,
        )
        resp.raise_for_status()
        result = resp.json()
        print(f"[daemon] ✓ SWITCH: {result.get('message', 'done')}")
        return True
    except Exception as e:
        print(f"[daemon] ✗ Switch failed: {e}")
        return False


# ─── Retraining ──────────────────────────────────────────────────────────────

def maybe_retrain(db_path: str, classifier: SwitchClassifier, counter: int) -> int:
    """Retrain the classifier every 50 switch outcomes."""
    if counter > 0 and counter % 50 == 0:
        print(f"[daemon] Retraining SwitchClassifier (outcome #{counter})...")
        try:
            classifier.train(db_path=db_path)
            print("[daemon] ✓ Retrained successfully")
        except Exception as e:
            print(f"[daemon] ✗ Retrain failed: {e}")
    return counter


# ─── Main Loop ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="NetSlice Monitoring Daemon")
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL,
                        help="Seconds between KPI polls")
    parser.add_argument("--api", type=str, default=DEFAULT_API_BASE,
                        help="NetSlice API base URL")
    parser.add_argument("--db", type=str, default=DEFAULT_DB_PATH,
                        help="Path to SQLite database")
    parser.add_argument("--imsi", type=str, default=SUBSCRIBER_IMSI,
                        help="Subscriber IMSI to manage")
    args = parser.parse_args()

    print("╔══════════════════════════════════════════════════════╗")
    print("║       NetSlice Monitoring Daemon                     ║")
    print("╠══════════════════════════════════════════════════════╣")
    print(f"║  API:      {args.api:<40} ║")
    print(f"║  DB:       {os.path.basename(args.db):<40} ║")
    print(f"║  Interval: {args.interval}s{' ' * 38}║")
    print(f"║  IMSI:     {args.imsi:<40} ║")
    print("╚══════════════════════════════════════════════════════╝")
    print()

    # Per-slice state machines
    machines = {}
    global retrain_counter

    tick_count = 0
    while running:
        kpis = fetch_kpi(args.api)

        for kpi in kpis:
            nssai = kpi["nssai"]

            # Initialize state machine per slice
            if nssai not in machines:
                machines[nssai] = SwitchStateMachine(db_path=args.db)
                print(f"[daemon] Initialized state machine for slice {nssai}")

            # Log KPI
            log_kpi(args.db, kpi)

            # Create sample and tick
            sample = KpiSample(
                nssai=nssai,
                throughput_mbps=kpi["throughput_mbps"],
                drop_rate=kpi["drop_rate"],
                latency_ms=kpi["latency_ms"],
                pdu_session_count=kpi["pdu_session_count"],
            )

            event = machines[nssai].tick(sample)

            if event:
                target = TARGET_SLICE.get(nssai, "1-000001")
                print(f"\n[daemon] ⚠ BREACH DETECTED on {nssai}:")
                print(f"         Type:       {event.breach_type}")
                print(f"         Fails:      {event.consecutive_failures}")
                print(f"         Confidence: {event.switch_confidence:.2f}")
                print(f"         Thresholds: bw={event.learned_thresholds.get('threshold_mbps', '?'):.2f} Mbps, "
                      f"drop={event.learned_thresholds.get('drop_rate_ceiling', '?'):.3f}, "
                      f"lat={event.learned_thresholds.get('latency_ceiling_ms', '?'):.0f} ms")

                success = trigger_switch(args.api, args.imsi, target)
                if success:
                    log_switch_outcome(args.db, event, target)
                    retrain_counter += 1
                    maybe_retrain(args.db, machines[nssai].switch_classifier, retrain_counter)
                    # Reset fail count after switch
                    machines[nssai].fail_count = 0

        tick_count += 1
        if tick_count % 10 == 0:
            total_kpis = _count_kpis(args.db)
            total_switches = _count_switches(args.db)
            print(f"[daemon] tick #{tick_count} | KPI samples: {total_kpis} | "
                  f"Switch outcomes: {total_switches}")

        time.sleep(args.interval)

    print("[daemon] Stopped.")


def _count_kpis(db_path: str) -> int:
    conn = sqlite3.connect(db_path)
    count = conn.execute("SELECT COUNT(*) FROM kpi_history").fetchone()[0]
    conn.close()
    return count


def _count_switches(db_path: str) -> int:
    conn = sqlite3.connect(db_path)
    count = conn.execute("SELECT COUNT(*) FROM switch_outcomes").fetchone()[0]
    conn.close()
    return count


if __name__ == "__main__":
    main()
