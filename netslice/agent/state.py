# netslice/agent/state.py

from typing import TypedDict
from dataclasses import dataclass, field


@dataclass
class SliceInfo:
    nssai: str
    current_load: float
    avg_throughput_mbps: float
    historical_success_rate: float
    last_good_session: str
    five_qi: int
    gbr_mbps: float | None


@dataclass
class SliceDecision:
    target_nssai: str
    action_type: str   # "switch_slice" | "update_qos" | "reestablish_pdu" | "no_candidates"
    diagnosis: str     # "congestion" | "qos_fault" | "session_fault" | "transient"
    confidence: float
    reason: str


class NetworkAgentState(TypedDict):
    event: dict
    diagnosis: str | None
    candidates: list
    failed_candidates: list
    selected: SliceInfo | None
    decision: SliceDecision | None
    execution_status: str | None   # "success" | "failed" | "no_candidates"
    retry_count: int
    post_validation_passed: bool | None
