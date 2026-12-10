"""Run night_watch_tests.json against a Night Watch service.

README
------
Needs Python 3.10+ and httpx:   pip install httpx

1) Against a running server (local or deployed). The server compiles the English
   rules itself, so it needs its ANTHROPIC_API_KEY:
     python run_json_tests.py --url http://127.0.0.1:8000
     python run_json_tests.py --url https://your-app.onrender.com
   The "compilation_422" suite is skipped here (it needs rules that are made to fail).

2) Offline, in-process, no LLM and no key (uses "compiled_rules" from the JSON).
   Run from anywhere inside the night-watch repo, or give --app-dir:
     python run_json_tests.py --offline
     python run_json_tests.py --offline --app-dir path/to/night-watch

Options:
   --suite features --suite ledger   run only these suites
   --file other.json                 another test file (default: next to this script)
   -v                                print every request, not only failures

Reading the result: every failed check prints the suite, the check ids (see
TEST_CASES.txt), the event's seq/type and what differed. The summary counts
SPEC (the documents fix the answer), GAP (documents unclear, our reading) and
RISK (timing) separately. Any reply slower than 8 s fails, like the grader.
"""
import argparse
import asyncio
import base64
import json
import os
import sys
import time
import uuid

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
FIELDS = ["decision", "reason_codes", "matched_rules", "actions", "error"]


def sj(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


def compare(exp, status, body):
    bad = []
    if status != exp["status"]:
        bad.append(f"status {status} != {exp['status']}")
    body = body if isinstance(body, dict) else {}
    want = exp["body"]
    for k in FIELDS:
        if k in want and sj(body.get(k)) != sj(want[k]):
            bad.append(f"{k}: got {sj(body.get(k))} want {sj(want[k])}")
    if want.get("balance_after") is not None and body.get("balance_after") != want["balance_after"]:
        bad.append(f"balance_after: got {body.get('balance_after')} want {want['balance_after']}")
    got_f = body.get("facts") if isinstance(body.get("facts"), dict) else {}
    for k, v in (want.get("facts") or {}).items():
        if k not in got_f:
            bad.append(f"facts.{k}: absent, want {sj(v)}")
        elif sj(got_f[k]) != sj(v):
            bad.append(f"facts.{k}: got {sj(got_f[k])} want {sj(v)}")
    for k in exp.get("absent_or_null", []):
        if body.get(k) is not None:
            bad.append(f"{k} should be absent or null, got {sj(body.get(k))}")
    for k in exp.get("facts_must_not_include", []):
        if k in got_f:
            bad.append(f"facts must not include {k}")
    return bad


def rename(obj, mapping):
    if isinstance(obj, dict) and isinstance(obj.get("session_id"), str):
        obj = dict(obj)
        obj["session_id"] = mapping.setdefault(obj["session_id"], f"{obj['session_id']}~{RUN}")
    return obj


RUN = uuid.uuid4().hex[:6]


async def run_suite(client, suite, verbose, stats):
    mapping = {}
    # collect every session id first (also those only inside raw bodies)
    for item in suite["items"]:
        for d in item.get("burst", [item]):
            if isinstance(d.get("event"), dict) and isinstance(d["event"].get("session_id"), str):
                rename(d["event"], mapping)

    async def send(d):
        await asyncio.sleep(d.get("delay_ms", 0) / 1000)
        t0 = time.perf_counter()
        try:
            if d["method"] == "GET":
                r = await client.get(d["path"])
            elif "raw_b64" in d:
                raw = base64.b64decode(d["raw_b64"])
                for old, new in mapping.items():
                    raw = raw.replace(old.encode(), new.encode())
                r = await client.post(d["path"], content=raw, headers={"content-type": "application/json"})
            else:
                r = await client.post(d["path"], json=rename(d["event"], mapping))
            dt = time.perf_counter() - t0
            try:
                body = r.json()
            except ValueError:
                body = {"_not_json": r.text[:200]}
            return d, r.status_code, body, dt
        except Exception as e:
            return d, None, {"_exception": repr(e)}, time.perf_counter() - t0

    for item in suite["items"]:
        group = item.get("burst", [item])
        results = await asyncio.gather(*(send(d) for d in group))
        for d, status, body, dt in results:
            bad = compare(d["expect"], status, body)
            if dt > 8.0:
                bad.append(f"took {dt:.1f}s (> 8 s timeout)")
            kind = d.get("kind", "SPEC")
            if any("took" in b for b in bad) and len(bad) == 1:
                kind = "RISK"
            ev = d.get("event") if isinstance(d.get("event"), dict) else {}
            where = f"seq {ev.get('seq')} {ev.get('type')}" if ev else ("raw body" if "raw_b64" in d else d["path"])
            p, f = stats.get(kind, (0, 0))
            stats[kind] = (p + (not bad), f + bool(bad))
            if bad or verbose:
                ids = "; ".join(d.get("checks", [])) or "(setup step)"
                print(f"  {'FAIL' if bad else 'ok  '} [{kind}] {suite['name']} | {where} | {ids}")
                for b in bad:
                    print(f"        {b}")


async def main():
    ap = argparse.ArgumentParser(description="Run Night Watch JSON test cases")
    ap.add_argument("--url", help="base URL of the service, e.g. http://127.0.0.1:8000")
    ap.add_argument("--offline", action="store_true", help="run the app in-process, no LLM")
    ap.add_argument("--app-dir", help="night-watch repo folder (offline mode)")
    ap.add_argument("--file", default=os.path.join(HERE, "night_watch_tests.json"))
    ap.add_argument("--suite", action="append", help="run only this suite (repeatable)")
    ap.add_argument("-v", action="store_true", help="print every request")
    a = ap.parse_args()
    if not a.url and not a.offline:
        ap.error("give --url URL or --offline")

    with open(a.file, encoding="utf-8") as f:
        doc = json.load(f)
    suites = [s for s in doc["suites"] if not a.suite or s["name"] in a.suite]

    if a.offline:
        app_dir = a.app_dir
        if not app_dir:
            d = HERE
            while d != os.path.dirname(d) and not os.path.isdir(os.path.join(d, "app")):
                d = os.path.dirname(d)
            app_dir = d
        sys.path.insert(0, os.path.abspath(app_dir))
        import logging
        logging.disable(logging.WARNING)
        from app import compiler
        from app.main import app

        def no_llm():
            raise RuntimeError("offline: rule text not in compiled_rules")
        compiler._get_client = no_llm
        for s in suites:
            compiler._cache.update(s.get("compiled_rules", {}))
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                   timeout=30)
    else:
        client = httpx.AsyncClient(base_url=a.url.rstrip("/"), timeout=30)
        try:
            async with httpx.AsyncClient(base_url=a.url.rstrip("/"), timeout=30) as probe:
                r = await probe.get("/health")
            print(f"/health -> {r.status_code} {r.text[:80]}")
        except Exception as e:
            print(f"cannot reach {a.url}: {e!r}")
            return 2

    stats = {}
    async with client:
        for s in suites:
            if s.get("offline_only") and not a.offline:
                print(f"\n== {s['name']}: skipped (offline only)")
                continue
            print(f"\n== {s['name']}: {s['description']}")
            await run_suite(client, s, a.v, stats)

    print("\n==== SUMMARY (one line per request) ====")
    for k in ("SPEC", "GAP", "RISK"):
        if k in stats:
            print(f"{k:5} passed {stats[k][0]:4}  failed {stats[k][1]:3}")
    return 1 if stats.get("SPEC", (0, 0))[1] else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
