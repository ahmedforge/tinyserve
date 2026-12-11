"""Replay seeded traces using the native scheduler and its virtual cost clock."""
import argparse
import json
import math
from itertools import product
from pathlib import Path
from statistics import mean, stdev

from tinyserve_bench import replay

if __package__:
    from .loadgen import trace
else:
    from loadgen import trace


def p95_us(values):
    return sorted(values)[math.ceil(.95 * len(values)) - 1]


def sweep():
    results = []
    for pattern, rate, seed in product(("poisson", "bursty"), (4, 10, 16), (17, 29, 43)):
        items = list(trace(rate, 60, pattern, .75, seed, ("alpha", "beta", "gamma")))
        arrivals = [(round(a.at * 1e6), a.tenant, a.prompt, a.target, a.seed) for a in items]
        tokens = sum(a.target for a in items)
        for mode, cache in product(("continuous", "static"), (False, True)):
            run = replay(arrivals, mode, cache)
            seconds = max(60, run["end_us"] / 1e6)
            lookups = run["hits"] + run["misses"]
            results.append(dict(pattern=pattern, rate=rate, seed=seed, mode=mode, cache=cache,
                                requests=len(items), output_tokens=tokens, elapsed_s=seconds,
                                tokens_s=tokens / seconds, ttft_ms=p95_us(run["ttft_us"]) / 1000,
                                e2e_ms=p95_us(run["e2e_us"]) / 1000,
                                hit_pct=100 * run["hits"] / lookups if lookups else None))
    return results


def summarize(rows, key):
    values = [r[key] for r in rows]
    if len(values) != 3 or len({r["seed"] for r in rows}) != 3:
        raise ValueError("each comparison requires three different seeds")
    return f"{mean(values):,.1f} +/- {stdev(values):,.1f}"


def report(results):
    groups = {}
    for row in results:
        key = (row["pattern"], row["rate"], row["mode"], row["cache"])
        groups.setdefault(key, []).append(row)

    def comparison(pattern, rate, metric, title):
        lines = [title, "", "```text"]
        rows = [(f"{mode:<10}  {'on' if cache else 'off':<3}", group)
                for (kind, r, mode, cache), group in groups.items() if kind == pattern and r == rate]
        averages = [mean(row[metric] for row in group) for _, group in rows]
        for (label, group), avg in zip(rows, averages):
            bar = "#" * max(1, round(32 * avg / max(averages)))
            lines.append(f"{label}  {bar:<32}  {summarize(group, metric)}")
        return lines + ["```", ""]

    off, on = (groups["poisson", 10, "continuous", cache] for cache in (False, True))
    baseline = {row["seed"]: row["ttft_ms"] for row in off}
    savings = [baseline[row["seed"]] - row["ttft_ms"] for row in on]
    saturated = groups["bursty", 16, "continuous", True]
    lines = [
        "# tinyserve scheduler benchmarks", "",
        "**The model is simulated.** These runs measure the C++ scheduler in virtual time. "
        "HTTP, gateway limits, network delays and host execution time are excluded.", "",
        f"With continuous batching at 10 Poisson requests/s, enabling prefix caching saved "
        f"**{mean(savings):,.1f} +/- {stdev(savings):,.1f} ms** of p95 first-token latency "
        "in paired comparisons. At 16 requests/s in bursts, the queue still grew even with caching. "
        f"Mean p95 time to first token reached **{summarize(saturated, 'ttft_ms')} ms**.", "",
        "Each value is the mean +/- sample standard deviation across seeds 17, 29 and 43. "
        "Each bar shows the mean, scaled to the longest bar in its chart. "
        "The second column indicates whether prefix caching is enabled.", "",
        "## First-token delay and throughput", "",
    ]
    lines += comparison("poisson", 10, "ttft_ms", "Poisson arrivals at 10 req/s · p95 time to first token (ms), lower is better")
    lines += comparison("bursty", 16, "tokens_s", "Bursts at 16 req/s · output tokens/s, higher is better")
    for pattern, label in [("poisson", "Poisson arrivals"), ("bursty", "Four-request bursts")]:
        lines += [f"## {label}", "",
                  "| Offered req/s | Batching | Cache | Output tokens/s | p95 TTFT (ms) | p95 end-to-end (ms) | Prefix hits (%) |",
                  "| ---: | :--- | :--- | ---: | ---: | ---: | ---: |"]
        for (kind, rate, mode, cache), group in groups.items():
            if kind != pattern:
                continue
            values = [summarize(group, metric) for metric in ("tokens_s", "ttft_ms", "e2e_ms")]
            values.append(summarize(group, "hit_pct") if cache else "n/a")
            lines.append(f"| {rate} | {mode} | {'on' if cache else 'off'} | " + " | ".join(values) + " |")
        lines.append("")
    lines += [
        "## How to read the results", "",
        "- TTFT runs from scheduled arrival to the end of the first step emitting a token. "
        "End-to-end latency runs to the last such step. Each run uses nearest-rank p95 before averaging.",
        "- Arrivals span 60 seconds. All queued work drains. Throughput divides completed output tokens "
        "by the longer of 60 seconds and time to final completion. An overloaded run can accumulate seconds of delay.",
        "- The simulator charges 100 microseconds per uncached input token and 1 millisecond per decoded "
        "sequence per step. Batching changes when requests join and finish. Its cost scales linearly with batch size, "
        "so similar throughput can coexist with different tail latencies.",
        "- Each configuration starts cold with 256 blocks of 16 tokens, 8 slots and a 512-token step budget. "
        "Hit percentage counts reused full prompt blocks divided by all full-block lookups. Disabled caches perform no lookups.",
        "", "## Reproduce", "",
        "Run from the repository root with Python 3.12 and the dependencies in `requirements.txt` installed.", "",
        "```sh",
        'cmake -S . -B build -DBUILD_TESTING=ON -Dpybind11_DIR="$(python -m pybind11 --cmakedir)"',
        "cmake --build build --target tinyserve_bench",
        "PYTHONPATH=build python scripts/benchmark.py --json build/runs.json",
        "```", "",
        "Each of 18 seeded traces is reused for all four configurations. Tenants rotate through alpha, beta "
        "and gamma at equal priority. The Poisson process schedules individual requests. Bursts use a Poisson "
        "process at one quarter of the offered rate with four simultaneous requests per arrival.", "",
        "Prompts have 144 ASCII bytes. Each has a 75% chance of starting with the same 128 bytes, followed "
        "by a unique 16-byte suffix. Output lengths are sampled uniformly from 32, 64 and 128 tokens.", "",
        "For a separate wall-clock measurement, start the local gateway with the default development tenants "
        "and run the SSE client. Its JSON includes dispatch lag, HTTP status, first-token delay, elapsed time "
        "and token counts for each request. Rates are offered loads, so actual request counts vary.", "",
        "```sh",
        "python scripts/loadgen.py --pattern bursty --rate 10 --duration 60 --shared-ratio 0.75 --seed 17 --output build/load.json",
        "```", "",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "docs/benchmarks.md")
    parser.add_argument("--json", type=Path, help="optional per-seed results")
    args = parser.parse_args()
    results = sweep()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report(results), encoding="utf-8")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"{len(results)} runs -> {args.output}")


if __name__ == "__main__":
    main()
