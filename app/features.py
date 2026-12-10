"""Facts and features (Rule Language 1.5, 1.6 and the keyword table).

get_fact(name, ctx) returns the value of one keyword for the current event,
or MISSING. ctx carries the current event, the night's history and the bank
state needed by the built-in facts.
"""
import re
from datetime import datetime, date

MISSING = object()

OUT4 = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}

# Every event.* keyword the table defines.
EVENT_FIELDS = {
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band", "event.customer.account_age_days",
    "event.customer.last_active_days", "event.customer.avg_monthly_out", "event.customer.home_geo",
    "event.geo", "event.device_id", "event.rail", "event.memo",
    "event.counterparty.account_id", "event.counterparty.bank", "event.counterparty.name",
    "event.counterparty.first_seen", "event.agent_id", "event.card_id", "event.merchant.id",
    "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country", "event.success",
    "event.old_device_id", "event.new_device_id", "event.method",
    "event.beneficiary.account_id", "event.beneficiary.bank", "event.beneficiary.name",
    "event.ref_seq", "event.verdict",
}

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


class Ctx:
    def __init__(self, event, ts, history, available_before, confirmed_fraud):
        self.event = event            # dict
        self.ts = ts                  # datetime
        self.history = history        # list of (event dict, datetime), seq order
        self.available_before = available_before
        self.confirmed_fraud = confirmed_fraud  # set of payee account ids


def path(ev, dotted):
    cur = ev
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


# ---- keys -----------------------------------------------------------------
KEYS = {
    "account": "account_id",
    "customer": "customer.id",
    "card": "card_id",
    "device": "device_id",
    "payee": "counterparty.account_id",
}


def _window(ctx, types, key, minutes, include_current, where=None):
    """Events of `types` sharing `key` with the current event, ts in [t-W, t]."""
    kv = path(ctx.event, KEYS[key])
    if kv is MISSING:
        return None                   # feature is missing
    out = []
    for ev, ts in ctx.history:
        if ev["type"] not in types:
            continue
        if path(ev, KEYS[key]) != kv:
            continue
        if minutes is not None:
            d = (ctx.ts - ts).total_seconds()
            if d < 0 or d > minutes * 60:
                continue
        if where and not where(ev):
            continue
        out.append(ev)
    if include_current and ctx.event["type"] in types and (not where or where(ctx.event)):
        out.append(ctx.event)
    return out


def _count(ctx, types, key, minutes, include_current=False, where=None):
    evs = _window(ctx, types, key, minutes, include_current, where)
    return MISSING if evs is None else len(evs)


def _distinct(ctx, types, key, minutes, field, include_current=False):
    evs = _window(ctx, types, key, minutes, include_current)
    if evs is None:
        return MISSING
    vals = set()
    for ev in evs:
        v = path(ev, field)
        if v is not MISSING:
            vals.add((type(v).__name__, repr(v)))
    return len(vals)


def _sum(ctx, types, key, minutes, include_current=False, where=None):
    evs = _window(ctx, types, key, minutes, include_current, where)
    if evs is None:
        return MISSING
    return sum(ev["amount"] for ev in evs if isinstance(ev.get("amount"), int))


def _max(ctx, types, key, minutes, include_current=False):
    evs = _window(ctx, types, key, minutes, include_current)
    if evs is None:
        return MISSING
    amts = [ev["amount"] for ev in evs if isinstance(ev.get("amount"), int)]
    return max(amts) if amts else MISSING


def _latest(ctx, types, key, where=None):
    kv = path(ctx.event, KEYS[key])
    if kv is MISSING:
        return None
    for ev, ts in reversed(ctx.history):
        if ev["type"] in types and path(ev, KEYS[key]) == kv and (not where or where(ev)):
            return ev, ts
    return None


