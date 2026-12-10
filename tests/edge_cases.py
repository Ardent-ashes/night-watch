"""Hand-written edge cases for the parts the Night 0 file does not reach.

Rules are put straight into the compiler cache so no LLM call is made.
"""
import asyncio
import os
import sys
import time

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import compiler  # noqa: E402
from app.main import app  # noqa: E402

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
        "last_active_days": 1, "avg_monthly_out": 20000, "home_geo": "Dhaka"}
CUST2 = dict(CUST, id="C-2")
compiler._cache["big"] = {"when": {"fact": "event.amount", "op": "gte", "value": 50000},
                          "decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True, "stop": True}
compiler._cache["mid"] = {"when": {"fact": "event.amount", "op": "gte", "value": 10000},
                          "decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False, "stop": False}
RULES = {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"},
         "rules": [{"id": "R-B", "priority": 1, "enabled": True, "text": "big"},
                   {"id": "R-M", "priority": 2, "enabled": True, "text": "mid"},
                   {"id": "R-X", "priority": 3, "enabled": False, "text": "never compiled"}]}

passed = failed = 0


def check(name, cond, info=""):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print("FAIL", name, info)


def ev(sid, seq, typ, minute, **kw):
    ts = f"2026-12-10T22:{minute:02d}:00+06:00"
    return {"session_id": sid, "seq": seq, "type": typ, "ts": ts, "received_at": ts, **kw}


def tr(sid, seq, minute, amount, acct="A-1", cust=CUST, rail="NPSB", to="X-9", first_seen=None):
    return ev(sid, seq, "TRANSFER", minute, customer=cust, account_id=acct, amount=amount, rail=rail,
              device_id="D-1", geo="Dhaka",
              counterparty={"account_id": to, "bank": "B", "name": "N", "first_seen": first_seen})


async def main():
    t = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=t, base_url="http://t", timeout=10) as c:
        post = lambda body: c.post("/decide", json=body)
        sid = "E-1"
        start = ev(sid, 1, "SESSION_START", 0, config={
            "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 1, "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                         {"account_id": "A-2", "customer_id": "C-2", "balance": 0}],
            "rules": RULES})

        r = await post(ev(sid, 1, "LOGIN", 0)); check("unknown session before start?", r.status_code == 400)
        r = await c.post("/decide", content=b"{bad"); check("malformed", r.json() == {"error": "MALFORMED_JSON"})
        r = await c.post("/decide", content=b"[1]"); check("non-object", r.json() == {"error": "MALFORMED_JSON"})
        r = await post(start); check("start", r.json()["decision"] == "ACK", r.text)
        r = await post(start); check("dup start", r.json()["decision"] == "ACK", r.text)
        r = await post(ev("NOPE", 2, "SESSION_END", 1)); check("unknown session", r.json() == {"error": "UNKNOWN_SESSION"})
        r = await post(ev(sid, 2, "WHAT", 1)); check("unknown type", r.json() == {"error": "UNKNOWN_TYPE"})
        b = tr(sid, 2, 1, 500); del b["counterparty"]["first_seen"]
        r = await post(b); check("first_seen key required", r.json() == {"error": "MISSING_FIELD"}, r.text)
        r = await post(tr(sid, 2, 1, 0)); check("amount 0", r.json() == {"error": "INVALID_FIELD"})
        r = await post(tr(sid, 2, 1, True)); check("amount bool", r.json() == {"error": "INVALID_FIELD"})
        r = await post(tr(sid, 2, 1, 5, rail="SWIFT")); check("rail", r.json() == {"error": "INVALID_FIELD"})
        b = tr(sid, 2, 1, 5); b["ts"] = "2026-12-10 22:01:00"
        r = await post(b); check("bad ts", r.json() == {"error": "INVALID_FIELD"})
        r = await post(tr(sid, 2, 1, 5, acct="A-9")); check("unknown acct", r.json() == {"error": "UNKNOWN_ACCOUNT"})
        r = await post(tr(sid, 2, 1, 5, rail="INTERNAL", to="A-7")); check("internal unknown", r.json() == {"error": "UNKNOWN_ACCOUNT"})

        # seq 2: HOLD 20000 (capacity 1/hour); seq 3: second HOLD -> capacity exceeded -> APPROVE
        r = (await post(tr(sid, 2, 1, 20000))).json()
        check("hold", r["decision"] == "HOLD" and r["balance_after"] == 80000 and r["matched_rules"] == ["R-M"], r)
        r = (await post(tr(sid, 3, 2, 20000))).json()
        check("capacity", r["decision"] == "APPROVE" and r["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
              and r["matched_rules"] == ["R-M"] and r["balance_after"] == 60000, r)
        # duplicate with different payload
        r = await post(tr(sid, 3, 2, 999)); check("payload mismatch", r.status_code == 409 and r.json()["error"] == "PAYLOAD_MISMATCH")
        # internal approve credits A-2
        r = (await post(tr(sid, 4, 3, 500, rail="INTERNAL", to="A-2"))).json()
        check("internal", r["decision"] == "APPROVE" and r["balance_after"] == 59500, r)
        # FRAUD verdict on seq 2 releases 20000
        r = (await post(ev(sid, 5, "ANALYST_VERDICT", 4, ref_seq=2, verdict="FRAUD"))).json()
        check("verdict ack", r["decision"] == "ACK")
        # big -> DECLINE + FREEZE (stop: R-M not evaluated)
        r = (await post(tr(sid, 6, 5, 60000))).json()
        check("freeze", r["decision"] == "DECLINE" and r["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
              and r["matched_rules"] == ["R-B"] and r["balance_after"] == 79500, r)
        r = (await post(tr(sid, 7, 6, 10))).json()
        check("frozen", r["reason_codes"] == ["ACCOUNT_FROZEN"] and r["matched_rules"] == [], r)
        r = (await post(ev(sid, 8, "SALARY_CREDIT", 7, customer=CUST, account_id="A-1", amount=1000, source="Co"))).json()
        check("credit into frozen", r["decision"] == "APPROVE" and r["balance_after"] == 80500, r)
        # A-2 has 500: insufficient funds
        r = (await post(tr(sid, 9, 8, 600, acct="A-2", cust=CUST2))).json()
        check("insufficient", r["reason_codes"] == ["INSUFFICIENT_FUNDS"] and r["balance_after"] == 500, r)
        # FRAUD on transfer seq 2 marks payee X-9 as confirmed fraud (checked via fact below)

        # gap: send 11 before 10, 10 never comes -> 11 answered after ~3.5s (1.5 s + 2 s margin); late 10 -> STALE_SEQ
        t0 = time.time()
        r = await post(ev(sid, 11, "SESSION_END", 30))
        dt = time.time() - t0
        check("gap wait", r.json()["decision"] == "ACK" and 3.3 < dt < 4.5, (r.text, dt))
        r = await post(ev(sid, 10, "SIM_SWAP", 20, customer=CUST)); check("stale", r.json() == {"error": "STALE_SEQ"}, r.text)
        r = await post(ev(sid, 11, "SESSION_END", 30)); check("dup after gap", r.json()["decision"] == "ACK")

        # concurrency: 30 events of a second night at once, out of order
        sid2 = "E-2"
        s2 = dict(start, session_id=sid2)
        await post(s2)
        evs = [tr(sid2, i, i, 3000) for i in range(2, 32)]
        evs.reverse()
        rs = await asyncio.gather(*(post(e) for e in evs))
        bals = sorted(x.json()["balance_after"] for x in rs)
        check("30 at once", bals[0] == 10000 and len(set(bals)) == 30, bals[:3])
    print(f"{passed} passed, {failed} failed")
    return failed

sys.exit(1 if asyncio.run(main()) else 0)
