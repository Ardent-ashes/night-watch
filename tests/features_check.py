"""Every feature and built-in fact, checked on a hand-built night.

Expected values were worked out by hand from the keyword table (Rule Language 2).
One rule reads every keyword (with is_missing, so it never changes a decision),
which makes the service report all of them in `facts`.
"""
import asyncio
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import compiler  # noqa: E402
from app.features import BUILTINS, FEATURES  # noqa: E402
from app.main import app  # noqa: E402

ALL = sorted(BUILTINS) + sorted(FEATURES)
compiler._cache["reads everything"] = {
    "when": {"any": [{"fact": f, "op": "is_missing", "value": None} for f in ALL]},
    "decision": "APPROVE", "reason": "NONE", "freeze": False, "stop": False}
RULES = {"version": "F", "default": {"decision": "APPROVE", "reason": "NONE"},
         "rules": [{"id": "R-ALL", "priority": 1, "enabled": True, "text": "reads everything"}]}

C1 = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
      "last_active_days": 1, "avg_monthly_out": 20000, "home_geo": "Dhaka"}
C2 = dict(C1, id="C-2")
SID = "F-1"
seq = 0


def ev(minute, typ, **kw):
    global seq
    seq += 1
    ts = f"2026-12-10T22:{minute:02d}:00+06:00"
    return {"session_id": SID, "seq": seq, "type": typ, "ts": ts, "received_at": ts, **kw}


def tr(minute, acct, cust, dev, amount, to, first_seen=None, geo="Dhaka", memo=None):
    e = ev(minute, "TRANSFER", customer=cust, account_id=acct, amount=amount, rail="NPSB",
           device_id=dev, geo=geo,
           counterparty={"account_id": to, "bank": "B", "name": "N", "first_seen": first_seen})
    if memo is not None:
        e["memo"] = memo
    return e


def card(minute, amount):
    return ev(minute, "CARD_TXN", customer=C1, account_id="A-1", amount=amount, card_id="K-1",
              merchant={"id": "M-1", "category": "GROCERY", "country": "BD"}, entry_mode="ONLINE")


def cash(minute, amount, agent, memo=None):
    e = ev(minute, "MFS_CASHOUT", customer=C1, account_id="A-1", amount=amount, agent_id=agent, geo="Dhaka")
    if memo is not None:
        e["memo"] = memo
    return e


