"""Failure scenario: one DW node becomes slow (or fails) under load, then recovers.

Phases (under constant load, by default without cache so every request
reaches a DW node):
  1. baseline  - all nodes healthy;
  2. fault     - fault injected on one node (slow: delayMs, or errors: errorRate,
                 or any shell command given with --inject-cmd, e.g. docker compose stop dw2);
  3. recovery  - fault removed (or --recover-cmd), circuit breaker closes again.

It prints p50/p95/p99 per phase and per 5-second window, the proxy view of
the nodes (/_proxy/status) at the end of every phase, and writes everything
to a JSON file.

    python -m scripts.failure_scenario --proxy http://localhost:8080 \
        --node-admin http://localhost:8082 --mode slow --delay-ms 3000
"""
import argparse
import asyncio
import json
import subprocess
import time
import urllib.request

from scripts.loadtest import Recorder, run_load


def post_json(url: str, data: dict) -> dict:
    request = urllib.request.Request(url, data=json.dumps(data).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.load(response)


def get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.load(response)


def proxy_view(proxy: str) -> list[dict]:
    status = get_json(f"{proxy}/_proxy/status")
    return [{k: u[k] for k in ("name", "healthy", "circuit", "circuitOpenedTimes", "requests", "failures")}
            for u in status["upstreams"]]


async def scenario(args) -> dict:
    recorder = Recorder()
    load = asyncio.create_task(run_load(args.proxy, args.baseline + args.fault + args.recovery, args.concurrency,
                                        not args.with_cache, args.max_id, recorder))
    t0 = time.monotonic()
    timeline = []

    def mark(name):
        timeline.append({"phase": name, "atS": round(time.monotonic() - t0, 2)})

    mark("baseline")
    await asyncio.sleep(args.baseline)
    view_baseline = await asyncio.to_thread(proxy_view, args.proxy)

    mark("fault")
    if args.inject_cmd:
        # in a thread: a blocking call here would also stall the load generator
        await asyncio.to_thread(subprocess.run, args.inject_cmd, shell=True, check=True)
    elif args.mode == "slow":
        await asyncio.to_thread(post_json, f"{args.node_admin}/admin/fault", {"delayMs": args.delay_ms})
    else:
        await asyncio.to_thread(post_json, f"{args.node_admin}/admin/fault", {"errorRate": 1.0})
    await asyncio.sleep(args.fault)
    view_fault = await asyncio.to_thread(proxy_view, args.proxy)

    mark("recovery")
    if args.recover_cmd:
        await asyncio.to_thread(subprocess.run, args.recover_cmd, shell=True, check=True)
    else:
        await asyncio.to_thread(post_json, f"{args.node_admin}/admin/fault", {"delayMs": 0, "errorRate": 0})
    await load
    view_end = await asyncio.to_thread(proxy_view, args.proxy)

    start = t0
    phases = {
        "baseline": recorder.summary(start, start + args.baseline),
        "fault": recorder.summary(start + args.baseline, start + args.baseline + args.fault),
        "recovery": recorder.summary(start + args.baseline + args.fault, None),
        # the last part of the recovery phase, after the breaker had time to close
        "recovered_tail": recorder.summary(start + args.baseline + args.fault + args.recovery / 2, None),
    }
    windows = []
    total = args.baseline + args.fault + args.recovery
    step = 5.0
    t = 0.0
    while t < total:
        s = recorder.summary(start + t, start + t + step)
        windows.append({"fromS": t, "toS": t + step, "requests": s["requests"], "p50Ms": s["p50Ms"],
                        "p95Ms": s["p95Ms"], "p99Ms": s["p99Ms"], "maxMs": s["maxMs"], "over500Ms": s["over500Ms"],
                        "errorRatePct": s["errorRatePct"],
                        "upstream": s["upstream"]})
        t += step
    return {
        "settings": {k: v for k, v in vars(args).items() if k not in ("json",)},
        "timeline": timeline,
        "phases": phases,
        "windows": windows,
        "proxyView": {"endOfBaseline": view_baseline, "endOfFault": view_fault, "end": view_end},
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--proxy", default="http://localhost:8080")
    parser.add_argument("--node-admin", default="http://localhost:8082", help="DW node with /admin/fault")
    parser.add_argument("--mode", choices=["slow", "errors"], default="slow")
    parser.add_argument("--delay-ms", type=int, default=3000)
    parser.add_argument("--inject-cmd")
    parser.add_argument("--recover-cmd")
    parser.add_argument("--baseline", type=float, default=20)
    parser.add_argument("--fault", type=float, default=30)
    parser.add_argument("--recovery", type=float, default=20)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--max-id", type=int, default=200)
    parser.add_argument("--with-cache", action="store_true")
    parser.add_argument("--json", default="failure-scenario.json")
    args = parser.parse_args()
    args.proxy = args.proxy.rstrip("/")
    result = asyncio.run(scenario(args))
    with open(args.json, "w") as handle:
        json.dump(result, handle, indent=2)
    for name, summary in result["phases"].items():
        print(f"{name:15s} n={summary['requests']:6d} rps={summary['throughputRps']} "
              f"p50={summary['p50Ms']}ms p95={summary['p95Ms']}ms p99={summary['p99Ms']}ms "
              f"max={summary['maxMs']}ms >500ms={summary['over500Ms']} errors={summary['errorRatePct']}% "
              f"upstream={summary['upstream']}")
    print("window      n     p50     p95     p99     max  >500ms  err%  upstream")
    for w in result["windows"]:
        print(f"{w['fromS']:4.0f}s {w['requests']:7d} {w['p50Ms']:7.1f} {w['p95Ms']:7.1f} {w['p99Ms']:7.1f} "
              f"{w['maxMs']:7.1f} {w['over500Ms']:7d} {w['errorRatePct']:5} {w['upstream']}")
    for when, view in result["proxyView"].items():
        print(when, json.dumps(view))
    print(f"written {args.json}")


if __name__ == "__main__":
    main()
