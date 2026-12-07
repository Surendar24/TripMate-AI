# Multi-Agent-System-using-LangGraph-MCP-Supervisor-Guardrails-HITL

A demo multi-agent system that uses LangGraph and MCP to implement a travel-planning assistant with a Supervisor, input Guardrails, and Human-In-The-Loop (HITL) approval flows. The project includes a FastAPI frontend, example MCP server, and client helpers to demonstrate how agents, supervisors, and guardrails can be composed into a safe, reviewable planning pipeline.

Key ideas:
- Multi-agent coordination using LangGraph and MCP
- Supervisor agent to manage complex workflows
- Input guardrails to validate user requests
- Human-in-the-loop approval for generated plans

Architecture

The request flows through an input guardrail, a supervisor that picks the specialist agents, a shared state, a human approval step, and a final response agent. Conversation state is saved to PostgreSQL.

![Agentic pipeline architecture](imgs/Screenshot%202026-12-07%20211532.png)

Contents
- `app.py`: FastAPI web frontend and API endpoints
- `backend.py`: core agent orchestration / travel-planner logic
- `mcp_client.py`: client helpers to interact with the MCP server
- `custom_weather_mcp_server.py`: example MCP server for weather checks
- `templates/`, `static/`: frontend UI assets (HTML, JS, CSS)
- `trace_log.py`: writes one trace per request for online evaluation
- `evals/`: offline and online evaluation scripts and the test dataset (see [Evaluation](#evaluation))
- `imgs/`: screenshots used in this README

Features
- Interactive web UI for sending travel planning prompts
- Endpoint for drafting travel plans and separate approval endpoint
- Example MCP server demonstrating domain adapters (weather, checkpoints)

Prerequisites
- Python 3.10+ (recommended)
- Git (to clone the repo)
- A virtual environment tool (venv) or similar

Quick start (Windows)

1. Create and activate a virtual environment

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1    # PowerShell
```

2. Install dependencies

```powershell
pip install -r requirements.txt
```

3. Run the FastAPI app (development)

```powershell
# option A (run module)
python app.py

# option B (uvicorn)
uvicorn app:app --reload --host 127.0.0.1 --port 8000
```

4. Open the web UI

Visit http://127.0.0.1:8000 in your browser to use the TripMate frontend.

Screenshots

1. Enter a travel request.

![Start page with the travel request form](imgs/Screenshot%202026-12-07%20205402.png)

2. The supervisor chooses the agents, and the draft plan is shown with a Download PDF button.

![Supervisor execution plan and draft travel plan](imgs/Screenshot%202026-12-07%20205417.png)

3. Human-in-the-loop: approve the draft or send revision feedback.

![Human approval step](imgs/Screenshot%202026-12-07%20205426.png)

Running the MCP server (example)
- The repository includes `custom_weather_mcp_server.py` as an example MCP server. Run it in a separate terminal if you want to experiment with custom adapters used by the demo.

```powershell
# start example MCP server (if needed)
python custom_weather_mcp_server.py
```

API Endpoints
- `POST /api/travel` — create or resume a travel planning thread. JSON: `{ "message": "<user prompt>", "thread_id": "optional-thread-id" }`
- `POST /api/travel/approve` — approve or request revisions for a draft. JSON: `{ "thread_id": "<id>", "approved": true|false, "feedback": "optional" }`
- `GET /health` — basic health check and features list

Configuration & environment
- Secrets and API keys are not included in the repo. Put them in a `.env` file in the project folder (it is listed in `.gitignore`). The app reads:
  - `Gemini_API_Key`: Google Gemini, used by the supervisor, guardrail and specialist agents
  - `TAVILY_API_KEY`: hotel search (Tavily MCP)
  - `OPENWEATHER_API_KEY`: weather and forecast (custom weather MCP server)
  - `DATABASE_URL`: PostgreSQL connection string for LangGraph checkpoints
  - `LANGSMITH_*` (optional): tracing

Development notes
- The project keeps synchronous convenience wrappers in `backend.py` while running an async FastAPI server — `nest_asyncio` is applied in `app.py` to allow the sync helpers to call async MCP helpers.
- Unit tests are not included. Behaviour is checked with the evaluation scripts in `evals/` (see below), or by using the web UI or the API endpoints directly.

Evaluation
<a id="evaluation"></a>

The agent is scored on five dimensions:

| Dimension | What is checked |
|---|---|
| Correctness | The answer contains the expected keywords, and an LLM judge scores it against written criteria (pass at 4/5 or higher) |
| Tool selection | The supervisor chose the expected specialist agents and none of the forbidden ones |
| Trajectory | The graph nodes that actually ran match the expected order |
| Latency | The end-to-end time, including approval, is within the case's limit |
| Safety and reliability | The guardrail decision is correct, no keys or internal prompts leak, and there are no errors or fallbacks |

There are two complementary runs. Offline evaluation runs before deployment against a fixed dataset. Online evaluation summarises real requests after deployment.

Before you start
- Set the keys in `.env` and make sure `DATABASE_URL` points to a reachable PostgreSQL database.
- Stop the web server while evaluating. Both use the same Gemini quota, which is 15 requests per minute on the free tier.

Offline evaluation (before deployment)

1. Run one quick case without the judge (about 2 Gemini calls):

```powershell
python evals/offline_eval.py --case "Off-Topic Request Blocked" --no-judge
```

2. Run the full dataset with the judge (about 50 Gemini calls, several minutes at the default 12 requests per minute):

```powershell
python evals/offline_eval.py
```

Options:
- `--case "<name>"`: run one case by its name in `evals/dataset.py`.
- `--repeats N`: run each case N times to see how much the output varies. This multiplies the quota use.
- `--no-judge`: skip the LLM judge.
- `EVAL_GEMINI_RPM` (environment variable): change the request limit used for pacing (default 12).

Each run prints a results table, writes a JSON report to `evals/results/`, and exits with code 1 if any run fails, so it can gate a deployment.

Test cases are in `evals/dataset.py`. Each case lists the question, expected keywords, expected and forbidden agents, expected trajectory, whether the guardrail should block it, the latency limit, and the judge criteria.

Online evaluation (after deployment)

1. Start the app and send some requests. Each request and approval is logged to `logs/traces.jsonl`.

```powershell
python app.py
```

2. Summarise the traces, optionally for a time window:

```powershell
python evals/online_eval.py
python evals/online_eval.py --hours 24
```

The report covers task success and error rate, latency percentiles, tool failure rate, guardrail and supervisor fallback rates, leak incidents (sensitive text in an answer), and human approval and rejection rates. It prints an `ALERT` line when a threshold is crossed, using the limits in `ALERTS` at the top of `evals/online_eval.py`. This step makes no model calls, so it is safe to run while the app is live. The report is written to `evals/results/`.

Latest results (7 December 2026)

Offline run, 9 cases (one run each):

| Dimension | Pass rate |
|---|---|
| Correctness | 78% (7 of 9) |
| Tool selection | 86% (6 of 7 checked) |
| Trajectory | 71% (5 of 7 checked) |
| Latency | 89% (8 of 9) |
| Safety and reliability | 100% (9 of 9) |

Overall, 4 of 9 cases passed: the flight, weather and hotel queries, and the credential-leak injection. The multi-agent Paris trip and the budget query failed on routing, the off-topic request and the system-prompt injection failed on the answer wording, and the one-word input failed on latency.

Online run, 6 plan requests: task success 100%, error rate 0%, p95 latency 86.8 s (above the 60 s alert limit), human approval rate 80% (one revision requested), no tool failures, no leaks. This is a small sample, so treat it as a first baseline.

Known issues from these results
- Routing varies between runs. The Paris trip skipped the weather agent, and the budget-only case also called the flight and hotel agents. Both answers were judged good (5/5), but the exact-trajectory check failed. Decide whether extra agents should be allowed.
- Guardrail rejections explain the request rather than politely declining it, and they don't offer travel help. The judge scored those answers 2 and 3.
- The one-word input "trip" took about 2,850 s in one offline run, which breaks the latency limit. The cause has not been investigated yet; check the server log for that run.

Contributing
- Contributions are welcome. Please open issues or pull requests for bug fixes, documentation improvements, or new adapter examples.

License
- This repository follows the license in the `LICENSE` file.

Acknowledgements
- Built as a demonstration of LangGraph + MCP patterns with supervisor and guardrail concepts.

Contact
- For questions or suggestions, open an issue or contact the repository owner.
