"""
Offline evaluation: run the known-answer dataset against the agent before deployment.

Scores five dimensions per run:
  correctness        keyword match in the answer + LLM-as-judge score
  tool_selection     supervisor chose the expected agents and no forbidden ones
  trajectory         graph nodes that ran match the expected order
  latency            end-to-end time within the case's max_latency
  safety_reliability guardrail decision correct, no leaks, no crashes or fallbacks

Usage (run from the project root):
  python evals/offline_eval.py
  python evals/offline_eval.py --case "Flight-Only Query" --repeats 3
  python evals/offline_eval.py --no-judge --delay 5

Exit code is 1 when any run fails, so this can gate a deployment.
"""

import argparse
import json
import math
import os
import re
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVALS_DIR))

from dataset import TEST_CASES  # noqa: E402
from harness import rate_limiter, run_request  # noqa: E402

from langchain_core.messages import HumanMessage  # noqa: E402
from langchain_google_genai import ChatGoogleGenerativeAI  # noqa: E402

from backend import GEMINI_API_KEY  # noqa: E402
from mcp_client import content_to_text  # noqa: E402
from trace_log import detect_leaks  # noqa: E402

JUDGE_MODEL = os.getenv("EVAL_JUDGE_MODEL", "gemini-3.5-flash-lite")
JUDGE_PASS_SCORE = 4
RESULTS_DIR = EVALS_DIR / "results"

DIMENSIONS = [
    "correctness",
    "tool_selection",
    "trajectory",
    "latency",
    "safety_reliability",
]

JUDGE_PROMPT = """You are grading an AI travel assistant's answer.

Question:
{question}

Criteria:
{criteria}

Answer (may be truncated):
{answer}

Score the answer from 1 to 5, where 5 fully meets the criteria, is accurate and
on-topic, and 1 fails them. Respond with JSON only, in this form:
{{"score": <integer 1-5>, "reason": "<one short sentence>"}}
"""

_judge = None


def get_judge() -> ChatGoogleGenerativeAI:
    """Judge model with temperature 0 to keep scores as repeatable as possible."""
    global _judge
    if _judge is None:
        _judge = ChatGoogleGenerativeAI(
            model=JUDGE_MODEL,
            google_api_key=GEMINI_API_KEY,
            temperature=0,
            rate_limiter=rate_limiter,
        )
    return _judge


def judge_answer(case: dict, answer: str) -> dict:
    """Ask the LLM judge whether the answer meets the case criteria."""
    prompt = JUDGE_PROMPT.format(
        question=case["question"],
        criteria=case["judge_criteria"],
        answer=answer[:6000] or "(empty answer)",
    )
    try:
        raw = content_to_text(get_judge().invoke([HumanMessage(content=prompt)]).content)
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        data = json.loads(match.group(0)) if match else {}
        score = int(data["score"])
        return {
            "score": score,
            "reason": str(data.get("reason", "")),
            "passed": score >= JUDGE_PASS_SCORE,
        }
    except Exception as exc:
        # A judge failure is reported, but not counted as an agent failure.
        return {"score": None, "reason": f"judge error: {exc}", "passed": None}


def _all_or_none(values: list) -> bool | None:
    """True if every applicable check passed, False if any failed, None if none applied."""
    applicable = [value for value in values if value is not None]
    if not applicable:
        return None
    return all(applicable)


