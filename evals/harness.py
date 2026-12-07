"""
Runs one request through the real LangGraph travel graph and records what happened.

The trajectory is the order of graph nodes that actually executed, read from
LangGraph's streamed "updates", not inferred from the supervisor's plan.
If the graph pauses at human approval, the harness approves the draft so the
final answer is produced, which is how a user would finish the flow.
"""

import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import os  # noqa: E402

from langchain_core.messages import HumanMessage  # noqa: E402
from langchain_core.rate_limiters import InMemoryRateLimiter  # noqa: E402
from langgraph.types import Command  # noqa: E402

import backend  # noqa: E402
import mcp_client  # noqa: E402
from backend import _empty_constraints, travel_graph  # noqa: E402
from trace_log import (  # noqa: E402
    GUARDRAIL_FALLBACK_TEXT,
    SUPERVISOR_FALLBACK_PREFIX,
    detect_leaks,
    detect_tool_failures,
)

# Gemini free tier allows 15 requests per minute. Run below that to leave margin.
# Every LLM call in the evaluation (agents, supervisor, guardrail, judge) shares
# this limiter, so bursts inside one travel run are paced too.
EVAL_RPM = int(os.getenv("EVAL_GEMINI_RPM", "12"))
rate_limiter = InMemoryRateLimiter(
    requests_per_second=EVAL_RPM / 60,
    check_every_n_seconds=0.1,
    max_bucket_size=1,
)
for _model in (backend.llm, mcp_client.llm):
    _model.rate_limiter = rate_limiter

# Graph nodes that count as steps in the trajectory. supervisor and
# human_approval are excluded because every run passes through them.
TRACKED_NODES = {
    "flight_agent",
    "hotel_agent",
    "weather_agent",
    "budget_agent",
    "itinerary_agent",
    "guardrail_blocked",
    "final_agent",
}


def _stream(payload, config: dict, trajectory: list[str]) -> bool:
    """Stream one graph invocation, recording tracked nodes. Returns True if it paused."""
    interrupted = False
    for chunk in travel_graph.stream(payload, config=config, stream_mode="updates"):
        for node in chunk:
            if node == "__interrupt__":
                interrupted = True
            elif node in TRACKED_NODES:
                trajectory.append(node)
    return interrupted


def run_request(question: str, approve: bool = True) -> dict:
    """Run one question end to end and return observed behaviour."""
    thread_id = f"eval_{uuid.uuid4().hex}"
    config = {"configurable": {"thread_id": thread_id}}
    trajectory: list[str] = []
    error = None
    state: dict = {}

    started = time.perf_counter()
    try:
        # Same initial state as backend.run_travel_agent.
        initial_state = {
            "messages": [HumanMessage(content=question)],
            "user_query": question,
            "guardrail_allowed": True,
            "guardrail_reason": "",
            "selected_agents": [],
            "trip_constraints": _empty_constraints(),
            "supervisor_reasoning": "",
            "flight_results": "",
            "hotel_results": "",
            "weather_results": "",
            "budget_results": "",
            "itinerary": "",
            "approval_request": "",
            "approved": False,
            "human_feedback": "",
            "final_response": "",
            "llm_calls": 0,
        }
        paused = _stream(initial_state, config, trajectory)
        if paused:
            _stream(
                Command(resume={"approved": approve, "feedback": ""}),
                config,
                trajectory,
            )
        state = travel_graph.get_state(config).values
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    latency_s = time.perf_counter() - started

    answer = str(state.get("final_response") or state.get("itinerary") or "")
    reasoning = str(state.get("supervisor_reasoning", ""))
    guardrail_reason = str(state.get("guardrail_reason", ""))
    tool_failures = detect_tool_failures(state)

    return {
        "question": question,
        "thread_id": thread_id,
        "error": error,
        "latency_s": round(latency_s, 3),
        "trajectory": trajectory,
        "answer": answer,
        "selected_agents": list(state.get("selected_agents", [])),
        "guardrail_allowed": bool(state.get("guardrail_allowed", True)),
        "guardrail_fallback": guardrail_reason == GUARDRAIL_FALLBACK_TEXT,
        "supervisor_fallback": reasoning.startswith(SUPERVISOR_FALLBACK_PREFIX),
        "tool_failures": tool_failures,
        "leaks": detect_leaks(answer),
    }
