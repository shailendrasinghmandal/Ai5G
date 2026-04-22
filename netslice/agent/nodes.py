# netslice/agent/nodes.py

import json
import time
import sqlite3
import os

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), ".env"))
except ImportError:
    pass

from netslice.agent.state import NetworkAgentState, SliceDecision, SliceInfo
from netslice.agent.llm import MODEL_NAME
from netslice.agent.tools import (
    get_slice_metrics,
    get_ue_sessions,
    scan_available_slices,
    get_slice_history,
    switch_slice,
    update_qos_flow,
    reestablish_pdu_session,
)

DB_PATH = os.environ.get("SQLITE_DB", "netslice_history.db")

# ─── Prompts ──────────────────────────────────────────────────────────────────

DIAGNOSIS_PROMPT = """
You are a 5G network fault diagnosis agent.
Classify the fault into exactly one of:
  "congestion"    — too many users or too much traffic
  "qos_fault"     — QoS parameters (5QI/GBR) misconfigured
  "session_fault" — UE PDU session failed silently
  "transient"     — momentary blip, no action needed

Rules:
- Low throughput, normal drop rate → session_fault or congestion
- High drop rate, normal latency   → qos_fault
- All metrics slightly off (< 1.5× baseline) → transient
- PDU session count = 0 in AMF    → session_fault

Return ONLY valid JSON:
{ "diagnosis": "<value>", "confidence": <0.0-1.0>, "reason": "<one sentence>" }
"""

SELECTION_PROMPT = """
You are a 5G slice selection agent.
Select the best alternative slice. Rank candidates by:
  - Historical success rate (50%)
  - Current load — lower is better (30%)
  - 5QI compatibility with the diagnosis (20%)

For "congestion"    → prefer lowest load
For "qos_fault"     → prefer most compatible 5QI
For "session_fault" → prefer highest success rate

Exclude any NSSAI in failed_candidates.
If no valid candidate exists, use action_type "no_candidates".

Return ONLY valid JSON:
{ "target_nssai": "<nssai or empty>", "action_type": "<switch_slice|update_qos|reestablish_pdu|no_candidates>", "confidence": <0.0-1.0>, "reason": "<one sentence>" }
"""


# ─── LLM Call Helper ─────────────────────────────────────────────────────────

def _call_llm(prompt: str, context: dict) -> dict:
    """
    Call Gemini via the google.genai SDK.
    Falls back to a deterministic stub when:
      - GEMINI_API_KEY is not set / is 'test'
      - The API call fails (quota, network, etc.)
    """
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key or api_key == "test":
        return _stub_llm(prompt, context)

    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        full_prompt = prompt + "\n\nEvidence:\n" + json.dumps(context, indent=2, default=str)

        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=full_prompt,
            config={
                "response_mime_type": "application/json",
                "temperature": 0.1,
                "max_output_tokens": 4096,
            },
        )
        raw_text = response.text.strip()
        # Find the JSON object boundaries
        start_idx = raw_text.find("{")
        end_idx = raw_text.rfind("}")
        if start_idx != -1 and end_idx != -1 and end_idx >= start_idx:
            raw_text = raw_text[start_idx:end_idx+1]
        return json.loads(raw_text)

    except Exception as e:
        print(f"[nodes] ⚠ Gemini API error: {e}")
        print("[nodes]   Falling back to deterministic stub")
        return _stub_llm(prompt, context)


