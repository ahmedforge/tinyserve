import asyncio
import json

import httpx
import pytest

from scripts.benchmark import p95_us, summarize
from scripts.loadgen import Arrival, http_summary, percentiles, run, trace
from tinyserve_bench import replay


@pytest.mark.parametrize("pattern", ["poisson", "bursty"])
def test_seeded_trace_has_fixed_length_prompts_and_independent_timing(pattern):
    def generate(ratio):
        return list(trace(8, 10, pattern, ratio, 17, ["a", "b", "c"]))

    shared, unique = generate(1), generate(0)
    assert shared == generate(1)
    assert {r.tenant for r in shared} == {"a", "b", "c"}
    assert len({r.prompt[:128] for r in shared}) == 1
    assert len({r.prompt[:16] for r in unique}) == len(unique)
    assert all(len(r.prompt.encode()) == 144 for r in shared + unique)
    assert [(r.at, r.target, r.seed) for r in shared] == [(r.at, r.target, r.seed) for r in unique]
    times = [r.at for r in shared]
    assert sorted(times) == times and 0 < times[0] <= times[-1] < 10
    assert len(times) == len(set(times)) * (4 if pattern == "bursty" else 1)


@pytest.mark.asyncio
async def test_open_loop_dispatch_does_not_wait_for_prior_response():
    arrivals = [Arrival(0, tenant, "hello", 1, 5, False) for tenant in ("a", "b", "c", "d")]
    keys = {r.tenant: "key-" + r.tenant for r in arrivals}
    released = asyncio.Event()
    seen = set()

    async def handle(req):
        key = req.headers["X-API-Key"]
        seen.add(key)
        if key == "key-a":
            await released.wait()
        if key == "key-b":
            released.set()
            return httpx.Response(429)
        if key == "key-c":
            return httpx.Response(200, text='data: {"choices":[{"text":"x"}]}\n\n')
        if key == "key-d":
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, text='data: {"choices":[{"text":"x"}]}\n\ndata: [DONE]\n\n')

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle), base_url="http://test") as client:
        async with asyncio.timeout(2):
            data = await run(client, arrivals, keys, 1)
    assert seen == set(keys.values())
    assert not any(key in json.dumps(data) for key in seen)
    assert data["outcomes"] == {"finished": 1, "incomplete": 1, "rejected": 1, "error": 1}
    assert data["requests"][0]["ttft_ms"] is not None
    assert data["sent"] == 4 and all(row["lag_ms"] >= 0 for row in data["requests"])
    summary = data["summary"]
    assert summary["peak_in_flight"] >= 2
    assert summary["statuses"] == {"200": 2, "429": 1, "no_response": 1}
    assert summary["finished"] == 1
    assert summary["ttft_ms"]["p95"] == data["requests"][0]["ttft_ms"]
    assert summary["completion_ms"]["p99"] == data["requests"][0]["elapsed_ms"]


def test_http_nearest_ranks_and_absent_successes():
    assert percentiles(range(100, 0, -1)) == {"p50": 50, "p95": 95, "p99": 99}
    assert percentiles([8, 2]) == {"p50": 2, "p95": 8, "p99": 8}
    missing = {"p50": None, "p95": None, "p99": None}
    assert http_summary([])["dispatch_lag_ms"] == missing
    rejected = http_summary([dict(outcome="rejected", status=503, lag_ms=4)])
    assert rejected["ttft_ms"] == rejected["completion_ms"] == missing
    assert rejected["dispatch_lag_ms"]["p99"] == 4


def test_replay_charges_idle_time_and_only_uncached_prefill():
    rows = [(0, "a", "a" * 16, 2, 1), (10000, "b", "a" * 16, 1, 2)]
    cached = replay(rows, "continuous", True)
    assert cached["ttft_us"] == [2600, 1000]
    assert cached["e2e_us"] == [3600, 1000]
    assert cached["end_us"] == 11000
    assert cached["hits"] == cached["misses"] == 1
    cold = replay(rows, "continuous", False)
    assert cold["e2e_us"] == [3600, 2600]
    assert cold["hits"] == cold["misses"] == 0


def test_arrivals_during_a_step_wait_until_next_boundary():
    rows = [(0, "a", "", 4, 1), (500, "b", "", 1, 2)]
    continuous = replay(rows, "continuous", False)
    static = replay(rows, "static", False)
    assert continuous["ttft_us"] == [1000, 2500]
    assert static["ttft_us"] == [1000, 4500]
    assert continuous["end_us"] == static["end_us"] == 5000
    with pytest.raises(ValueError):
        replay(rows[::-1], "static", True)


def test_tail_and_three_seed_sample_spread():
    assert p95_us(list(range(20, 0, -1))) == 19
    rows = [{"seed": i, "value": i} for i in (1, 2, 3)]
    assert summarize(rows, "value") == "2.0 +/- 1.0"
    with pytest.raises(ValueError):
        summarize([rows[0]] * 3, "value")
