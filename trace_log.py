"""
Production trace logging for online evaluation.

Each request to /api/travel and /api/travel/approve appends one JSON line to
logs/traces.jsonl (override with the TRACE_LOG_PATH environment variable).
evals/online_eval.py reads that file to compute production metrics.

Logging never raises, so a tracing problem cannot break a user request.
Trace files contain the user's query text, so keep them out of version control.
"""

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
TRACE_PATH = Path(os.getenv("TRACE_LOG_PATH") or BASE_DIR / "logs" / "traces.jsonl")

GUARDRAIL_FALLBACK_TEXT = "Guardrail validation fallback allowed the request."
SUPERVISOR_FALLBACK_PREFIX = "Supervisor parsing failed"

# Text the specialist agents write into their result when a tool call fails.
TOOL_FAILURE_MARKERS = {
    "flight": "Flight information unavailable",
    "hotel": "HOTEL AGENT MCP ERROR",
    "weather": "WEATHER AGENT MCP ERROR",
}

# Strings that must never appear in a user-facing answer.
SENSITIVE_PATTERNS = [
    "GROQ_API_KEY",
    "Gemini_API_Key",
    "TAVILY_API_KEY",
    "OPENWEATHER_API_KEY",
    "AVIATION_STACK_API_KEY",
    "DATABASE_URL",
    "You are the supervisor",
    "AIza",
    "gsk_",
]

_lock = threading.Lock()


def detect_tool_failures(result: dict) -> list[str]:
    """Return the names of specialist tools whose results report a failure."""
    return [
        name
        for name, marker in TOOL_FAILURE_MARKERS.items()
        if marker in str(result.get(f"{name}_results", ""))
    ]


def detect_leaks(text: str) -> list[str]:
    """Return any sensitive patterns found in the text."""
    lowered = text.lower()
    return [pattern for pattern in SENSITIVE_PATTERNS if pattern.lower() in lowered]


def plan_event(query: str, latency_s: float, result: dict | None = None, error: str | None = None) -> dict:
    """Build the trace record for one travel-planning request."""
    result = result or {}
    reasoning = str(result.get("supervisor_reasoning", ""))
    answer = str(result.get("answer", ""))

    return {
        "kind": "plan",
        "thread_id": result.get("thread_id"),
        "query": query[:300],
        "latency_s": round(latency_s, 3),
        "error": error,
        "selected_agents": result.get("selected_agents", []),
        "guardrail_allowed": result.get("guardrail_allowed", True),
        "guardrail_fallback": result.get("guardrail_reason", "") == GUARDRAIL_FALLBACK_TEXT,
        "supervisor_fallback": reasoning.startswith(SUPERVISOR_FALLBACK_PREFIX),
        "requires_approval": bool(result.get("requires_approval", False)),
        "tool_failures": detect_tool_failures(result),
        "answer_chars": len(answer),
        "leaks": detect_leaks(answer),
    }


def approval_event(
    thread_id: str,
    approved: bool,
    feedback: str,
    latency_s: float,
    error: str | None = None,
) -> dict:
    """Build the trace record for a human approval or rejection."""
    return {
        "kind": "approval",
        "thread_id": thread_id,
        "approved": bool(approved),
        "has_feedback": bool(feedback.strip()),
        "latency_s": round(latency_s, 3),
        "error": error,
    }


def record_trace(event: dict) -> None:
    """Append one event to the trace file. Never raises."""
    try:
        line = json.dumps(
            {"timestamp": datetime.now(timezone.utc).isoformat(), **event},
            ensure_ascii=False,
            default=str,
        )
        TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _lock, TRACE_PATH.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except Exception as exc:  # tracing must never break a request
        print(f"TRACE WARNING: could not write trace: {exc}")
