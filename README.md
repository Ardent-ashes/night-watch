# Night Watch: Byte City AI Hackathon, Mission 01

A real-time fraud rule engine for Byte City Bank. It takes one bank event at a time on
`POST /decide`, applies the risk desk's live rules (written in plain English) and returns
the decision synchronously.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | `{"status":"ok"}` |
| POST | `/decide` | one event in, one decision out (Problem Statement 7 and 8) |

## How it works

| File | What it does |
|---|---|
| `app/main.py` | HTTP layer: JSON parsing, error responses, UNKNOWN_SESSION / UNKNOWN_ACCOUNT |
| `app/validation.py` | Required fields, types and enums of every event type (MISSING_FIELD, INVALID_FIELD, ...) |
| `app/session.py` | One night: puts events back in `seq` order, waits `gap_timeout_ms` for a missing event, then gives it up; duplicates get the first reply; balances, holds, hold capacity per hour, freezes, analyst verdicts |
| `app/compiler.py` | Turns each English rule into an exact JSON rule with an LLM (Claude Opus 5.5 in fast mode, falling back to Claude Haiku 5.5, then GPT-6 Luna), checks the result, caches it by rule text |
| `app/engine.py` | Evaluates conditions with the strict operator semantics (missing facts, strict types, NFC + lower-case `contains_any`), runs rules by priority, builds `facts` |
| `app/features.py` | Every built-in fact and feature of the keyword table, computed from the night's history |

Every night is processed strictly in `seq` order under its own lock, so concurrent requests
can never overspend an account.

## Run locally

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                 # then paste ANTHROPIC_API_KEY / OPENAI_API_KEY
uvicorn app.main:app --port 8000
```

Tests:

```bash
python tests/offline_night0.py ../problem_set/Night_Watch_Night_0.json   # Night 0, no LLM call
python tests/edge_cases.py                                              # validation, ledger, ordering, concurrency
python tests/features_check.py                                          # every feature and built-in fact
python tests/replay.py ../problem_set/Night_Watch_Night_0.json http://127.0.0.1:8000   # full run, live LLM
python tests/compile_check.py opus:claude-opus-5-5 claude:claude-haiku-5-5       # rule-translation accuracy
```

## Deploy (Render)

- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Environment: `ANTHROPIC_API_KEY`, optional `OPENAI_API_KEY` (fallback), `LLM_ORDER` (default `opus,claude,luna`); optional `OPUS_MODEL` (default `claude-opus-5-5`), `OPUS_SPEED` (default `fast`), `CLAUDE_MODEL` (default `claude-haiku-5-5`), `LUNA_MODEL` (default `gpt-6-luna`)
- Health check path: `/health`

## Tech stack

Python 3.12, FastAPI, Uvicorn, Pydantic, httpx, Anthropic Python SDK (`anthropic`), OpenAI Python SDK (`openai`).
State is kept in memory per `session_id`.

## AI models and tools used

Runtime (translating the English rule texts into JSON rules, tried in this order):
- **Claude Opus 5.5, fast mode** (Anthropic, via `anthropic`): primary. 26/26 test rules correct in `tests/compile_check.py`, about 1-3 s per rule. The fixed instructions are prompt-cached.
- **Claude Haiku 5.5** (Anthropic): first fallback (also 26/26).
- **GPT-6 Luna** (OpenAI, via `openai`): second fallback.

While building:
- **Claude Code** (Anthropic): AI coding assistant used while writing this code.

## Credits

FastAPI, Uvicorn, Pydantic, httpx, the Anthropic and OpenAI Python SDKs (open source).
