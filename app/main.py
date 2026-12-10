"""Night Watch: HTTP layer. GET /health and POST /decide (Problem Statement 5)."""
import json
import logging
import os
from pathlib import Path


def _load_env_file():
    """Local runs: read KEY=value lines from .env (never committed).
    Variables already set in the environment (e.g. on Render) win."""
    env = Path(__file__).resolve().parent.parent / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if value.strip() and not os.environ.get(key.strip()):
                os.environ[key.strip()] = value.strip()


_load_env_file()

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse

from contextlib import asynccontextmanager  # noqa: E402

from . import compiler  # noqa: E402
from .session import Night
from .validation import MONEY, validate

logging.basicConfig(level=logging.INFO)
@asynccontextmanager
async def lifespan(_app):
    await compiler.warm_up()
    yield


app = FastAPI(title="Night Watch", lifespan=lifespan)
nights = {}   # session_id -> Night


def error(status, code):
    return JSONResponse(status_code=status, content={"error": code})


@app.get("/health")
async def health():
    return {"status": "ok"}


def _reject_constant(name):
    """NaN, Infinity and -Infinity are not valid JSON (Python accepts them by default)."""
    raise ValueError(name)


# Only for the /docs page: a JSON box with an example, so an event can be sent by hand.
# The handler still reads the raw body itself (strict error codes).
_DOCS_BODY = {"requestBody": {"required": True, "content": {"application/json": {
    "schema": {"type": "object"},
    "example": {'session_id': 'DOCS-01', 'seq': 1, 'received_at': '2026-12-10T22:30:00+06:00', 'ts': '2026-12-10T22:30:00+06:00', 'type': 'SESSION_START', 'config': {'night_start': '2026-12-10T22:30:00+06:00', 'night_end': '2026-12-11T04:00:00+06:00', 'hold_capacity_per_hour': 5, 'gap_timeout_ms': 1500, 'accounts': [{'account_id': 'A-113', 'customer_id': 'C-113', 'balance': 80000}], 'rules': {'version': 'R-1', 'default': {'decision': 'APPROVE', 'reason': 'NONE'}, 'rules': [{'id': 'R-ATO-02', 'priority': 10, 'enabled': True, 'text': "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."}]}}}}}}}


@app.post("/decide", openapi_extra=_DOCS_BODY)
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError):
        return error(400, "MALFORMED_JSON")

    code = validate(ev)
    if code:
        return error(400, code)

    sid = ev["session_id"]
    night = nights.get(sid)
    if ev["type"] == "SESSION_START":
        if night is None:
            night = nights[sid] = Night(sid)
    elif night is None:
        return error(400, "UNKNOWN_SESSION")

    # UNKNOWN_ACCOUNT needs the night's accounts, known once SESSION_START is done.
    if ev["type"] in MONEY and night.available:
        if ev["account_id"] not in night.available:
            return error(400, "UNKNOWN_ACCOUNT")
        if (ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL"
                and ev["counterparty"]["account_id"] not in night.available):
            return error(400, "UNKNOWN_ACCOUNT")

    reply = await night.submit(ev)
    return JSONResponse(status_code=reply.status, content=reply.body)