def _mins_since(ctx, types, key, where=None):
    hit = _latest(ctx, types, key, where)
    if hit is None:
        return MISSING
    return int((ctx.ts - hit[1]).total_seconds() // 60)


def _latest_field(ctx, types, key, field):
    hit = _latest(ctx, types, key)
    if hit is None:
        return MISSING
    return path(hit[0], field)


failed = lambda ev: ev.get("success") is False
succeeded = lambda ev: ev.get("success") is True
big = lambda ev: isinstance(ev.get("amount"), int) and ev["amount"] >= 10000
small = lambda ev: isinstance(ev.get("amount"), int) and ev["amount"] <= 100
new_payee = lambda ev: path(ev, "counterparty.first_seen") is MISSING

FEATURES = {
    "f.agents_90m": lambda c: _distinct(c, {"MFS_CASHOUT"}, "account", 90, "agent_id", True),
    "f.bills_20m": lambda c: _count(c, {"BILL_PAY"}, "account", 20),
    "f.card_30m": lambda c: _count(c, {"CARD_TXN"}, "card", 30),
    "f.card_cnt_5m": lambda c: _count(c, {"CARD_TXN"}, "card", 5),
    "f.card_count_10m": lambda c: _count(c, {"CARD_TXN"}, "card", 10),
    "f.card_max_120m": lambda c: _max(c, {"CARD_TXN"}, "card", 120, True),
    "f.card_max_30m": lambda c: _max(c, {"CARD_TXN"}, "card", 30),
    "f.card_txn_15m": lambda c: _count(c, {"CARD_TXN"}, "card", 15),
    "f.cash_count_60m": lambda c: _count(c, {"MFS_CASHOUT"}, "customer", 60),
    "f.cash_max_45m": lambda c: _max(c, {"MFS_CASHOUT"}, "account", 45),
    "f.cashouts_10m": lambda c: _count(c, {"MFS_CASHOUT"}, "account", 10),
    "f.cp_senders_30m": lambda c: _distinct(c, {"TRANSFER"}, "payee", 30, "account_id", True),
    "f.cust_amt_60m": lambda c: _sum(c, {"TRANSFER", "LOGIN"}, "customer", 60),
    "f.dev_big_60m": lambda c: _count(c, {"TRANSFER", "MFS_CASHOUT"}, "device", 60, where=big),
    "f.dev_fail_30m": lambda c: _count(c, {"LOGIN"}, "device", 30, where=failed),
    "f.dev_people_60m": lambda c: _distinct(c, {"LOGIN", "TRANSFER"}, "device", 60, "customer.id"),
    "f.devices_60m": lambda c: _distinct(c, {"LOGIN"}, "customer", 60, "device_id"),
    "f.failed_25m": lambda c: _count(c, {"LOGIN"}, "customer", 25, where=failed),
    "f.last_memo": lambda c: _latest_field(c, {"TRANSFER"}, "account", "memo"),
    "f.last_out_memo": lambda c: _latest_field(c, {"TRANSFER", "MFS_CASHOUT"}, "account", "memo"),
    "f.last_reset_method": lambda c: _latest_field(c, {"PASSWORD_RESET"}, "customer", "method"),
    "f.mins_since_device_change": lambda c: _mins_since(c, {"DEVICE_CHANGE"}, "customer"),
    "f.mins_since_fail": lambda c: _mins_since(c, {"LOGIN"}, "customer", failed),
    "f.mins_since_login": lambda c: _mins_since(c, {"LOGIN"}, "customer", succeeded),
    "f.mins_since_out": lambda c: _mins_since(c, OUT4, "account"),
    "f.mins_since_reset": lambda c: _mins_since(c, {"PASSWORD_RESET"}, "customer"),
    "f.mins_since_sim_swap": lambda c: _mins_since(c, {"SIM_SWAP"}, "customer"),
    "f.new_device": lambda c: _latest_field(c, {"DEVICE_CHANGE"}, "customer", "new_device_id"),
    "f.out_cnt_60m": lambda c: _count(c, OUT4, "account", 60),
    "f.out_new_sum_90m": lambda c: _sum(c, {"TRANSFER"}, "account", 90, where=new_payee),
    "f.out_sum_30m_inc": lambda c: _sum(c, OUT4, "account", 30, True),
    "f.payers_60m": lambda c: _distinct(c, {"TRANSFER"}, "payee", 60, "account_id"),
    "f.senders_15m": lambda c: _distinct(c, {"TRANSFER"}, "payee", 15, "account_id", True),
    "f.senders_to_cp_60m": lambda c: _distinct(c, {"TRANSFER"}, "payee", 60, "account_id", True),
    "f.small_card_10m": lambda c: _count(c, {"CARD_TXN"}, "card", 10, where=small),
    "f.tr_max_60m": lambda c: _max(c, {"TRANSFER"}, "account", 60),
}
for n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{n}m"] = (
        lambda c, n=n: _count(c, {"LOGIN"}, "customer", n, where=failed))
for n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{n}m"] = lambda c, n=n: _count(c, OUT4, "account", n)
for n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{n}m"] = lambda c, n=n: _sum(c, OUT4, "account", n)


def _builtin(name, c):
    ev = c.event
    t = ev["type"]
    if name == "account.balance":
        return c.available_before if t in OUT4 else MISSING
    if name == "txn.hour":
        return c.ts.hour if t in OUT4 else MISSING
    if name == "txn.geo_is_home":
        if t not in OUT4 or path(ev, "geo") is MISSING:
            return MISSING
        return ev["geo"] == path(ev, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        if t not in OUT4:
            return MISSING
        return (ev["amount"] * 100) // max(1, ev["customer"]["avg_monthly_out"])
    if t != "TRANSFER":
        return MISSING
    cp = ev["counterparty"]
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return MISSING
        return (c.ts.date() - date.fromisoformat(fs)).days
    if name == "counterparty.confirmed_fraud":
        return cp["account_id"] in c.confirmed_fraud
    if name == "counterparty.mins_since_beneficiary_add":
        payee = cp["account_id"]
        hit = _latest(c, {"BENEFICIARY_ADD"}, "customer",
                      where=lambda e: path(e, "beneficiary.account_id") == payee)
        if hit is None:
            return MISSING
        return int((c.ts - hit[1]).total_seconds() // 60)
    return MISSING


def is_known(name):
    return name in EVENT_FIELDS or name in BUILTINS or name in FEATURES


def get_fact(name, c):
    if not isinstance(name, str):
        return MISSING
    if name in EVENT_FIELDS:
        return path(c.event, name[len("event."):])
    if name in BUILTINS:
        return _builtin(name, c)
    if name in FEATURES:
        return FEATURES[name](c)
    return MISSING
