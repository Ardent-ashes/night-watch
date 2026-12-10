"""Turn a ruleset's English rule texts into exact rules (Rule Language 1.1 - 1.8).

Each rule text is sent to an LLM once (Claude Opus 5.5 in fast mode first, then
Claude Haiku 5.5, then OpenAI GPT-6 Luna as fallbacks; order set by LLM_ORDER); the compiled rule is cached by its text, so the same
sentence in another night costs no second call. If any enabled
rule cannot be compiled, the whole ruleset fails (422 COMPILATION_FAILED).
"""
import asyncio
import time
import json
import logging
import os

log = logging.getLogger("compiler")

CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
OPUS_MODEL = os.environ.get("OPUS_MODEL", "claude-opus-5-5")
OPUS_SPEED = os.environ.get("OPUS_SPEED", "fast")       # "fast" mode; "standard" to turn it off
LUNA_MODEL = os.environ.get("LUNA_MODEL", "gpt-6-luna")
TIMEOUT_S = float(os.environ.get("COMPILE_TIMEOUT_S", "7.0"))      # whole ruleset (HTTP limit is 8 s)
FIRST_TRY_S = float(os.environ.get("FIRST_TRY_S", "5.5"))          # then the fallback gets the rest

DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}

_cache = {}          # rule text -> compiled body (when/decision/reason/freeze/stop)
_claude = None
_openai = None

