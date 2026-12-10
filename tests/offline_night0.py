"""Run Night 0 in-process without calling Gemini.

The compiler cache is filled with the compiled form that Rule Language 1.7
publishes for these exact texts, so this tests everything except the LLM step.
"""
import asyncio
import json
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import compiler  # noqa: E402
from app.main import app  # noqa: E402
from tests.replay import main  # noqa: E402

NIGHT = sys.argv[1] if len(sys.argv) > 1 else "../problem_set/Night_Watch_Night_0.json"

ATO02 = {"when": {"all": [
    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
    {"fact": "counterparty.is_new", "op": "eq", "value": True},
    {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
             {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
    "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True, "stop": True}
ATO03 = {"when": {"all": [
    {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
    "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False}

night = json.load(open(NIGHT))
for d in night["deliveries"]:
    ev = d["event"]
    rules = ev.get("rules") or ev.get("config", {}).get("rules")
    for r in (rules or {}).get("rules", []):
        compiler._cache[r["text"]] = ATO02 if r["id"] == "R-ATO-02" else ATO03

fails = asyncio.run(main(NIGHT, "http://test", httpx.ASGITransport(app=app)))
sys.exit(1 if fails else 0)
