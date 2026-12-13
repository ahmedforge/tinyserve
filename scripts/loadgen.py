"""Open-loop SSE client for tinyserve. Times are measured on the client."""
import argparse
import asyncio
import json
import math
import random
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import httpx
import yaml


@dataclass(frozen=True)
class Arrival:
    at: float
    tenant: str
    prompt: str
    target: int
    seed: int
    shared: bool


def trace(rate, duration, pattern, shared_ratio, seed, tenants):
    if not all(math.isfinite(x) and x > 0 for x in (rate, duration)):
        raise ValueError("rate and duration must be positive and finite")
    if not tenants or not 0 <= shared_ratio <= 1 or pattern not in ("poisson", "bursty"):
        raise ValueError("invalid tenants, shared ratio or arrival pattern")
    # Keep sampling decisions independent of timing and of the cache setting.
    arrivals, payloads = random.Random(seed), random.Random(seed + 1)
    group = 4 if pattern == "bursty" else 1
    at, index = 0.0, 0
    while True:
        at += arrivals.expovariate(rate / group)
        if at >= duration:
            return
        for _ in range(group):
            index += 1
            tenant = tenants[(index - 1) % len(tenants)]
            shared = payloads.random() < shared_ratio
            tag = f"{index:016x}"
            prefix = "shared-context: " * 8 if shared else tag * 8
            yield Arrival(at, tenant, prefix + tag, payloads.choice((32, 64, 128)),
                          payloads.getrandbits(32), shared)


async def request(client, item, key, origin):
    started = time.perf_counter()
    row = dict(at_s=item.at, tenant=item.tenant, shared=item.shared, target=item.target,
               lag_ms=round((started - origin - item.at) * 1000, 3), status=None,
               tokens=0, ttft_ms=None, outcome="incomplete")
    body = dict(prompt=item.prompt, seed=item.seed, max_tokens=item.target, stream=True)
    try:
        async with client.stream("POST", "/v1/completions", headers={"X-API-Key": key},
                                 json=body) as response:
            row["status"] = response.status_code
            if response.status_code != 200:
                row["outcome"] = "rejected" if response.status_code in (401, 422, 429, 503) else "error"
            else:
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        if row["tokens"] == item.target:
                            row["outcome"] = "finished"
                        break
                    message = json.loads(data)
                    if "error" in message:
                        break
                    if message["choices"][0]["text"]:
                        if not row["tokens"]:
                            row["ttft_ms"] = round((time.perf_counter() - started) * 1000, 3)
                        row["tokens"] += 1
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        row["outcome"] = "error"
        row["error"] = type(exc).__name__
    row["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
    return row


def percentiles(samples):
    """Nearest ranks in milliseconds. Empty populations have no latency."""
    values = sorted(samples)
    return {f"p{p}": values[(p * len(values) - 1) // 100] if values else None
            for p in (50, 95, 99)}


def http_summary(rows):
    finished = [r for r in rows if r["outcome"] == "finished"]
    return {
        "statuses": dict(Counter(str(r["status"]) if r["status"] is not None
                                 else "no_response" for r in rows)),
        "finished": len(finished),
        "ttft_ms": percentiles(r["ttft_ms"] for r in finished),
        "completion_ms": percentiles(r["elapsed_ms"] for r in finished),
        "dispatch_lag_ms": percentiles(r["lag_ms"] for r in rows),
    }


async def run(client, items, keys, duration):
    active = peak = 0

    async def tracked(item):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            return await request(client, item, keys[item.tenant], origin)
        finally:
            active -= 1

    origin = time.perf_counter()
    tasks = []
    async with asyncio.TaskGroup() as group:
        for item in items:
            # Deadlines never depend on responses or previous dispatch delays.
            while (delay := origin + item.at - time.perf_counter()) > 0:
                await asyncio.sleep(delay)
            tasks.append(group.create_task(tracked(item)))
    rows = [task.result() for task in tasks]
    elapsed = max(duration, time.perf_counter() - origin)
    return dict(requests=rows, sent=len(rows), outcomes=dict(Counter(r["outcome"] for r in rows)),
                summary={**http_summary(rows), "peak_in_flight": peak},
                elapsed_s=elapsed, tokens_per_second=sum(r["tokens"] for r in rows) / elapsed)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parents[1] / "gateway/tenants.yaml")
    parser.add_argument("--pattern", choices=("poisson", "bursty"), default="poisson")
    parser.add_argument("--rate", type=float, default=5, help="mean requests per second")
    parser.add_argument("--duration", type=float, default=30, help="arrival window in seconds")
    parser.add_argument("--shared-ratio", type=float, default=.75)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--output", type=Path, default=Path("loadgen.json"))
    args = parser.parse_args()
    tenants = yaml.safe_load(args.config.read_text(encoding="utf-8"))["tenants"]
    keys = {name: spec["api_keys"][0] for name, spec in tenants.items()}
    settings = dict(rate=args.rate, duration=args.duration, pattern=args.pattern,
                    shared_ratio=args.shared_ratio, seed=args.seed, tenants=list(keys))
    try:
        items = list(trace(**settings))
    except ValueError as exc:
        parser.error(str(exc))
    limits = httpx.Limits(max_connections=None, max_keepalive_connections=20)
    async with httpx.AsyncClient(base_url=args.url, timeout=60, limits=limits, trust_env=False) as client:
        results = await run(client, items, keys, args.duration)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"settings": settings, **results}, indent=2) + "\n", encoding="utf-8")
    print(f"{results['sent']} requests: {results['outcomes']} -> {args.output}")
    print(json.dumps(results["summary"], indent=2))
    print(f"{results['tokens_per_second']:.1f} streamed tokens/s")


if __name__ == "__main__":
    asyncio.run(main())
