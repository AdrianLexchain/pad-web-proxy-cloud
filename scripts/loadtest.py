"""Closed-loop load generator that reports p50 / p95 / p99 latency.

    python -m scripts.loadtest --url http://localhost:8080 --duration 30 --concurrency 20
    python -m scripts.loadtest --no-cache ...   # Cache-Control: no-cache, every request reaches a DW node

Each of `concurrency` workers sends GET requests back to back (random
employee or page). Results: count, throughput, status codes, latency
percentiles, X-Cache and X-Upstream-Node distributions.
"""
import argparse
import asyncio
import json
import random
import time

import aiohttp


def percentile(sorted_values: list[float], p: float) -> float:
    """Nearest-rank percentile of an already sorted list."""
    if not sorted_values:
        return float("nan")
    rank = max(1, int(round(p / 100 * len(sorted_values) + 0.5)))
    return sorted_values[min(rank, len(sorted_values)) - 1]


class Recorder:
    def __init__(self):
        self.samples: list[tuple[float, float, int, str, str]] = []  # (t, latency ms, status, node, cache)

    def add(self, t, latency_ms, status, node, cache):
        self.samples.append((t, latency_ms, status, node, cache))

    def summary(self, start: float | None = None, end: float | None = None) -> dict:
        rows = [s for s in self.samples if (start is None or s[0] >= start) and (end is None or s[0] < end)]
        latencies = sorted(r[1] for r in rows)
        span = (max(r[0] for r in rows) - min(r[0] for r in rows)) if len(rows) > 1 else 0.0

        def count(index):
            result: dict[str, int] = {}
            for row in rows:
                result[str(row[index])] = result.get(str(row[index]), 0) + 1
            return dict(sorted(result.items()))

        errors = sum(1 for r in rows if r[2] >= 500 or r[2] == 0)
        return {
            "requests": len(rows),
            "throughputRps": round(len(rows) / span, 1) if span else None,
            "errorRatePct": round(100 * errors / len(rows), 2) if rows else None,
            "p50Ms": round(percentile(latencies, 50), 1),
            "p95Ms": round(percentile(latencies, 95), 1),
            "p99Ms": round(percentile(latencies, 99), 1),
            "maxMs": round(latencies[-1], 1) if latencies else None,
            "over500Ms": sum(1 for v in latencies if v > 500),
            "status": count(2),
            "upstream": count(3),
            "cache": count(4),
        }


async def worker(session, url, stop_at, recorder, rng, no_cache, max_id, timeout_s):
    headers = {"Cache-Control": "no-cache"} if no_cache else {}
    timeout = aiohttp.ClientTimeout(total=timeout_s)
    while time.monotonic() < stop_at:
        if rng.random() < 0.7:
            target = f"{url}/v1/employee?id={rng.randint(1, max_id)}"
        else:
            target = f"{url}/v1/employees?offset={rng.randrange(0, max_id, 10)}&limit=10"
        started = time.monotonic()
        try:
            async with session.get(target, headers=headers, timeout=timeout) as response:
                await response.read()
                status = response.status
                node = response.headers.get("X-Upstream-Node", "-")
                cache = response.headers.get("X-Cache", "-")
        except (TimeoutError, aiohttp.ClientError):
            status, node, cache = 0, "-", "client-error"
        recorder.add(started, (time.monotonic() - started) * 1000, status, node, cache)


async def run_load(url: str, duration: float, concurrency: int, no_cache: bool, max_id: int,
                   recorder: Recorder | None = None, seed: int = 1, timeout_s: float = 10.0) -> Recorder:
    recorder = recorder or Recorder()
    rng = random.Random(seed)
    stop_at = time.monotonic() + duration
    connector = aiohttp.TCPConnector(limit=concurrency)
    async with aiohttp.ClientSession(connector=connector) as session:
        await asyncio.gather(*(worker(session, url, stop_at, recorder, random.Random(rng.random()), no_cache,
                                      max_id, timeout_s) for _ in range(concurrency)))
    return recorder


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--duration", type=float, default=30)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--max-id", type=int, default=200)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--json", help="also write the summary to this file")
    args = parser.parse_args()
    recorder = asyncio.run(run_load(args.url.rstrip("/"), args.duration, args.concurrency, args.no_cache,
                                    args.max_id))
    summary = recorder.summary()
    print(json.dumps(summary, indent=2))
    if args.json:
        with open(args.json, "w") as handle:
            json.dump(summary, handle, indent=2)


if __name__ == "__main__":
    main()
