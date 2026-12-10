"""Replay a Night file (e.g. Night_Watch_Night_0.json) against a running service
and compare every reply with the expected one, field by field.

usage: python tests/replay.py NIGHT.json [BASE_URL]
"""
import asyncio
import json
import sys
import uuid

import httpx

GRADED = ["decision", "reason_codes", "matched_rules", "actions", "balance_after", "error"]


def compare(exp_status, exp, got_status, got):
    bad = []
    if exp_status != got_status:
        bad.append(f"status {got_status} != {exp_status}")
    for k in GRADED:
        if k in exp and exp.get(k) != got.get(k):
            bad.append(f"{k}: got {got.get(k)!r} want {exp.get(k)!r}")
    for k, v in (exp.get("facts") or {}).items():
        if (got.get("facts") or {}).get(k) != v:
            bad.append(f"facts.{k}: got {(got.get('facts') or {}).get(k)!r} want {v!r}")
    return bad


async def main(path, base, transport=None):
    night = json.load(open(path))
    sid = "T-" + uuid.uuid4().hex[:6]          # fresh session each run
    deliveries = night["deliveries"]
    for d in deliveries:
        d["event"]["session_id"] = sid
    order = {w["kind"]: w.get("order") for w in night.get("waves", [])}
    fails = 0
    async with httpx.AsyncClient(base_url=base, timeout=10, transport=transport) as client:
        i = 0
        while i < len(deliveries):
            d = deliveries[i]
            if d["wave"] == "seq":
                group = [d]
                i += 1
            else:                                   # out-of-order block: send concurrently
                group = [x for x in deliveries[i:] if x["wave"] == d["wave"] and x.get("block") == d.get("block")]
                i += len(group)
                if order.get(d["wave"]):
                    by_seq = {x["event"]["seq"]: x for x in group}
                    group = [by_seq[s] for s in order[d["wave"]] if s in by_seq]

            async def send(x, delay):
                await asyncio.sleep(delay)
                r = await client.post("/decide", json=x["event"])
                return x, r

            results = await asyncio.gather(*(send(x, j * 0.05) for j, x in enumerate(group)))
            for x, r in results:
                got = r.json()
                bad = compare(x["status"], x["body"], r.status_code, got)
                seq = x["event"]["seq"]
                if bad:
                    fails += 1
                    print(f"FAIL seq {seq} {x['event']['type']}: " + "; ".join(bad))
                else:
                    print(f"ok   seq {seq} {x['event']['type']}: {got.get('decision', got.get('error'))}")
    print(f"\n{len(deliveries) - fails}/{len(deliveries)} deliveries correct")
    return fails


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000"))
