from collections import Counter

from scripts.noisy_neighbor import summarize, workload


def test_fixed_tenant_mix_and_dispatch_order():
    items = workload(16)
    assert Counter((r.tenant, r.target) for r in items) == {
        ("alpha", 192): 144, ("beta", 16): 32,
    }
    assert all(len(r.prompt) == 144 and 0 <= r.at < 16 for r in items)
    assert all(a.at < b.at for a, b in zip(items, items[1:]))
    assert len({r.prompt for r in items}) == len(items)


def test_timely_requires_a_complete_stream_and_counts_only_matching_tenant():
    rows = [
        dict(tenant=name, outcome=outcome, ttft_ms=delay, elapsed_ms=3000, lag_ms=0, status=200)
        for name, outcome, delay in [
            ("alpha", "finished", 1000), ("alpha", "finished", 1001),
            ("alpha", "incomplete", 10), ("beta", "finished", 100),
        ]
    ]
    result = summarize(rows, "alpha")
    assert (result["sent"], result["finished"], result["timely"]) == (3, 2, 1)
    assert result["ttft_ms"]["p95"] == 1001
