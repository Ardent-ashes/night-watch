# Night Watch: Byte City AI Hackathon, Mission 01

A real-time fraud rule engine for Byte City Bank. It takes one bank event at a time on
`POST /decide`, applies the risk desk's live rules (written in plain English) and returns
the decision synchronously.

Live service: **https://night-watch-9z1m.onrender.com** (`/health`, `/decide`, interactive docs at `/docs`).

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

## Test results

Run against the deployed service on 10 Dec 2026, rules compiled live by the LLM:

| Suite | Result |
|---|---|
| Night 0 replay (`tests/replay.py`) | 7/7 |
| Team JSON suite (`tests/json_tests`), checks fixed by the documents | 487/487 (498/498 offline, which adds the 422 cases) |
| Edge-case nights (13 nights, bursts of 30, 5 nights at once) | 254/254 |
| Rule translation (`tests/compile_check.py`), Opus 5.5 fast / Haiku 5.5 | 26/26 / 26/26 |

## Design decisions where the documents are open

- **Several matching rules** (none stopping before them): the most severe decision wins
  (DECLINE > HOLD > APPROVE); `reason_codes` are the matched rules' reasons in evaluation order,
  without duplicates, and without `NONE` when a real reason is present.
- **Lost events:** a missing `seq` is given up `gap_timeout_ms` + 2 s after the first event behind it
  arrived, and every missing `seq` before that event is given up at once. The extra 2 s keeps an
  event delayed on the network during a burst from becoming `STALE_SEQ`; a late copy of a really
  dropped event arrives 5.5 s or more after the gap began, so it is still answered `STALE_SEQ`.
- **`type` that is not a string** (for example `5`): `INVALID_FIELD`.
- **Rulesets compile on arrival**, while the event may still be waiting for its turn, so the wait and
  the LLM call overlap.

## Deploy (Render)

- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT` (one worker: all state is in memory)
- Environment: `ANTHROPIC_API_KEY`, optional `OPENAI_API_KEY` (fallback), `LLM_ORDER` (default `opus,claude,luna`; the live service uses `opus,claude`); optional `OPUS_MODEL` (default `claude-opus-5-5`), `OPUS_SPEED` (default `fast`), `CLAUDE_MODEL` (default `claude-haiku-5-5`), `LUNA_MODEL` (default `gpt-6-luna`)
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