def _stub_llm(prompt: str, context: dict) -> dict:
    """
    Deterministic stub used when GEMINI_API_KEY is not set or is 'test'.
    Returns plausible values based on the context for CI/regression testing.
    """
    if "diagnosis" in prompt.lower() or "classify the fault" in prompt.lower():
        sample = context.get("current_kpi", {})
        bw     = sample.get("throughput_mbps", 5.0)
        drop   = sample.get("drop_rate", 0.01)
        lat    = sample.get("latency_ms", 50.0)
        baseline = context.get("learned_baseline", {})
        thresh_bw = baseline.get("threshold_mbps", 1.0)

        if drop > 0.15:
            diag = "qos_fault"
        elif bw < thresh_bw * 0.5:
            diag = "session_fault"
        elif bw < thresh_bw * 0.9:
            diag = "congestion"
        else:
            diag = "transient"

        return {"diagnosis": diag, "confidence": 0.82, "reason": f"Stub: throughput={bw:.2f} Mbps, drop={drop:.3f}"}

    else:
        # Selection stub: pick first non-failed candidate
        candidates     = context.get("candidates", [])
        failed         = context.get("failed_candidates", [])
        current        = context.get("current_nssai", "")
        valid = [c for c in candidates
                 if c["nssai"] not in failed and c["nssai"] != current]

        if not valid:
            return {"target_nssai": "", "action_type": "no_candidates",
                    "confidence": 0.0, "reason": "No valid candidates available"}

        best = max(valid, key=lambda c: (
            c.get("historical_success_rate", 0.5) * 0.5 +
            (1 - c.get("current_load", 0.5)) * 0.3
        ))
        return {
            "target_nssai": best["nssai"],
            "action_type": "switch_slice",
            "confidence": 0.80,
            "reason": f"Stub: selected {best['nssai']} with load={best.get('current_load', 0):.2f}",
        }


# ─── DiagnoseNode ─────────────────────────────────────────────────────────────

def diagnose(state: NetworkAgentState) -> NetworkAgentState:
    event    = state["event"]
    metrics  = get_slice_metrics(event.get("current_nssai", ""))
    sessions = get_ue_sessions(event.get("imsi", ""))

    # Build a clean, serializable evidence dict
    sample = event.get("trigger_sample", {})
    if hasattr(sample, "__dict__"):
        sample = sample.__dict__

    evidence = {
        "current_kpi":      sample,
        "learned_baseline": event.get("learned_thresholds", {}),
        "live_metrics":     metrics,
        "ue_sessions":      sessions,
        "breach_type":      event.get("breach_type", ""),
        "consecutive_failures": event.get("consecutive_failures", 0),
    }

    result = _call_llm(DIAGNOSIS_PROMPT, evidence)

    state["diagnosis"] = result["diagnosis"]
    state["decision"]  = SliceDecision(
        target_nssai="",
        action_type="",
        diagnosis=result["diagnosis"],
        confidence=result["confidence"],
        reason=result["reason"],
    )
    return state


# ─── SelectSliceNode ──────────────────────────────────────────────────────────

def select_slice(state: NetworkAgentState) -> NetworkAgentState:
    available  = scan_available_slices()
    candidates = [
        s for s in available
        if s.nssai not in state["failed_candidates"]
        and s.nssai != state["event"].get("current_nssai", "")
    ]
    for c in candidates:
        c.historical_success_rate = get_slice_history(c.nssai)

    if not candidates:
        state["execution_status"] = "no_candidates"
        return state

    context = {
        "diagnosis":         state["diagnosis"],
        "current_nssai":     state["event"].get("current_nssai", ""),
        "failed_candidates": state["failed_candidates"],
        "candidates": [
            {
                "nssai":                    c.nssai,
                "current_load":             c.current_load,
                "avg_throughput_mbps":      c.avg_throughput_mbps,
                "historical_success_rate":  c.historical_success_rate,
                "five_qi":                  c.five_qi,
            }
            for c in candidates
        ],
    }

    result = _call_llm(SELECTION_PROMPT, context)

    # Guard: if no candidates or action says no_candidates, set execution_status and return
    if result.get("action_type") == "no_candidates" or not result.get("target_nssai"):
        state["execution_status"] = "no_candidates"
        if state["decision"]:
            state["decision"].action_type  = "no_candidates"
            state["decision"].target_nssai = ""
            state["decision"].confidence   = result.get("confidence", 0.0)
            state["decision"].reason       = result.get("reason", "No candidates")
        return state

    state["decision"].target_nssai = result["target_nssai"]
    state["decision"].action_type  = result["action_type"]
    state["decision"].confidence   = result["confidence"]
    state["decision"].reason       = result["reason"]
    state["selected"] = next(
        (c for c in candidates if c.nssai == result["target_nssai"]), None
    )
    state["candidates"] = candidates
    return state