PROMPT = r"""You translate ONE fraud rule, written in English by a bank's risk desk, into an exact JSON rule.

Output ONLY a JSON object:
{"when": <condition>, "decision": "APPROVE"|"HOLD"|"DECLINE",
 "reason": "ACCOUNT_TAKEOVER"|"MULE_ACTIVITY"|"SOCIAL_ENGINEERING_SCAM"|"CARD_TESTING"|"DORMANT_REACTIVATION"|"NONE",
 "freeze": true|false, "stop": true|false}

condition = {"fact": <keyword>, "op": <operator>, "value": <value>}
          | {"all": [condition, ...]} | {"any": [condition, ...]} | {"not": condition}

OPERATORS
- eq / neq: "is"/"equals" / "is not equal to", "is something other than". value has the same JSON type as the fact.
- gte: "X or more", "at least X". lte: "X or less", "no more than X". gt: "more than X". lt: "less than X".
- in: "is one of [..]" (also for one element). not_in: "is none of [..]".
- contains_any: "contains any of these, ignoring case: ..." value = array of strings.
- is_missing: "is missing or null". value = null.
- "it is not the case that ..." -> {"not": ...} over the whole group it covers.
- "both A and B", "all of these", "three things come together" -> all. "either A or B", "any one of these" -> any.
- "one of an empty list of values, which is never true" -> {"fact": ..., "op": "in", "value": []}.
  "all of an empty list of conditions are met, which is always true" -> {"all": []}; "any one of an empty list" -> {"any": []}.

VALUES
- Numbers are whole numbers exactly as written (no units). Quoted text values are copied exactly (case, spaces, Bangla kept).
- Booleans true/false, null is null. "the number 1" -> 1, "the string \"7000\"" -> "7000" (keep the stated type even if it differs from the fact's type).
- Plain-word enums map to the exact code: rails NPSB, BEFTN, RTGS, INTERNAL ("sent by RTGS" -> event.rail eq "RTGS");
  segments STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL ("elderly customers" -> "ELDERLY");
  age bands "18-25","26-35","36-45","46-59","60+" ("aged 60 or more" -> "60+"); entry modes ONLINE, POS; verdicts FRAUD, LEGIT;
  event types LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY,
  SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT.

OUTCOME
- "approve it" APPROVE, "hold it (for the analysts)" HOLD, "decline it" DECLINE.
- reason: "as an account takeover", "as mule activity", "as a social engineering scam", "as card testing",
  "as a dormant reactivation"; "with no fraud reason" -> NONE.
- "and freeze the account" -> freeze true, otherwise false.
- "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.

STRICT RULES
- Encode every part of the condition and nothing else. Never add a condition that is not said
  (e.g. "it's a transfer to a payee they have never paid before" is just counterparty.is_new eq true; do NOT add event.type).
- Pick the ONE keyword whose meaning fits exactly, including the window length, the key (same account / customer /
  card / device / payee) and whether the current event counts.
- The key matters: "the customer failed to log in" counts by customer (f.failed_25m, f.failed_logins_{N}m);
  only "on/from the same device" counts by device (f.dev_fail_30m, f.dev_big_60m, f.dev_people_60m).
  "this account" counts by account; "the same card" by card; "the same payee / payee account" by payee.
- The window length must match exactly. If no keyword has that window (e.g. failed logins in 50 minutes), the rule
  reads something the table does not define: use a made-up fact name, never the nearest window.
- If the text mentions something no keyword defines (e.g. a risk score, a window not listed), still write a leaf with a
  descriptive made-up fact name such as "undefined.risk_score"; it will read as missing.

KEYWORDS
Event fields (of the current event): event.type, event.amount, event.account_id, event.customer.id,
event.customer.segment, event.customer.age_band, event.customer.account_age_days (days since account opened),
event.customer.last_active_days (days since last active before tonight), event.customer.avg_monthly_out,
event.customer.home_geo (usual city), event.geo (where this event was made), event.device_id, event.rail, event.memo
(free text the customer wrote), event.counterparty.account_id, event.counterparty.bank, event.counterparty.name,
event.counterparty.first_seen, event.agent_id, event.card_id, event.merchant.id, event.merchant.category,
event.merchant.country, event.entry_mode, event.biller_category, event.source (who paid the salary),
event.source_country (remittance origin), event.success (login worked), event.old_device_id, event.new_device_id,
event.method (password reset method), event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name,
event.ref_seq, event.verdict.

Built-in facts:
- account.balance: what the customer could still spend from the account just before this event.
- txn.hour: hour (0-23) of a Dhaka clock when the event happened.
- txn.geo_is_home: whether the event's place is exactly the customer's usual city/home.
- txn.amount_pct_of_monthly_avg: amount as a whole percentage of the customer's average monthly outgoing amount.
- counterparty.is_new: transfer to a payee this customer has never paid before.
- counterparty.first_seen_days: how many days ago the customer first paid this payee.
- counterparty.confirmed_fraud: the bank's analysts have confirmed this payee as a fraudster.
- counterparty.mins_since_beneficiary_add: minutes since this customer last added this payee as a beneficiary.

Features ("outgoing payments" always means transfers, MFS cash-outs, card payments and bill payments; "earlier"/"before
this one" means the current event does not count unless stated; windows include both ends):
- f.agents_90m: number of different MFS agents among MFS cash-outs of the same account in the 90 minutes before, current event also counts.
- f.bills_20m: number of bill payments of the same account in the 20 minutes before.
- f.card_30m: number of card payments with the same card in the 30 minutes before.
- f.card_cnt_5m: number of card payments with the same card in the 5 minutes before.
- f.card_count_10m: number of card payments with the same card in the 10 minutes before.
- f.card_txn_15m: number of card payments with the same card in the 15 minutes before.
- f.card_max_120m: largest card payment amount on the same card in the 120 minutes before, current event also counts.
- f.card_max_30m: largest earlier card payment amount on the same card in the 30 minutes before.
- f.small_card_10m: number of card payments of 100 Taka or less on the same card in the 10 minutes before.
- f.cash_count_60m: number of MFS cash-outs by the same customer in the 60 minutes before.
- f.cash_max_45m: largest MFS cash-out amount of the same account in the 45 minutes before.
- f.cashouts_10m: number of MFS cash-outs of the same account in the 10 minutes before.
- f.cp_senders_30m: number of different sending accounts among transfers to the same payee in the 30 minutes before, current event also counts.
- f.senders_15m: number of different sending accounts among transfers to the same payee in the 15 minutes before, current event also counts.
- f.senders_to_cp_60m: number of different sending accounts among transfers to the same payee in the 60 minutes before, current event also counts.
- f.payers_60m: number of different sending accounts among earlier transfers to the same payee in the 60 minutes before (current does not count).
- f.cust_amt_60m: total amount of transfers and logins of the same customer in the 60 minutes before.
- f.dev_big_60m: number of transfers or MFS cash-outs of 10000 Taka or more from the same device in the 60 minutes before.
- f.dev_fail_30m: number of failed logins on the same device in the 30 minutes before.
- f.dev_people_60m: number of different customers among logins or transfers on the same device in the 60 minutes before.
- f.devices_60m: number of different devices among logins of the same customer in the 60 minutes before.
- f.failed_25m: number of failed logins of the same customer in the 25 minutes before.
- f.failed_logins_20m / f.failed_logins_30m / f.failed_logins_45m / f.failed_logins_60m: failed logins of the same customer in the N minutes before (only N = 20, 30, 45, 60).
- f.last_memo: memo of the customer's latest earlier transfer from the same account.
- f.last_out_memo: memo of the latest earlier transfer or MFS cash-out from the same account.
- f.last_reset_method: method of the customer's latest earlier password reset.
- f.mins_since_device_change: minutes since the customer's latest device change.
- f.mins_since_fail: minutes since the customer's latest failed login.
- f.mins_since_login: minutes since the customer's latest successful login.
- f.mins_since_out: minutes since the account's latest outgoing payment.
- f.mins_since_reset: minutes since the customer's latest password reset.
- f.mins_since_sim_swap: minutes since the customer's latest SIM swap ("SIM was swapped 60 minutes ago or less" -> lte 60).
- f.new_device: the new device of the customer's latest device change.
- f.out_cnt_60m: number of outgoing payments from the same account in the 60 minutes before.
- f.out_count_10m / f.out_count_15m / f.out_count_20m / f.out_count_25m / f.out_count_30m: number of outgoing payments from the same account in the N minutes before.
- f.out_new_sum_90m: total amount of earlier transfers from the same account to payees never paid before, in the 90 minutes before.
- f.out_sum_15m / f.out_sum_30m / f.out_sum_60m / f.out_sum_90m: total amount of outgoing payments from the same account in the N minutes before (current not counted).
- f.out_sum_30m_inc: total amount of outgoing payments from the same account in the 30 minutes before, current event also counts.
- f.tr_max_60m: largest earlier transfer amount from the same account in the 60 minutes before.

EXAMPLE
Text: "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."
Output: {"when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}, {"fact": "counterparty.is_new", "op": "eq", "value": true}, {"any": [{"fact": "event.amount", "op": "gte", "value": 50000}, {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]}, "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": true, "stop": true}

Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Output: {"when": {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2}, {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}, "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": false, "stop": false}

Now translate this rule text:
"""


