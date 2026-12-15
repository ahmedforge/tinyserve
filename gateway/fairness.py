"""Matched, bounded comparisons on two disposable native engines."""
import asyncio
import json
from contextlib import ExitStack

from tinyserve_core import Engine


def traffic():
    # Eight lanes. Start with a burst, then alternate loud and quiet periods.
    heavy = [(0, "alpha", 112)] * 8
    for second, count in enumerate((14, 10, 3, 16, 6, 13, 8, 10)):
        heavy.extend((second + (i + .5) / count, "alpha", 112) for i in range(count))
    probes = [(.125 + i / 4, "beta", 16) for i in range(32)]
    return sorted(heavy + probes)


async def simulate(publish):
    """Record engine events off the HTTP send path. Times are elapsed milliseconds."""
    clock = asyncio.get_running_loop().time
    arrivals = traffic()
    rows = []
    with ExitStack() as stack:
        engines = []
        for fair in (False, True):
            engine = Engine(max_batch_size=8, tenant_fairness=fair)
            stack.callback(engine.shutdown)
            engines.append(engine)
        lookup = [{}, {}]
        start = clock()
        next_frame = 0
        while True:
            while len(rows) < len(arrivals) and arrivals[len(rows)][0] <= clock() - start:
                _, tenant, target = arrivals[len(rows)]
                seed = len(rows)
                prompt = list(f"compare:{seed:08d}".encode())
                row = dict(tenant=tenant, at=round((clock() - start) * 1000, 2),
                           first=[None, None], end=[None, None])
                rows.append(row)
                for i, engine in enumerate(engines):
                    key = engine.submit(prompt, target, tenant, 0, seed)
                    lookup[i][key] = row
            for i, engine in enumerate(engines):
                while (event := engine.poll()) is not None:
                    kind = event["type"]
                    if kind == "token":
                        row = lookup[i][event["id"]]
                        if row["first"][i] is None:
                            row["first"][i] = round((clock() - start) * 1000, 2)
                    elif kind == "finished":
                        lookup[i].pop(event["id"])["end"][i] = round((clock() - start) * 1000, 2)
                    else:
                        raise RuntimeError("Unexpected engine event")
            now = clock() - start
            done = len(rows) == len(arrivals) and not any(lookup)
            if now >= next_frame or done:
                publish(dict(ms=round(now * 1000, 2), done=done, rows=rows))
                next_frame = now + .1
            if done:
                return
            await asyncio.sleep(.005)


async def comparison_frames():
    # Keep only the newest full frame if a viewer is on a slow connection.
    frames = asyncio.Queue(maxsize=1)

    def publish(data):
        if frames.full():
            frames.get_nowait()
        frames.put_nowait(json.dumps(data, separators=(",", ":")) + "\n")

    async def produce():
        try:
            async with asyncio.timeout(60):
                await simulate(publish)
        except Exception:
            publish({"error": "Comparison interrupted. Start a fresh run."})

    task = asyncio.create_task(produce())
    try:
        while True:
            frame = await frames.get()
            yield frame
            if task.done() and frames.empty():
                break
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
