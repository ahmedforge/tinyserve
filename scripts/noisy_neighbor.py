"""Replay a fixed two-tenant workload against an idle local tinyserve gateway."""
import argparse
import asyncio
import json
from pathlib import Path

import httpx
import yaml

from scripts.loadgen import Arrival, http_summary, run


def workload(seconds):
    # Offset probes so they don't always arrive simultaneously with heavy work.
    items = []
    for name, rate, target, offset in (("alpha", 9, 192, 0), ("beta", 2, 16, .25)):
        for i in range(rate * seconds):
            prompt = "shared-context: " * 8 + f"{name:5}:{i:010d}"
            items.append(Arrival(i / rate + offset, name, prompt, target, i, True))
    return sorted(items, key=lambda item: item.at)


def summarize(rows, tenant):
    subset = [r for r in rows if r["tenant"] == tenant]
    timely = sum(r["outcome"] == "finished" and r["ttft_ms"] <= 1000 for r in subset)
    return {"sent": len(subset), "timely": timely, **http_summary(subset)}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="Same YAML as the gateway")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=16)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("--seconds must be positive")
    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    names = ("alpha", "beta")
    keys = {n: config["tenants"][n]["api_keys"][0] for n in names}
    limits = httpx.Limits(max_connections=None, max_keepalive_connections=20)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{args.port}", timeout=60,
                                 limits=limits, trust_env=False) as client:
        (await client.get("/health/ready")).raise_for_status()
        result = await run(client, workload(args.seconds), keys, args.seconds)
    result["settings"] = dict(seconds=args.seconds, tenant_fairness=config.get("tenant_fairness", False),
                              max_pending_ms=config.get("max_pending_ms"))
    result["by_tenant"] = {n: summarize(result["requests"], n) for n in names}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["by_tenant"]))


if __name__ == "__main__":
    asyncio.run(main())
