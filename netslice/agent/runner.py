# netslice/agent/runner.py

from netslice.agent.graph import graph
from netslice.agent.state import NetworkAgentState


def run_agent(event: dict) -> NetworkAgentState:
    """
    Run the full agent graph for a single SwitchEvent.

    Args:
        event: dict with keys:
            - current_nssai (str)
            - imsi (str)
            - trigger_sample (dict or KpiSample)
            - learned_thresholds (dict)
            - breach_type (str)
            - consecutive_failures (int)
            - timestamp (str, ISO format)
            - hour_of_day (int)

    Returns:
        Final NetworkAgentState after graph execution.
    """
    initial_state: NetworkAgentState = {
        "event":                  event,
        "diagnosis":              None,
        "candidates":             [],
        "failed_candidates":      [],
        "selected":               None,
        "decision":               None,
        "execution_status":       None,
        "retry_count":            0,
        "post_validation_passed": None,
    }
    return graph.invoke(initial_state)