BAL = 1_000_000
NIGHT = [
    ev(0, "SESSION_START", config={
        "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
        "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": BAL},
                     {"account_id": "A-2", "customer_id": "C-2", "balance": BAL}],
        "rules": RULES}),
    ev(0, "LOGIN", customer=C1, device_id="D-1", geo="Dhaka", success=False),
    ev(5, "LOGIN", customer=C1, device_id="D-2", geo="Dhaka", success=False),
    ev(10, "LOGIN", customer=C1, device_id="D-1", geo="Dhaka", success=True),
    ev(12, "PASSWORD_RESET", customer=C1, device_id="D-1", method="SMS_OTP"),
    ev(15, "DEVICE_CHANGE", customer=C1, old_device_id="D-1", new_device_id="D-3"),
    ev(20, "SIM_SWAP", customer=C1),
    ev(25, "BENEFICIARY_ADD", customer=C1, beneficiary={"account_id": "X-9", "bank": "B", "name": "N"}),
    tr(30, "A-1", C1, "D-3", 20000, "X-9", memo="gift"),            # seq 9
    cash(32, 5000, "AG-1", memo="cash"),
    cash(34, 7000, "AG-2"),
    card(35, 50),
    card(36, 80),
    ev(37, "BILL_PAY", customer=C1, account_id="A-1", amount=1000, biller_category="ELECTRICITY"),
    tr(38, "A-2", C2, "D-3", 15000, "X-9", first_seen="2026-12-01"),
]
CHECK_TRANSFER = tr(40, "A-1", C1, "D-3", 30000, "X-9", geo="Khulna")   # seq 16
EXPECT_TRANSFER = {
    "f.failed_logins_20m": 0, "f.failed_logins_30m": 0, "f.failed_logins_45m": 2, "f.failed_logins_60m": 2,
    "f.failed_25m": 0, "f.mins_since_fail": 35, "f.mins_since_login": 30,
    "f.last_reset_method": "SMS_OTP", "f.mins_since_reset": 28,
    "f.mins_since_device_change": 25, "f.new_device": "D-3", "f.mins_since_sim_swap": 20,
    "counterparty.mins_since_beneficiary_add": 15, "counterparty.is_new": True,
    "counterparty.first_seen_days": None, "counterparty.confirmed_fraud": False,
    "f.out_count_10m": 6, "f.out_count_15m": 6, "f.out_count_20m": 6, "f.out_count_25m": 6,
    "f.out_count_30m": 6, "f.out_cnt_60m": 6,
    "f.out_sum_15m": 33130, "f.out_sum_30m": 33130, "f.out_sum_60m": 33130, "f.out_sum_90m": 33130,
    "f.out_sum_30m_inc": 63130, "f.mins_since_out": 3, "f.tr_max_60m": 20000, "f.out_new_sum_90m": 20000,
    "f.cashouts_10m": 2, "f.cash_max_45m": 7000, "f.cash_count_60m": 2, "f.agents_90m": 2,
    "f.bills_20m": 1,
    "f.card_30m": None, "f.card_cnt_5m": None, "f.card_count_10m": None, "f.card_txn_15m": None,
    "f.card_max_30m": None, "f.card_max_120m": None, "f.small_card_10m": None,
    "f.cp_senders_30m": 2, "f.senders_15m": 2, "f.payers_60m": 2, "f.senders_to_cp_60m": 2,
    "f.cust_amt_60m": 20000, "f.dev_big_60m": 2, "f.dev_fail_30m": 0, "f.dev_people_60m": 2,
    "f.devices_60m": 2, "f.last_memo": "gift", "f.last_out_memo": None,
    "txn.hour": 22, "txn.geo_is_home": False, "txn.amount_pct_of_monthly_avg": 150,
    "account.balance": BAL - 20000 - 5000 - 7000 - 50 - 80 - 1000,
}
CHECK_CARD = card(41, 90)                                                   # seq 17
EXPECT_CARD = {
    "f.card_cnt_5m": 1, "f.card_count_10m": 2, "f.card_txn_15m": 2, "f.card_30m": 2,
    "f.small_card_10m": 2, "f.card_max_30m": 80, "f.card_max_120m": 90,
    "txn.geo_is_home": None, "counterparty.is_new": None, "f.cp_senders_30m": None,
    "f.dev_big_60m": None, "f.mins_since_out": 1, "f.out_count_10m": 6,  # 22:30 transfer is outside [22:31, 22:41]
    "f.agents_90m": 2, "txn.amount_pct_of_monthly_avg": 0,
}
VERDICT = ev(42, "ANALYST_VERDICT", ref_seq=9, verdict="FRAUD")             # seq 18
CHECK_FRAUD = tr(43, "A-2", C2, "D-9", 100, "X-9", first_seen="2026-12-01")  # seq 19
EXPECT_FRAUD = {"counterparty.confirmed_fraud": True, "counterparty.first_seen_days": 9,
                "counterparty.is_new": False, "f.payers_60m": 2, "f.senders_15m": 2,
                "f.dev_people_60m": 0, "f.devices_60m": 0}


async def main():
    bad = 0
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        for e in NIGHT:
            r = await c.post("/decide", json=e)
            assert r.status_code == 200, (e["seq"], r.text)
        for e, want in ((CHECK_TRANSFER, EXPECT_TRANSFER), (CHECK_CARD, EXPECT_CARD),
                        (VERDICT, None), (CHECK_FRAUD, EXPECT_FRAUD)):
            r = await c.post("/decide", json=e)
            got = r.json()
            if want is None:
                continue
            facts = got.get("facts", {})
            missing_keys = [k for k in ALL if k not in facts]
            if missing_keys:
                print(f"seq {e['seq']}: facts not reported: {missing_keys}")
                bad += 1
            for k, v in want.items():
                if facts.get(k, "ABSENT") != v:
                    print(f"seq {e['seq']} {e['type']}: {k} = {facts.get(k, 'ABSENT')!r}, want {v!r}")
                    bad += 1
    total = len(EXPECT_TRANSFER) + len(EXPECT_CARD) + len(EXPECT_FRAUD)
    print(f"{total - bad}/{total} fact checks correct")
    return bad

sys.exit(1 if asyncio.run(main()) else 0)
