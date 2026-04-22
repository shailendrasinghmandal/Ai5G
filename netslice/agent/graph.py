# netslice/agent/graph.py

from langgraph.graph import StateGraph, END

from netslice.agent.nodes import diagnose, select_slice, execute, validate
from netslice.agent.state import NetworkAgentState


# ─── Routing Functions ────────────────────────────────────────────────────────

def route_after_diagnose(state: NetworkAgentState) -> str:
    """Transient faults go straight to END (log only, no switch)."""
    return END if state["diagnosis"] == "transient" else "select_slice"


def route_after_execute(state: NetworkAgentState) -> str:
    """
    Success  → validate
    No candidates → END
    Retry cap hit → END
    Failed  → back to select_slice (candidate excluded via failed_candidates)
    """
    status = state["execution_status"]
    if status == "success":
        return "validate"
    if status == "no_candidates":
        return END
    if state["retry_count"] >= 3:
        return END
    return "select_slice"


# ─── Graph Construction ───────────────────────────────────────────────────────

def build_graph() -> StateGraph:
    builder = StateGraph(NetworkAgentState)

    builder.add_node("diagnose",     diagnose)
    builder.add_node("select_slice", select_slice)
    builder.add_node("execute",      execute)
    builder.add_node("validate",     validate)

    builder.set_entry_point("diagnose")
    builder.add_conditional_edges("diagnose", route_after_diagnose)
    builder.add_conditional_edges("execute",  route_after_execute)
    builder.add_edge("select_slice", "execute")
    builder.add_edge("validate",     END)

    return builder.compile()


# Singleton compiled graph — imported by runner.py
graph = build_graph()