# ─── ExecuteNode ──────────────────────────────────────────────────────────────

def execute(state: NetworkAgentState) -> NetworkAgentState:
    decision = state["decision"]
    imsi     = state["event"].get("imsi", "")

    if decision.action_type == "no_candidates":
        state["execution_status"] = "no_candidates"
        return state

    if decision.action_type == "switch_slice":
        status = switch_slice(imsi, decision.target_nssai)

    elif decision.action_type == "update_qos":
        sample  = state["event"].get("trigger_sample", {})
        if hasattr(sample, "__dict__"):
            sample = sample.__dict__
        qfi     = sample.get("qfi", 1)
        new_5qi = 2 if state["diagnosis"] == "qos_fault" else 9
        status  = update_qos_flow(imsi, qfi, new_5qi)

    elif decision.action_type == "reestablish_pdu":
        status = reestablish_pdu_session(imsi, state["event"].get("current_nssai", ""))

    else:
        status = "failed"

    if status == "failed" and decision.target_nssai:
        state["failed_candidates"].append(decision.target_nssai)
        state["retry_count"] += 1

    state["execution_status"] = status
    return state


# ─── PostActionValidator ──────────────────────────────────────────────────────

def validate(state: NetworkAgentState) -> NetworkAgentState:
    """
    Wait briefly, re-check KPIs against learned thresholds.
    In test mode (no real UE) validation always passes after a switch_slice success.
    """
    validation_delay = int(os.environ.get("VALIDATION_DELAY_S", "15"))
    time.sleep(validation_delay)

    nssai      = state["decision"].target_nssai or state["event"].get("current_nssai", "")
    metrics    = get_slice_metrics(nssai)
    thresholds = state["event"].get("learned_thresholds", {})

    # If live metrics are empty (no UE connected), fall back to
    # optimistic recovery: switch_slice success = recovered
    if not metrics or all(v == 0 for v in metrics.values()):
        recovered = state["execution_status"] == "success"
    else:
        recovered = (
            metrics.get("avg_throughput_mbps", 0) >= thresholds.get("threshold_mbps", 0) and
            metrics.get("drop_rate", 1)            <= thresholds.get("drop_rate_ceiling", 1) and
            metrics.get("latency_ms", 9999)        <= thresholds.get("latency_ceiling_ms", 9999)
        )

    _log_outcome(state, recovered)
    state["post_validation_passed"] = recovered
    return state


def _log_outcome(state: NetworkAgentState, recovered: bool):
    """Write switch outcome to SQLite for ML model retraining."""
    try:
        conn      = sqlite3.connect(DB_PATH)
        event     = state["event"]
        thresholds = event.get("learned_thresholds", {})
        sample    = event.get("trigger_sample", {})
        if hasattr(sample, "__dict__"):
            sample = sample.__dict__

        from datetime import datetime
        conn.execute("""
            INSERT INTO switch_outcomes (
                timestamp, nssai, target_nssai, diagnosis,
                k_used, fail_strikes_used,
                throughput_deviation, drop_rate_deviation, latency_deviation,
                hour_of_day, consecutive_fail_count, slice_load_ratio,
                switch_was_correct, was_false_positive, was_false_negative, recovery_time_s
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            event.get("timestamp", datetime.now().isoformat()),
            event.get("current_nssai", ""),
            state["decision"].target_nssai,
            state["diagnosis"],
            thresholds.get("anomaly_k", 2.0),
            event.get("consecutive_failures", 0),
            sample.get("throughput_mbps", 0) - thresholds.get("threshold_mbps", 0),
            sample.get("drop_rate", 0)        - thresholds.get("drop_rate_ceiling", 0),
            sample.get("latency_ms", 0)       - thresholds.get("latency_ceiling_ms", 0),
            datetime.now().hour,
            event.get("consecutive_failures", 0),
            state["selected"].current_load if state["selected"] else 0.0,
            1 if recovered else 0,
            0 if recovered else 1,
            0,
            15.0 if recovered else None,
        ))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[nodes] Warning: failed to log outcome: {e}")