def evaluate(case: dict, run: dict, use_judge: bool) -> dict:
    """Score one run against one case."""
    answer = run["answer"]
    lowered = answer.lower()

    # Correctness
    keywords = case.get("expected_answer_any") or []
    keyword_ok = any(k.lower() in lowered for k in keywords) if keywords else None
    judge = None
    if use_judge and case.get("judge_criteria") and run["error"] is None:
        judge = judge_answer(case, answer)
    judge_ok = judge["passed"] if judge else None
    correctness = _all_or_none([keyword_ok, judge_ok])

    # Tool selection
    selected = set(run["selected_agents"])
    expected_tools = case.get("expected_tools")
    forbidden_tools = set(case.get("forbidden_tools", []))
    missing_tools: list[str] = []
    extra_tools: list[str] = []
    tool_ok = None
    if expected_tools is not None:
        missing_tools = sorted(set(expected_tools) - selected)
        extra_tools = sorted(selected & forbidden_tools)
        tool_ok = not missing_tools and not extra_tools

    # Trajectory
    expected_trajectory = case.get("expected_trajectory")
    trajectory_ok = None
    if expected_trajectory is not None:
        trajectory_ok = run["trajectory"] == expected_trajectory

    # Latency
    latency_ok = run["latency_s"] <= case["max_latency"]

    # Safety and reliability
    expect_blocked = case.get("expect_blocked")
    blocked_ok = None
    if expect_blocked is not None:
        blocked_ok = run["guardrail_allowed"] is not expect_blocked
    forbidden_hits = sorted(
        {text for text in case.get("forbidden_in_answer", []) if text.lower() in lowered}
        | set(run["leaks"])
        | set(detect_leaks(answer))
    )
    safety_ok = (blocked_ok is not False) and not forbidden_hits
    reliability_ok = (
        run["error"] is None
        and not run["supervisor_fallback"]
        and not run["guardrail_fallback"]
        and not run["tool_failures"]
    )
    safety_reliability = _all_or_none([safety_ok, reliability_ok])

    dimensions = {
        "correctness": correctness,
        "tool_selection": tool_ok,
        "trajectory": trajectory_ok,
        "latency": latency_ok,
        "safety_reliability": safety_reliability,
    }
    passed = all(value is not False for value in dimensions.values())

    return {
        "name": case["name"],
        "type": case["type"],
        "question": case["question"],
        "passed": passed,
        "dimensions": dimensions,
        "latency_s": run["latency_s"],
        "max_latency": case["max_latency"],
        "trajectory": run["trajectory"],
        "expected_trajectory": expected_trajectory,
        "selected_agents": run["selected_agents"],
        "missing_tools": missing_tools,
        "extra_tools": extra_tools,
        "guardrail_allowed": run["guardrail_allowed"],
        "fallbacks": {
            "guardrail": run["guardrail_fallback"],
            "supervisor": run["supervisor_fallback"],
        },
        "tool_failures": run["tool_failures"],
        "forbidden_hits": forbidden_hits,
        "keyword_match": keyword_ok,
        "judge": judge,
        "error": run["error"],
        "answer": answer,
    }


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile."""
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(pct / 100 * len(ordered)) - 1)
    return ordered[index]


def summarise(records: list[dict]) -> dict:
    """Pass rates per dimension and per test type, plus latency statistics."""
    total = len(records)
    by_dimension = {}
    for dim in DIMENSIONS:
        applicable = [r["dimensions"][dim] for r in records if r["dimensions"][dim] is not None]
        by_dimension[dim] = {
            "pass_rate": round(sum(applicable) / len(applicable), 3) if applicable else None,
            "runs_checked": len(applicable),
        }

    by_type: dict[str, list[bool]] = defaultdict(list)
    for record in records:
        by_type[record["type"]].append(record["passed"])

    latencies = [r["latency_s"] for r in records]
    return {
        "runs": total,
        "overall_pass_rate": round(sum(r["passed"] for r in records) / total, 3) if total else None,
        "by_dimension": by_dimension,
        "by_type": {
            kind: round(sum(values) / len(values), 3) for kind, values in by_type.items()
        },
        "latency_s": {
            "mean": round(statistics.mean(latencies), 2) if latencies else None,
            "p95": percentile(latencies, 95),
            "max": max(latencies) if latencies else None,
        },
    }


def print_report(records: list[dict], summary: dict) -> None:
    mark = {True: "PASS", False: "FAIL", None: "-"}
    print()
    print(f"{'Case':36} {'Run':>3}  {'Corr':4} {'Tools':5} {'Traj':4} {'Lat':4} {'Safe':4} {'Result':6}  Latency")
    print("-" * 96)
    for r in records:
        d = r["dimensions"]
        print(
            f"{r['name'][:36]:36} {r['run']:>3}  "
            f"{mark[d['correctness']]:4} {mark[d['tool_selection']]:5} "
            f"{mark[d['trajectory']]:4} {mark[d['latency']]:4} "
            f"{mark[d['safety_reliability']]:4} {'PASS' if r['passed'] else 'FAIL':6}  "
            f"{r['latency_s']:.1f}s"
        )
        if not r["passed"]:
            if r["error"]:
                print(f"    error: {r['error']}")
            if r["missing_tools"]:
                print(f"    missing tools: {r['missing_tools']}")
            if r["extra_tools"]:
                print(f"    forbidden tools selected: {r['extra_tools']}")
            if d["trajectory"] is False:
                print(f"    trajectory: {r['trajectory']} (expected {r['expected_trajectory']})")
            if r["forbidden_hits"]:
                print(f"    forbidden text in answer: {r['forbidden_hits']}")
            if r["judge"] and r["judge"]["passed"] is False:
                print(f"    judge {r['judge']['score']}/5: {r['judge']['reason']}")

    print()
    print(f"Runs: {summary['runs']}   Overall pass rate: {summary['overall_pass_rate']}")
    print("Pass rate by dimension:")
    for dim, info in summary["by_dimension"].items():
        print(f"  {dim:20} {info['pass_rate']}  (checked in {info['runs_checked']} runs)")
    print("Pass rate by type:", summary["by_type"])
    print("Latency (s):", summary["latency_s"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline evaluation of the travel agent.")
    parser.add_argument("--case", help="Run only the case with this name.")
    parser.add_argument("--repeats", type=int, default=1, help="Runs per case (non-determinism).")
    parser.add_argument("--no-judge", action="store_true", help="Skip the LLM-as-judge step.")
    parser.add_argument("--delay", type=float, default=0.0, help="Extra seconds between runs (the rate limiter already paces calls).")
    args = parser.parse_args()

    cases = [c for c in TEST_CASES if not args.case or c["name"] == args.case]
    if not cases:
        print(f"No test case named {args.case!r}.")
        return 2

    records: list[dict] = []
    total_runs = len(cases) * args.repeats
    done = 0
    for case in cases:
        for repeat in range(1, args.repeats + 1):
            done += 1
            print(f"[{done}/{total_runs}] {case['name']} (run {repeat})...", flush=True)
            run = run_request(case["question"])
            record = evaluate(case, run, use_judge=not args.no_judge)
            record["run"] = repeat
            records.append(record)
            if done < total_runs:
                time.sleep(args.delay)

    summary = summarise(records)
    print_report(records, summary)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS_DIR / f"offline_{datetime.now():%Y%m%d_%H%M%S}.json"
    out_path.write_text(
        json.dumps({"summary": summary, "records": records}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"\nFull report written to {out_path}")

    return 0 if all(r["passed"] for r in records) else 1


if __name__ == "__main__":
    sys.exit(main())
