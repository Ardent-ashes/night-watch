"""Condition evaluation and rule running (Rule Language 1.2 - 1.4)."""
import unicodedata

from .features import MISSING, get_fact, is_known

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _is_num(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _same_type(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if _is_num(a) and _is_num(b):
        return True
    return type(a) is type(b)


def _eq(a, b):
    return _same_type(a, b) and a == b


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def compare(fact, op, value):
    if op == "is_missing":
        return fact is MISSING
    if fact is MISSING:
        return False
    if op == "eq":
        return _eq(fact, value)
    if op == "neq":
        return _same_type(fact, value) and fact != value
    if op in ("gt", "gte", "lt", "lte"):
        if not _is_num(fact) or not _is_num(value):
            return False
        return {"gt": fact > value, "gte": fact >= value,
                "lt": fact < value, "lte": fact <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(_eq(fact, v) for v in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fact, str) or not isinstance(value, list):
            return False
        f = _norm(fact)
        return any(isinstance(v, str) and _norm(v) in f for v in value)
    return False


def evaluate(cond, ctx, cache):
    if "all" in cond:
        return all(evaluate(c, ctx, cache) for c in cond["all"])
    if "any" in cond:
        return any(evaluate(c, ctx, cache) for c in cond["any"])
    if "not" in cond:
        return not evaluate(cond["not"], ctx, cache)
    name = cond.get("fact")
    if name not in cache:
        cache[name] = get_fact(name, ctx)
    return compare(cache[name], cond.get("op"), cond.get("value"))


def facts_read(cond, out):
    """Collect every fact keyword a condition reads."""
    if "all" in cond or "any" in cond:
        for c in cond.get("all", cond.get("any", [])):
            facts_read(c, out)
    elif "not" in cond:
        facts_read(cond["not"], out)
    elif isinstance(cond.get("fact"), str):
        out.append(cond["fact"])
    return out


def run_rules(ruleset, ctx):
    """Return (decision, reason_codes, matched_ids, freeze, facts)."""
    rules = sorted(ruleset["rules"], key=lambda r: (r["priority"], r["id"]))
    cache = {}
    matched = []
    for r in rules:
        if evaluate(r["when"], ctx, cache):
            matched.append(r)
            if r["stop"]:
                break

    # facts: every non-event keyword an enabled rule reads, null when missing
    facts = {}
    for r in rules:
        for name in facts_read(r["when"], []):
            if name.startswith("event.") or not is_known(name) or name in facts:
                continue
            v = cache[name] if name in cache else get_fact(name, ctx)
            facts[name] = None if v is MISSING else v

    if not matched:
        d = ruleset["default"]
        return d["decision"], [d["reason"]], [], False, facts

    decision = max((r["decision"] for r in matched), key=lambda d: SEVERITY[d])
    reasons = []
    for r in matched:
        if r["reason"] != "NONE" and r["reason"] not in reasons:
            reasons.append(r["reason"])
    if not reasons:
        reasons = ["NONE"]
    freeze = decision == "DECLINE" and any(
        r["decision"] == "DECLINE" and r.get("freeze") for r in matched)
    return decision, reasons, [r["id"] for r in matched], freeze, facts
