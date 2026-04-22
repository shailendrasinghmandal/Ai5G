# netslice/agent/tools.py

import sqlite3
import os
import requests
from pymongo import MongoClient

from netslice.agent.state import SliceInfo

OPEN5GS_API = os.environ.get("NETSLICE_API", "http://localhost:9999/api/v1")
MONGO_URI   = os.environ.get("MONGO_URI",    "mongodb://localhost:27017")
DB_PATH     = os.environ.get("SQLITE_DB",    "netslice_history.db")


# ─── Slice / Stats ───────────────────────────────────────────────────────────

def get_slice_metrics(nssai: str) -> dict:
    """
    Fetch live metrics for a specific slice from the API.
    nssai format: "1-000001" or "SST=1,SD=000001"
    Falls back to empty dict on error.
    """
    try:
        data = requests.get(f"{OPEN5GS_API}/stats", timeout=5).json()
        slices = data.get("slices", [])

        # Normalize nssai to "sst-sd" form for comparison
        norm = _normalize_nssai(nssai)

        for sl in slices:
            key = f"{sl['sst']}-{sl['sd']}"
            if key == norm or key == nssai:
                return {
                    "avg_throughput_mbps": sl.get("avg_throughput_mbps", 0.0),
                    "drop_rate":           sl.get("drop_rate", 0.0),
                    "latency_ms":          sl.get("latency_ms", 0.0),
                    "pdu_sessions":        sl.get("pdu_sessions", 0),
                    "subscribers":         sl.get("subscribers", 0),
                    "load":                sl.get("subscribers", 0) / 100,
                    "five_qi":             sl.get("qos", {}).get("index", 9),
                }
        return {}
    except Exception:
        return {}


def get_ue_sessions(imsi: str) -> dict:
    """Fetch UE session data from MongoDB."""
    try:
        client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000)
        db = client["open5gs"]
        result = db["sessions"].find_one({"imsi": imsi}) or {}
        client.close()
        return {k: v for k, v in result.items() if k != "_id"}
    except Exception:
        return {}


def scan_available_slices() -> list[SliceInfo]:
    """
    Return all slices visible in the API as SliceInfo objects.
    Loads historical success rate from SQLite.
    """
    try:
        data   = requests.get(f"{OPEN5GS_API}/stats", timeout=5).json()
        slices = data.get("slices", [])
        result = []
        for sl in slices:
            nssai = f"{sl['sst']}-{sl['sd']}"
            result.append(SliceInfo(
                nssai=nssai,
                current_load=sl.get("subscribers", 0) / 100,
                avg_throughput_mbps=sl.get("avg_throughput_mbps", 0.0),
                historical_success_rate=get_slice_history(nssai),
                last_good_session="",
                five_qi=sl.get("qos", {}).get("index", 9),
                gbr_mbps=None,
            ))
        return result
    except Exception:
        return []


# ─── Slice Actions ────────────────────────────────────────────────────────────

def switch_slice(imsi: str, target_nssai: str) -> str:
    """Switch a subscriber to a target slice via PATCH /subscriber/:imsi."""
    try:
        sst, sd = _parse_nssai(target_nssai)
        r = requests.patch(
            f"{OPEN5GS_API}/subscriber/{imsi}",
            json={"slice": {"sst": sst, "sd": sd}},
            timeout=10,
        )
        return "success" if r.status_code == 200 else "failed"
    except Exception:
        return "failed"


def update_qos_flow(imsi: str, qfi: int, new_5qi: int) -> str:
    """
    Update QoS flow for a subscriber.
    NOTE: This endpoint is not yet implemented in Open5GS — returns 'failed'
    gracefully, triggering retry logic in the execute node.
    """
    try:
        r = requests.patch(
            f"{OPEN5GS_API}/subscriber/{imsi}/qos",
            json={"qfi": qfi, "five_qi": new_5qi},
            timeout=10,
        )
        return "success" if r.status_code == 200 else "failed"
    except Exception:
        return "failed"


def reestablish_pdu_session(imsi: str, nssai: str) -> str:
    """
    Trigger PDU session reestablishment.
    NOTE: Graceful stub — not yet in Open5GS API.
    """
    try:
        r = requests.post(
            f"{OPEN5GS_API}/subscriber/{imsi}/pdu/reestablish",
            json={"nssai": nssai},
            timeout=10,
        )
        return "success" if r.status_code == 200 else "failed"
    except Exception:
        return "failed"


# ─── History ─────────────────────────────────────────────────────────────────

def get_slice_history(nssai: str) -> float:
    """
    Return historical switch success rate for a target nssai.
    Falls back to 0.5 if insufficient data.
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        row  = conn.execute("""
            SELECT AVG(switch_was_correct) FROM switch_outcomes
            WHERE target_nssai = ? ORDER BY timestamp DESC LIMIT 50
        """, (nssai,)).fetchone()
        conn.close()
        return float(row[0]) if row and row[0] is not None else 0.5
    except Exception:
        return 0.5


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _parse_nssai(nssai: str) -> tuple[int, str]:
    """
    Parse nssai string to (sst, sd).
    Accepts: "1-000001" or "SST=1,SD=000001"
    """
    if "-" in nssai and "=" not in nssai:
        parts = nssai.split("-", 1)
        return int(parts[0]), parts[1]
    parts = dict(p.split("=") for p in nssai.split(","))
    return int(parts.get("SST", parts.get("sst", 1))), parts.get("SD", parts.get("sd", "000001"))


def _normalize_nssai(nssai: str) -> str:
    """Normalize any nssai format to 'sst-sd'."""
    try:
        sst, sd = _parse_nssai(nssai)
        return f"{sst}-{sd}"
    except Exception:
        return nssai