class CompileError(Exception):
    pass


def _check_cond(c, depth=0):
    if not isinstance(c, dict) or depth > 12:
        raise CompileError("bad condition")
    if "all" in c or "any" in c:
        kids = c.get("all", c.get("any"))
        if not isinstance(kids, list):
            raise CompileError("all/any needs a list")
        for k in kids:
            _check_cond(k, depth + 1)
    elif "not" in c:
        _check_cond(c["not"], depth + 1)
    else:
        if not isinstance(c.get("fact"), str) or c.get("op") not in OPS:
            raise CompileError("bad leaf")
        if c["op"] in ("in", "not_in", "contains_any") and not isinstance(c.get("value"), list):
            raise CompileError("list operator needs a list")


def _check(body):
    if not isinstance(body, dict):
        raise CompileError("not an object")
    _check_cond(body.get("when"))
    if body.get("decision") not in DECISIONS or body.get("reason") not in REASONS:
        raise CompileError("bad outcome")
    if not isinstance(body.get("stop"), bool):
        raise CompileError("bad stop")
    return {"when": body["when"], "decision": body["decision"], "reason": body["reason"],
            "freeze": bool(body.get("freeze")) and body["decision"] == "DECLINE",
            "stop": body["stop"]}


def _parse(text):
    """JSON object from a model reply (tolerates ```json fences)."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    return _check(json.loads(text))


def _claude_messages(prompt):
    """Split off the fixed instructions as a cached block; the rule text follows."""
    head, rule = prompt[:len(PROMPT)], prompt[len(PROMPT):]
    return [{"role": "user", "content": [
        {"type": "text", "text": head, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": rule + "\n\nReply with the JSON object only."},
    ]}]


def _claude_client():
    global _claude
    if _claude is None:
        import anthropic
        _claude = anthropic.AsyncAnthropic(max_retries=0)
    return _claude


def _openai_client():
    global _openai
    if _openai is None:
        from openai import AsyncOpenAI
        _openai = AsyncOpenAI(max_retries=0)
    return _openai


async def warm_up():
    """At startup: import the SDKs and open the HTTPS connections, so the first
    night does not pay for them inside its 8 s (slow on a small instance).
    Listing models is free."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            await _claude_client().models.list(limit=1)
            log.warning("warm-up: Anthropic ready")
        except Exception as e:
            log.warning("warm-up: Anthropic failed: %r", e)
    if os.environ.get("OPENAI_API_KEY") and "luna" in os.environ.get("LLM_ORDER", ""):
        try:
            await _openai_client().models.list()
            log.warning("warm-up: OpenAI ready")
        except Exception as e:
            log.warning("warm-up: OpenAI failed: %r", e)


