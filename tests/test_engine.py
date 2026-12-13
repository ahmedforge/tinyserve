from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from tinyserve_core import Engine


def receive(engine):
    event = engine.poll(timeout_ms=2000)
    assert event is not None, "worker stalled"
    return event


def check_snapshot(view, limit):
    stats = view["stats"]
    assert view["step"] == stats["step"]
    assert len(view["blocks"]) == stats["total_blocks"]
    assert stats["free_blocks"] + stats["used_blocks"] == stats["total_blocks"]
    assert sum(b["state"] == "free" for b in view["blocks"]) == stats["free_blocks"]
    assert len(view["running"]) == stats["running"]
    assert view["waiting"]["length"] == stats["waiting"]
    assert len(view["waiting"]["items"]) == min(limit, stats["waiting"])
    running = {slot["id"]: slot for slot in view["running"]}
    assert len(running) == stats["running"]
    assert not running.keys() & {r["id"] for r in view["waiting"]["items"]}
    for slot in running.values():
        assert slot["phase"] in ("prefill", "decode")
        assert 0 <= slot["generated"] < slot["target"]
    for index, block in enumerate(view["blocks"]):
        assert index == block["id"]
        refs = block["ref_count"]
        assert block["state"] == ("free" if not refs else "owned" if refs == 1 else "shared")
        if block["owner"] is None:
            assert block["priority"] is None
            assert refs == int(block["prefix_hash"] is not None)
        else:
            assert refs > 0
            assert running[block["owner"]]["priority"] == block["priority"]
    steps = [e["step"] for e in view["events"]]
    assert len(steps) <= 64 and steps == sorted(steps)
    assert all(step <= view["step"] for step in steps)


def test_stream_finish_reject_and_cancel():
    engine = Engine(prefix_cache=False)
    try:
        request = engine.submit([7, 3], max_new_tokens=3, seed=44)
        events = [receive(engine) for _ in range(4)]
        assert [e["type"] for e in events] == ["token"] * 3 + ["finished"]
        assert all(e["id"] == request for e in events)
        assert all(isinstance(e["token"], int) for e in events[:3])
        assert not engine.cancel(request)
        invalid = engine.submit([1], max_new_tokens=0)
        event = receive(engine)
        assert (event["id"], event["type"]) == (invalid, "rejected")
        active = engine.submit([1, 2, 3], max_new_tokens=2000)
        assert receive(engine)["type"] == "token"
        assert engine.cancel(active)
        assert not engine.cancel(active)
        while True:
            event = receive(engine)
            assert event["id"] == active
            if event["type"] != "token":
                assert event["type"] == "cancelled"
                break
        assert engine.stats()["used_blocks"] == 0
        assert engine.poll() is None
    finally:
        engine.shutdown()


def test_snapshot_is_coherent_and_bounded():
    engine = Engine(total_blocks=1024, block_size=4, max_batch_size=2)
    try:
        ids = [engine.submit([1, 2, 3, 4, 5], 1500, tenant=f"t{i}", priority=2)
               for i in range(6)]
        seen = set()
        while len(seen) < 2:
            event = receive(engine)
            assert event["type"] == "token"
            seen.add(event["id"])
        view = engine.snapshot(max_waiting=2)
        check_snapshot(view, 2)
        assert view["waiting"]["length"] == 4
        assert [row["id"] for row in view["waiting"]["items"]] == ids[2:4]
        assert {row["tenant"] for row in view["running"]} == {"t0", "t1"}
        assert any(b["ref_count"] == 3 for b in view["blocks"])
        assert any(e["type"] == "cache_hit" for e in view["events"])
        assert engine.cancel(ids[-1])
        assert engine.snapshot(0)["waiting"] == {"length": 3, "items": []}
    finally:
        engine.shutdown()
    assert engine.stats()["running"] == engine.stats()["waiting"] == 0
    check_snapshot(engine.snapshot(), 16)


@pytest.mark.parametrize("fair", [False, True])
def test_concurrent_stress(fair):
    engine = Engine(total_blocks=32, block_size=4, max_batch_size=5,
                    max_batched_tokens=12, real_time=False, tenant_fairness=fair)
    barrier = Barrier(8)

    def producer(worker):
        submitted = {}
        barrier.wait()
        for i in range(20):
            target = 0 if i % 7 == 0 else 4 + i % 5
            request = engine.submit([4, 3, 2, 1, worker], target,
                                    tenant=str(worker), priority=i % 3, seed=worker)
            cancelled = i % 2 == 1 and engine.cancel(request)
            submitted[request] = (target, cancelled)
            if i % 5 == 0:
                check_snapshot(engine.snapshot(3), 3)
        return submitted

    try:
        with ThreadPoolExecutor(max_workers=8) as threads:
            batches = list(threads.map(producer, range(8)))
        expected = {key: value for batch in batches for key, value in batch.items()}
        assert len(expected) == 160
        terminal, counts = {}, Counter()
        while len(terminal) < len(expected):
            event = receive(engine)
            key, kind = event["id"], event["type"]
            assert key in expected and key not in terminal
            target, cancelled = expected[key]
            if kind == "token":
                counts[key] += 1
                assert counts[key] <= target
            else:
                terminal[key] = kind
                assert kind == ("cancelled" if cancelled else "finished" if target else "rejected")
                if not cancelled:
                    assert counts[key] == target
        assert engine.poll() is None
        assert terminal.keys() == expected.keys()
        check_snapshot(engine.snapshot(), 16)
    finally:
        engine.shutdown()


def test_shutdown_is_idempotent_and_preserves_all_terminals():
    engine = Engine(max_batch_size=1, prefix_cache=False)
    ids = {engine.submit([1], 1000) for _ in range(12)}
    assert receive(engine)["type"] == "token"
    with ThreadPoolExecutor(max_workers=4) as threads:
        list(threads.map(lambda _: engine.shutdown(), range(4)))
    terminals = []
    while (event := engine.poll()) is not None:
        if event["type"] != "token":
            assert event["type"] == "cancelled"
            terminals.append(event["id"])
    assert sorted(terminals) == sorted(ids)
    assert engine.stats()["used_blocks"] == 0
    assert engine.poll(timeout_ms=10000) is None
    try:
        engine.submit([1])
    except RuntimeError:
        pass
    else:
        raise AssertionError("closed engine accepted a request")
