"""Check how well each LLM turns English rules into the exact JSON rule.

usage: python tests/compile_check.py claude:claude-haiku-5-5 luna:gpt-6-luna ...
Cases 1-3 are the Night 0 texts with the answer published in Rule Language 1.7;
the rest were written by us following the desk's conventions (Rule Language 1.7).
"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app.main  # noqa: E402,F401  (loads .env)
from app import compiler  # noqa: E402
from app.features import is_known  # noqa: E402


def L(f, op, v):
    return {"fact": f, "op": op, "value": v}


def R(when, d, r, freeze, stop):
    return {"when": when, "decision": d, "reason": r, "freeze": freeze, "stop": stop}


ATO02 = R({"all": [L("f.mins_since_sim_swap", "lte", 60), L("counterparty.is_new", "eq", True),
                   {"any": [L("event.amount", "gte", 50000), L("f.out_count_10m", "gte", 1)]}]},
          "DECLINE", "ACCOUNT_TAKEOVER", True, True)
CASES = [
    ("If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.", ATO02),
    ("Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules.", ATO02),
    ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.",
     R({"all": [L("f.failed_logins_45m", "gte", 2), L("f.mins_since_sim_swap", "lte", 60)]}, "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("Hold it for the analysts as mule activity and keep checking the rest when 3 or more different accounts have sent transfers to this same payee account in the 15 minutes before this one, counting this transfer too.",
     R(L("f.senders_15m", "gte", 3), "HOLD", "MULE_ACTIVITY", False, False)),
    ("If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this account in the 30 minutes before this one, counting this one as well, is more than 100000 Taka, decline it as mule activity and don't check any further rules.",
     R(L("f.out_sum_30m_inc", "gt", 100000), "DECLINE", "MULE_ACTIVITY", False, True)),
    ("Decline it as card testing and freeze the account if both of these hold: there were at least 3 card payments of 100 Taka or less with the same card in the 10 minutes before this one, and the merchant's country is none of these: \"BD\". Don't check any further rules.",
     R({"all": [L("f.small_card_10m", "gte", 3), L("event.merchant.country", "not_in", ["BD"])]}, "DECLINE", "CARD_TESTING", True, True)),
    ("If the memo contains any of these, ignoring case: \"lottery\", \"prize\", \"পুরস্কার\", and the customer is an elderly customer, hold it as a social engineering scam and keep checking the rest.",
     R({"all": [L("event.memo", "contains_any", ["lottery", "prize", "পুরস্কার"]), L("event.customer.segment", "eq", "ELDERLY")]}, "HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ("If it is not the case that either this event was made in the customer's usual city or the customer was last active less than 180 days before tonight, decline it as a dormant reactivation, freeze the account, and don't check any further rules.",
     R({"not": {"any": [L("txn.geo_is_home", "eq", True), L("event.customer.last_active_days", "lt", 180)]}}, "DECLINE", "DORMANT_REACTIVATION", True, True)),
    ("If the customer's risk score is more than 80, decline it as an account takeover and keep checking the rest.", "UNDEFINED"),
    ("Hold it for the analysts with no fraud reason and keep checking the rest when the amount is equal to the string \"7000\".",
     R(L("event.amount", "eq", "7000"), "HOLD", "NONE", False, False)),
    ("If the method of this customer's latest password reset is one of these: \"CALL_CENTER\", and the customer's latest device change was 30 minutes ago or less, decline it as an account takeover and don't check any further rules.",
     R({"all": [L("f.last_reset_method", "in", ["CALL_CENTER"]), L("f.mins_since_device_change", "lte", 30)]}, "DECLINE", "ACCOUNT_TAKEOVER", False, True)),
    ("Hold it as an account takeover and keep checking the rest when both the customer logged in from 3 or more different devices in the 60 minutes before this event and the amount is at least 200 percent of the customer's average monthly outgoing amount.",
     R({"all": [L("f.devices_60m", "gte", 3), L("txn.amount_pct_of_monthly_avg", "gte", 200)]}, "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("Approve it with no fraud reason and keep checking the rest when the payee's bank is one of an empty list of values, which is never true.",
     R(L("event.counterparty.bank", "in", []), "APPROVE", "NONE", False, False)),
    ("If the payee was added as a beneficiary by this customer less than 10 minutes ago and the transfer is sent by RTGS, decline it as a social engineering scam and don't check any further rules.",
     R({"all": [L("counterparty.mins_since_beneficiary_add", "lt", 10), L("event.rail", "eq", "RTGS")]}, "DECLINE", "SOCIAL_ENGINEERING_SCAM", False, True)),
    ("Freeze the account and decline it as mule activity, and don't check any further rules, when the payee account received transfers from 4 or more different accounts in the 60 minutes before this one, not counting this transfer.",
     R(L("f.payers_60m", "gte", 4), "DECLINE", "MULE_ACTIVITY", True, True)),
    ("If the customer failed to log in at least 3 times in the 25 minutes before this event, hold it for the analysts as an account takeover and keep checking the rest.",
     R(L("f.failed_25m", "gte", 3), "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If the customer failed to log in at least 3 times in the 30 minutes before this event, hold it for the analysts as an account takeover and keep checking the rest.",
     R(L("f.failed_logins_30m", "gte", 3), "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("Decline it with no fraud reason and keep checking the rest. This applies when the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this account in the 30 minutes before this one is 80000 Taka or more.",
     R(L("f.out_sum_30m", "gte", 80000), "DECLINE", "NONE", False, False)),
    ("If the largest MFS cash-out from this account in the 45 minutes before this one is missing or null, approve it with no fraud reason and don't check any further rules.",
     R(L("f.cash_max_45m", "is_missing", None), "APPROVE", "NONE", False, True)),
    ("If the customer's segment is something other than \"STUDENT\" and the age band is one of these: \"46-59\", \"60+\", hold it as a social engineering scam and keep checking the rest.",
     R({"all": [L("event.customer.segment", "neq", "STUDENT"), L("event.customer.age_band", "in", ["46-59", "60+"])]}, "HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ("If it is not the case that all of these hold: the place of this event is the customer's usual city, the hour on a Dhaka clock is at least 6, and the hour is less than 23, then hold it as an account takeover and keep checking the rest.",
     R({"not": {"all": [L("txn.geo_is_home", "eq", True), L("txn.hour", "gte", 6), L("txn.hour", "lt", 23)]}}, "HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If the account sent 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 50 minutes before this one, decline it as mule activity and don't check any further rules.",
     "UNDEFINED50"),
    ("Decline it as a dormant reactivation and freeze the account, and don't check any further rules, if the customer was last active 365 days or more before tonight, the account was opened more than 1000 days ago, and the amount is at least 90 percent of what the customer could still spend from the account just before this event.",
     "NOTEXPR"),
    ("If the payee's name contains any of these, ignoring case: \"traders\", \"invest\", and the payee was first paid by this customer less than 2 days ago, hold it for the analysts as a social engineering scam and keep checking the rest.",
     R({"all": [L("event.counterparty.name", "contains_any", ["traders", "invest"]), L("counterparty.first_seen_days", "lt", 2)]}, "HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ("If the memo of this account's latest earlier transfer or MFS cash-out contains any of these, ignoring case: \"urgent\", decline it as a social engineering scam and keep checking the rest.",
     R(L("f.last_out_memo", "contains_any", ["urgent"]), "DECLINE", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ("Approve it with no fraud reason and don't check any further rules when all of an empty list of conditions are met, which is always true.",
     R({"all": []}, "APPROVE", "NONE", False, True)),
]


def norm(c):
    if isinstance(c, dict) and ("all" in c or "any" in c):
        k = "all" if "all" in c else "any"
        return {k: sorted((norm(x) for x in c[k]), key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))}
    if isinstance(c, dict) and "not" in c:
        return {"not": norm(c["not"])}
    return {"fact": c.get("fact"), "op": c.get("op"), "value": c.get("value")}


def same(got, want):
    if want == "UNDEFINED50":     # no 50-minute out_count exists: the leaf must read an undefined keyword
        w = got["when"]
        return ("fact" in w and not is_known(w["fact"]) and w["op"] == "gte" and w["value"] == 2
                and (got["decision"], got["reason"], got["freeze"], got["stop"]) == ("DECLINE", "MULE_ACTIVITY", False, True))
    if want == "NOTEXPR":         # "90 percent of the balance" cannot be said with these keywords (needs arithmetic)
        return got["decision"] == "DECLINE" and got["freeze"] is True and got["stop"] is True
    if want == "UNDEFINED":
        w = got["when"]
        return ("fact" in w and not is_known(w["fact"]) and w["op"] == "gt" and w["value"] == 80
                and got["decision"] == "DECLINE" and got["reason"] == "ACCOUNT_TAKEOVER" and got["stop"] is False)
    return norm(got["when"]) == norm(want["when"]) and all(got[k] == want[k] for k in ("decision", "reason", "freeze", "stop"))


async def run(spec):
    kind, model = spec.split(":", 1)
    if kind == "opus":
        compiler.OPUS_MODEL = model
        fn = compiler._ask_opus
    elif kind == "luna":
        compiler.LUNA_MODEL = model
        fn = compiler._ask_luna
    else:
        compiler.CLAUDE_MODEL = model
        fn = compiler._ask_claude

    async def one(i, text, want):
        t = time.time()
        try:
            got = await asyncio.wait_for(fn(compiler.PROMPT + json.dumps(text, ensure_ascii=False)), 20)
            ok = same(got, want)
        except Exception as e:
            got, ok = f"{type(e).__name__}: {str(e)[:120]}", False
        return i, ok, time.time() - t, got

    res = []
    for i, (text, want) in enumerate(CASES, 1):   # one at a time: free tiers limit bursts
        res.append(await one(i, text, want))
    good = sum(ok for _, ok, _, _ in res)
    slow = max(dt for _, _, dt, _ in res)
    print(f"\n== {spec}: {good}/{len(CASES)} correct, slowest {slow:.1f}s")
    for i, ok, dt, got in res:
        if not ok:
            print(f"  case {i} WRONG ({dt:.1f}s): {json.dumps(got, ensure_ascii=False) if isinstance(got, dict) else got}")


async def main():
    for spec in sys.argv[1:]:
        await run(spec)

asyncio.run(main())
