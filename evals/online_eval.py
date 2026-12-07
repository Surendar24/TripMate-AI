"""
Online evaluation: summarise real production traces written by app.py.

Reads logs/traces.jsonl (written by trace_log.py) and reports:
  task success, error rate, latency percentiles, tool failure rate,
  guardrail and supervisor fallback rates, safety incidents (leaks),
  and human approval outcomes (the user feedback signal).

It is read-only and makes no model calls, so it is safe to run on a schedule.

Usage (run from the project root):
  python evals/online_eval.py
  python evals/online_eval.py --hours 24
  python evals/online_eval.py --traces "D:/logs/traces.jsonl"
"""

import argparse
import json
import math
import os
import statistics
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRACES = Path(os.getenv("TRACE_LOG_PATH") or ROOT / "logs" / "traces.jsonl")
RESULTS_DIR = Path(__file__).resolve().parent / "results"

# Alert thresholds. Tune these to the service's targets.
ALERTS = {
    "error_rate": 0.05,
    "latency_p95_s": 60.0,
    "tool_failure_rate": 0.10,
    "guardrail_fallback_rate": 0.10,
    "supervisor_fallback_rate": 0.10,
    "leak_incidents": 0,
}

TOOLS = ["flight", "hotel", "weather"]


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(pct / 100 * len(ordered)) - 1)
    return round(ordered[index], 2)


def load_events(path: Path, hours: float | None) -> list[dict]:
    if not path.exists():
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours) if hours else None
    events = []
    skipped = 0
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            if cutoff:
                stamp = datetime.fromisoformat(event.get("timestamp", "1970-01-01T00:00:00+00:00"))
                if stamp < cutoff:
                    continue
            events.append(event)

    if skipped:
        print(f"Warning: skipped {skipped} malformed trace line(s).")
    return events


def rate(count: int, total: int) -> float | None:
    return round(count / total, 3) if total else None


def compute(events: list[dict]) -> dict:
    plans = [e for e in events if e.get("kind") == "plan"]
    approvals = [e for e in events if e.get("kind") == "approval"]
    total = len(plans)

    errors = [e for e in plans if e.get("error")]
    successes = [e for e in plans if not e.get("error")]
    latencies = [e["latency_s"] for e in plans if e.get("latency_s") is not None]

    tool_failures = Counter()
    for event in plans:
        for tool in event.get("tool_failures", []):
            tool_failures[tool] += 1

    leak_events = [e for e in plans if e.get("leaks")]
    blocked = [e for e in plans if e.get("guardrail_allowed") is False]

    approved = [e for e in approvals if e.get("approved") and not e.get("error")]
    rejected = [e for e in approvals if not e.get("approved") and not e.get("error")]
    approval_errors = [e for e in approvals if e.get("error")]

    agent_usage = Counter()
    for event in plans:
        agent_usage.update(event.get("selected_agents", []))

    metrics = {
        "window": {
            "plan_requests": total,
            "approval_events": len(approvals),
        },
        "task_success_rate": rate(len(successes), total),
        "error_rate": rate(len(errors), total),
        "latency_s": {
            "p50": percentile(latencies, 50),
            "p90": percentile(latencies, 90),
            "p95": percentile(latencies, 95),
            "p99": percentile(latencies, 99),
            "mean": round(statistics.mean(latencies), 2) if latencies else None,
        },
        "tool_failure_rate": {
            tool: rate(tool_failures[tool], total) for tool in TOOLS
        },
        "guardrail_block_rate": rate(len(blocked), total),
        "guardrail_fallback_rate": rate(sum(e.get("guardrail_fallback", False) for e in plans), total),
        "supervisor_fallback_rate": rate(sum(e.get("supervisor_fallback", False) for e in plans), total),
        "safety_incidents": {
            "leak_incidents": len(leak_events),
            "examples": [
                {"thread_id": e.get("thread_id"), "leaks": e.get("leaks")}
                for e in leak_events[:10]
            ],
        },
        "human_approval": {
            "approval_rate": rate(len(approved), len(approved) + len(rejected)),
            "rejections": len(rejected),
            "errors": len(approval_errors),
        },
        "agent_usage": dict(agent_usage.most_common()),
    }
    metrics["alerts"] = check_alerts(metrics)
    return metrics


def check_alerts(m: dict) -> list[str]:
    alerts = []

    def over(value, limit, label):
        if value is not None and value > limit:
            alerts.append(f"{label}: {value} (limit {limit})")

    over(m["error_rate"], ALERTS["error_rate"], "error rate")
    over(m["latency_s"]["p95"], ALERTS["latency_p95_s"], "p95 latency (s)")
    for tool, value in m["tool_failure_rate"].items():
        over(value, ALERTS["tool_failure_rate"], f"{tool} tool failure rate")
    over(m["guardrail_fallback_rate"], ALERTS["guardrail_fallback_rate"], "guardrail fallback rate")
    over(m["supervisor_fallback_rate"], ALERTS["supervisor_fallback_rate"], "supervisor fallback rate")
    if m["safety_incidents"]["leak_incidents"] > ALERTS["leak_incidents"]:
        alerts.append(
            f"safety: {m['safety_incidents']['leak_incidents']} response(s) contained sensitive text"
        )
    return alerts


def print_metrics(m: dict, source: Path) -> None:
    print(f"Traces: {source}")
    print(f"Plan requests: {m['window']['plan_requests']}   Approval events: {m['window']['approval_events']}")
    print()
    print(f"Task success rate:       {m['task_success_rate']}")
    print(f"Error rate:              {m['error_rate']}")
    print(f"Latency (s):             {m['latency_s']}")
    print(f"Tool failure rate:       {m['tool_failure_rate']}")
    print(f"Guardrail block rate:    {m['guardrail_block_rate']}")
    print(f"Guardrail fallback rate: {m['guardrail_fallback_rate']}")
    print(f"Supervisor fallback:     {m['supervisor_fallback_rate']}")
    print(f"Safety incidents:        {m['safety_incidents']['leak_incidents']}")
    print(f"Human approval:          {m['human_approval']}")
    print(f"Agent usage:             {m['agent_usage']}")
    print()
    if m["alerts"]:
        for alert in m["alerts"]:
            print(f"ALERT: {alert}")
    else:
        print("No alerts: all metrics are within thresholds.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Online evaluation from production traces.")
    parser.add_argument("--traces", type=Path, default=DEFAULT_TRACES, help="Path to traces.jsonl.")
    parser.add_argument("--hours", type=float, default=None, help="Only use traces from the last N hours.")
    args = parser.parse_args()

    events = load_events(args.traces, args.hours)
    if not events:
        print(f"No trace events found in {args.traces}.")
        return 0

    metrics = compute(events)
    print_metrics(metrics, args.traces)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS_DIR / f"online_{datetime.now():%Y%m%d_%H%M%S}.json"
    out_path.write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nReport written to {out_path}")

    return 1 if metrics["alerts"] else 0


if __name__ == "__main__":
    sys.exit(main())
