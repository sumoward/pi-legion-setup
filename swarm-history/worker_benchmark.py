#!/usr/bin/env python3
"""Benchmark active local worker counts against a Basalt endpoint.

Queue depth is not the constraint; active model calls are. This
measures concurrency 2 vs 3 vs 4 (Basalt serves 4 slots on the
Legion) for throughput, latency, exact-output pass, and failures,
so the factory worker-count default is evidence-based rather than
guessed. Run it on the machine that hosts the model:

    python3 swarm-history/worker_benchmark.py \
        --base-url http://127.0.0.1:8080 --model qwen4 \
        --concurrency 2,3,4 --rounds 2

Recommendation rule: the largest concurrency whose exact-output
pass rate is 100%, with no failures, and whose throughput is at
least 90% of the best measured throughput. Anything else is
reported as measured, not spun.
"""
import argparse
import concurrent.futures
import json
import statistics
import sys
import time
import urllib.request

PROMPT = ("Write a Python function dedupe_{n}(rows) that removes "
          "duplicate dicts by their 'id' key keeping first occurrence, "
          "with a docstring and three assert-based tests. "
          "End your reply with exactly this line: WORKER-OK-{n}")


def call_once(base_url, model, n, timeout=180):
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user",
                      "content": PROMPT.format(n=n)}],
        "max_tokens": 1600, "temperature": 0,
    }).encode()
    request = urllib.request.Request(
        base_url.rstrip("/") + "/v1/chat/completions", data=body,
        headers={"Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            payload = json.loads(resp.read())
        text = payload["choices"][0]["message"]["content"].strip()
        usage = payload.get("usage") or {}
        return {"n": n,
                "ok": text.rstrip().splitlines()[-1:] == [f"WORKER-OK-{n}"]
                and f"def dedupe_{n}" in text
                and payload["choices"][0].get("finish_reason") != "length",
                "latencySec": round(time.monotonic() - started, 3),
                "tokens": usage.get("completion_tokens"),
                "error": ""}
    except Exception as exc:  # failure is data, not a crash
        return {"n": n, "ok": False,
                "latencySec": round(time.monotonic() - started, 3),
                "tokens": None, "error": type(exc).__name__}


def benchmark(base_url, model, concurrencies=(2, 3, 4), rounds=2,
              caller=call_once, *, clock=time.monotonic):
    results = []
    for concurrency in concurrencies:
        calls = []
        started = clock()
        for round_no in range(rounds):
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=concurrency) as pool:
                calls.extend(pool.map(
                    lambda n: caller(base_url, model, n),
                    range(round_no * concurrency,
                          (round_no + 1) * concurrency)))
        wall = clock() - started
        latencies = [c["latencySec"] for c in calls]
        tokens = sum(c["tokens"] or 0 for c in calls)
        results.append({
            "concurrency": concurrency, "calls": len(calls),
            "passed": sum(1 for c in calls if c["ok"]),
            "failures": sum(1 for c in calls if c["error"]),
            "wallSec": round(wall, 3),
            "callsPerMin": round(len(calls) / wall * 60, 2) if wall else 0,
            "tokensPerSec": round(tokens / wall, 1) if wall and tokens else None,
            "medianLatencySec": round(statistics.median(latencies), 3),
            "maxLatencySec": max(latencies) if latencies else None,
        })
    active = recommend(results)
    return {"model": model, "results": results,
            "recommendedActiveCalls": active,
            # Lead takes one active slot; workers are the rest.
            "recommendedWorkers": max(1, active - 1) if active else None}


def recommend(results):
    """Largest clean concurrency within 90% of best throughput."""
    clean = [r for r in results
             if r["passed"] == r["calls"] and r["failures"] == 0]
    if not clean or not results:
        return None
    # Floor is against the best measured throughput overall, even
    # if that batch failed output checks.
    best = max(r["callsPerMin"] for r in results)
    eligible = [r for r in clean if r["callsPerMin"] >= 0.9 * best]
    if not eligible:
        return None  # clean but too slow vs best measured: no recommendation
    return max(r["concurrency"] for r in eligible)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--model", default="qwen4")
    parser.add_argument("--concurrency", default="2,3,4")
    parser.add_argument("--rounds", type=int, default=2)
    args = parser.parse_args(argv)
    concurrencies = tuple(int(x) for x in args.concurrency.split(",")
                          if x.strip())
    print(json.dumps(benchmark(args.base_url, args.model,
                               concurrencies, args.rounds), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
