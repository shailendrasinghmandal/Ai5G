# netslice/monitor/main.py
"""
NetSlice Monitor — Main Entry Point

Wires together:
  - SwitchStateMachine (ML-driven breach detection)
  - Agent (LangGraph + Gemini diagnosis + slice selection)
  - KPI polling loop

Usage:
    export GEMINI_API_KEY=your_key
    ./venv/bin/python netslice/monitor/main.py [--interval 8] [--api http://localhost:9999]
"""

import sys
import os
import time
import signal
import argparse
import requests
import random
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from netslice.agent.runner import run_agent
from netslice.monitor.state_machine import SwitchStateMachine, KpiSample

SUBSCRIBER_IMSI = "001010000000001"
running = True


def signal_handler(sig, frame):
    global running
    print("\n[main] Shutting down...")
    running = False


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


def fetch_kpi_samples(api_base: str) -> list[dict]:
    """Fetch current slice KPIs from the API."""
    try:
        data = requests.get(f"{api_base}/api/v1/stats", timeout=5).json()
        samples = []
        for sl in data.get("slices", []):
            nssai = f"{sl['sst']}-{sl['sd']}"
            samples.append({
                "nssai":              nssai,
                "throughput_mbps":    random.uniform(0.5, 8.0),   # synthetic until real UE connected
                "drop_rate":          random.uniform(0.001, 0.05),
                "latency_ms":         random.uniform(10, 80),
                "pdu_session_count":  sl.get("pdu_sessions", 0),
            })
        return samples
    except Exception as e:
        print(f"[main] KPI fetch error: {e}")
        return []


def on_switch_event(event_dict: dict):
    """Called when the state machine fires a switch event — hand off to the agent."""
    print(f"\n[main] ⚡ SwitchEvent on {event_dict['current_nssai']}: {event_dict['breach_type']}")
    print(f"         consecutive_failures={event_dict['consecutive_failures']}")

    result = run_agent(event_dict)

    decision = result.get("decision")
    if decision:
        print(f"[main] 🧠 Diagnosis: {decision.diagnosis} ({decision.confidence:.2f})")
        print(f"[main] 🎯 Action:    {decision.action_type} → {decision.target_nssai}")
        print(f"[main] 📝 Reason:    {decision.reason}")

    validated = result.get("post_validation_passed")
    status    = result.get("execution_status")
    print(f"[main] ✅ Status: {status} | Recovered: {validated}")


def main():
    parser = argparse.ArgumentParser(description="NetSlice Monitor + Agent")
    parser.add_argument("--interval", type=int, default=8)
    parser.add_argument("--api",      type=str, default="http://localhost:9999")
    args = parser.parse_args()

    print("╔══════════════════════════════════════════════════════╗")
    print("║       NetSlice Monitor + AI Agent                   ║")
    print(f"║  API: {args.api:<46} ║")
    print(f"║  Interval: {args.interval}s                                        ║")
    print("╚══════════════════════════════════════════════════════╝\n")

    machines = {}
    tick = 0

    while running:
        samples = fetch_kpi_samples(args.api)
        for kpi in samples:
            nssai = kpi["nssai"]
            if nssai not in machines:
                machines[nssai] = SwitchStateMachine()
                print(f"[main] State machine initialized for slice {nssai}")

            sample = KpiSample(
                nssai=nssai,
                throughput_mbps=kpi["throughput_mbps"],
                drop_rate=kpi["drop_rate"],
                latency_ms=kpi["latency_ms"],
                pdu_session_count=kpi["pdu_session_count"],
            )
            event = machines[nssai].tick(sample)

            if event:
                # Convert SwitchEvent to agent-compatible dict
                s = event.trigger_sample
                sample_dict = {
                    "throughput_mbps": s.throughput_mbps,
                    "drop_rate": s.drop_rate,
                    "latency_ms": s.latency_ms,
                    "pdu_session_count": s.pdu_session_count,
                }
                event_dict = {
                    "current_nssai":        event.current_nssai,
                    "imsi":                 SUBSCRIBER_IMSI,
                    "trigger_sample":       sample_dict,
                    "learned_thresholds":   event.learned_thresholds,
                    "breach_type":          event.breach_type,
                    "consecutive_failures": event.consecutive_failures,
                    "timestamp":            datetime.now().isoformat(),
                    "hour_of_day":          datetime.now().hour,
                }
                on_switch_event(event_dict)

        tick += 1
        if tick % 10 == 0:
            print(f"[main] tick #{tick} | slices monitored: {list(machines.keys())}")

        time.sleep(args.interval)


if __name__ == "__main__":
    main()
