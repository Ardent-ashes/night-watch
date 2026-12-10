"""Night Watch: HTTP layer. GET /health and POST /decide (Problem Statement 5)."""
import json
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .session import Night
from .validation import MONEY, validate

logging.basicConfig(level=logging.INFO)
app = FastAPI(title="Night Watch")
nights = {}   # session_id -> Night


def error(status, code):
    return JSONResponse(status_code=status, content={"error": code})


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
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