async def _ask_claude(prompt):
    resp = await _claude_client().messages.create(
        model=CLAUDE_MODEL, max_tokens=4000,
        output_config={"effort": "low"},
        messages=_claude_messages(prompt),
    )
    if resp.stop_reason == "refusal":
        raise CompileError("refused")
    return _parse(next(b.text for b in resp.content if b.type == "text"))


async def _ask_opus(prompt):
    """Claude Opus 5.5, fast mode, low effort. The server-side fallback re-runs a
    policy-declined request on another model inside the same call."""
    extra = {"speed": "fast"} if OPUS_SPEED == "fast" else {}
    resp = await _claude_client().beta.messages.create(
        model=OPUS_MODEL, max_tokens=8000,
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "low"}, **extra,
        messages=_claude_messages(prompt),
    )
    if resp.stop_reason == "refusal":
        raise CompileError("refused")
    return _parse(next(b.text for b in resp.content if b.type == "text"))


async def _ask_luna(prompt):
    resp = await _openai_client().responses.create(
        model=LUNA_MODEL, input=prompt, store=False,
        text={"format": {"type": "json_object"}},
    )
    return _parse(resp.output_text)


PROVIDERS = {"opus": ("ANTHROPIC_API_KEY", _ask_opus),
             "claude": ("ANTHROPIC_API_KEY", _ask_claude),
             "luna": ("OPENAI_API_KEY", _ask_luna)}


_inflight = {}       # rule text -> task, so the same text is never sent to the LLM twice at once


async def _compile_text(text):
    if text in _cache:
        return _cache[text]
    task = _inflight.get(text)
    if task is None:
        task = asyncio.ensure_future(_compile_text_once(text))
        _inflight[text] = task
        task.add_done_callback(lambda _t: _inflight.pop(text, None))
    return await asyncio.shield(task)


async def _compile_text_once(text):
    """First configured provider in LLM_ORDER, then the next one if it fails."""
    prompt = PROMPT + json.dumps(text, ensure_ascii=False)
    order = [p.strip() for p in os.environ.get("LLM_ORDER", "opus,claude,luna").split(",")]
    usable = [PROVIDERS[p] for p in order if p in PROVIDERS and os.environ.get(PROVIDERS[p][0])]
    last = None
    for i, (_, ask) in enumerate(usable):
        try:
            t0 = time.monotonic()
            coro = ask(prompt)
            body = await (asyncio.wait_for(coro, FIRST_TRY_S) if i < len(usable) - 1 else coro)
            log.warning("compiled with %s in %.1fs", ask.__name__, time.monotonic() - t0)
            _cache[text] = body
            return body
        except Exception as e:
            last = e
            log.warning("compile attempt %d failed: %r", i + 1, e)
    raise CompileError(f"no model could compile: {last!r}")


async def compile_ruleset(ruleset):
    """Return the compiled ruleset or raise CompileError."""
    enabled = [r for r in ruleset.get("rules", []) if r.get("enabled")]
    try:
        bodies = await asyncio.wait_for(
            asyncio.gather(*(_compile_text(r["text"]) for r in enabled)), TIMEOUT_S)
    except CompileError:
        raise
    except Exception as e:  # timeout, network, bad JSON
        log.warning("compile failed: %r", e)
        raise CompileError(str(e))
    rules = [dict(id=r["id"], priority=r["priority"], **b) for r, b in zip(enabled, bodies)]
    return {"version": ruleset.get("version"), "default": ruleset["default"], "rules": rules}
