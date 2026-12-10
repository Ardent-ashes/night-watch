"""Request validation (Problem Statement 7 and 8.4).

validate(body) returns None when the event is well-formed, or an error code
string such as "MISSING_FIELD". Session-dependent checks (UNKNOWN_SESSION,
UNKNOWN_ACCOUNT, duplicates) are done later, in session.py.
"""
import re
from datetime import datetime

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT

RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}

# Field kinds used below.
STR, INT, POS_INT, BOOL, TS = "str", "int", "pos_int", "bool", "ts"
NONNEG = "nonneg_int"   # 0 or more: a count of days, an amount that can be 0

CUSTOMER = {
    "id": STR, "segment": ("enum", SEGMENTS), "age_band": ("enum", AGE_BANDS),
    "account_age_days": NONNEG, "last_active_days": NONNEG,
    "avg_monthly_out": NONNEG, "home_geo": STR,
}
COUNTERPARTY = {"account_id": STR, "bank": STR, "name": STR, "first_seen": "date_or_null"}
BENEFICIARY = {"account_id": STR, "bank": STR, "name": STR}
MERCHANT = {"id": STR, "category": STR, "country": STR}

# Required fields of each event type, besides the envelope.
TYPES = {
    "ANALYST_VERDICT": {"ref_seq": POS_INT, "verdict": ("enum", VERDICTS)},
    "BENEFICIARY_ADD": {"customer": CUSTOMER, "beneficiary": BENEFICIARY},
    "BILL_PAY": {"customer": CUSTOMER, "account_id": STR, "amount": POS_INT, "biller_category": STR},
    "CARD_TXN": {"customer": CUSTOMER, "account_id": STR, "amount": POS_INT, "card_id": STR,
                 "merchant": MERCHANT, "entry_mode": ("enum", ENTRY_MODES)},
    "DEVICE_CHANGE": {"customer": CUSTOMER, "old_device_id": STR, "new_device_id": STR},
    "LOGIN": {"customer": CUSTOMER, "device_id": STR, "geo": STR, "success": BOOL},
    "MFS_CASHOUT": {"customer": CUSTOMER, "account_id": STR, "amount": POS_INT, "agent_id": STR,
                    "geo": STR, "memo": "opt_str"},
    "PASSWORD_RESET": {"customer": CUSTOMER, "device_id": STR, "method": STR},
    "REMITTANCE_IN": {"customer": CUSTOMER, "account_id": STR, "amount": POS_INT, "source_country": STR},
    "RULES_UPDATE": {"rules": "object"},
    "SALARY_CREDIT": {"customer": CUSTOMER, "account_id": STR, "amount": POS_INT, "source": STR},
    "SESSION_END": {},
    "SESSION_START": {"config": "config"},
    "SIM_SWAP": {"customer": CUSTOMER},
    "TRANSFER": {"customer": CUSTOMER, "account_id": STR, "amount": POS_INT, "rail": ("enum", RAILS),
                 "device_id": STR, "geo": STR, "counterparty": COUNTERPARTY, "memo": "opt_str"},
}

CONFIG = {"night_start": TS, "night_end": TS, "hold_capacity_per_hour": NONNEG,
          "gap_timeout_ms": POS_INT, "accounts": "accounts", "rules": "object"}
ACCOUNT = {"account_id": STR, "customer_id": STR, "balance": INT}


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def valid_ts(v):
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def valid_date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _missing(obj, spec):
    """First pass: every required key present and not null (nested too)."""
    for key, kind in spec.items():
        if kind == "opt_str":
            continue
        if kind == "date_or_null":
            if key not in obj:          # key required, null allowed
                return True
            continue
        if obj.get(key) is None:
            return True
        if isinstance(kind, dict) and isinstance(obj[key], dict):
            if _missing(obj[key], kind):
                return True
        if kind == "config" and isinstance(obj[key], dict):
            if _missing(obj[key], CONFIG):
                return True
            accts = obj[key].get("accounts")
            if isinstance(accts, list):
                for a in accts:
                    if isinstance(a, dict) and _missing(a, ACCOUNT):
                        return True
    return False


def _invalid(obj, spec):
    """Second pass: every present field has the right type and a possible value."""
    for key, kind in spec.items():
        v = obj.get(key)
        if kind == "opt_str":
            if v is not None and not isinstance(v, str):
                return True
        elif kind == "date_or_null":
            if v is not None and not valid_date(v):
                return True
        elif kind == STR:
            if not isinstance(v, str):
                return True
        elif kind == INT:
            if not is_int(v):
                return True
        elif kind == POS_INT:
            if not is_int(v) or v <= 0:
                return True
        elif kind == NONNEG:
            if not is_int(v) or v < 0:
                return True
        elif kind == BOOL:
            if not isinstance(v, bool):
                return True
        elif kind == TS:
            if not valid_ts(v):
                return True
        elif kind == "object":
            if not isinstance(v, dict):
                return True
        elif isinstance(kind, tuple):          # ("enum", allowed)
            if not isinstance(v, str) or v not in kind[1]:
                return True
        elif isinstance(kind, dict):
            if not isinstance(v, dict) or _invalid(v, kind):
                return True
        elif kind == "config":
            if not isinstance(v, dict) or _invalid(v, CONFIG):
                return True
        elif kind == "accounts":
            if not isinstance(v, list):
                return True
            for a in v:
                if not isinstance(a, dict) or _invalid(a, ACCOUNT):
                    return True
    return False


def validate(body):
    if not isinstance(body, dict):
        return "MALFORMED_JSON"
    for key in ("session_id", "seq", "type", "ts", "received_at"):
        if body.get(key) is None:
            return "MISSING_FIELD"
    t = body["type"]
    if not isinstance(t, str):
        return "INVALID_FIELD"
    if t not in TYPES:
        return "UNKNOWN_TYPE"
    spec = TYPES[t]
    if _missing(body, spec):
        return "MISSING_FIELD"
    if not isinstance(body["session_id"], str):
        return "INVALID_FIELD"
    if not is_int(body["seq"]) or body["seq"] < 1:
        return "INVALID_FIELD"
    if not valid_ts(body["ts"]) or not valid_ts(body["received_at"]):
        return "INVALID_FIELD"
    if _invalid(body, spec):
        return "INVALID_FIELD"
    return None
