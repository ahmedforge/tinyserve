import asyncio
import json
import math
import random
from collections import Counter, deque
from contextlib import aclosing
from pathlib import Path
from typing import Literal

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .fairness import comparison_frames


class Controls(BaseModel):
    rate: int = Field(ge=1, le=30)
    mode: Literal["continuous", "static"]


class ComparisonResponse(StreamingResponse):
    """Hold the worker slot through response cleanup, including early disconnects."""

    def __init__(self, lock):
        self.lock = lock
        super().__init__(comparison_frames(), media_type="application/x-ndjson",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def __call__(self, scope, receive, send):
        async with self.lock, aclosing(self.body_iterator):
            await super().__call__(scope, receive, send)


class Dashboard:
    def __init__(self, gateway, clock):
        self.gateway, self.clock = gateway, clock
        self.requests = {name: deque() for name in gateway.budgets}
        self.tokens, self.latencies = deque(), deque()
        self.denied, self.rejects = Counter(), deque(maxlen=64)
        self.rate, self.task = 5, None
        self.lock = asyncio.Lock()
        self.prefix = "Summarize the following inference trace. " * 2

    @staticmethod
    def trim(window, cutoff):
        while window and window[0][0] <= cutoff:
            window.popleft()

    def admit(self, tenant, cost):
        now = self.clock()
        self.trim(self.requests[tenant], now - 60)
        self.requests[tenant].append((now, cost))

    def token(self, now, ttft):
        self.trim(self.tokens, now - 1)
        self.tokens.append((now,))
        if ttft is not None:
            self.trim(self.latencies, now - 5)
            self.latencies.append((now, ttft * 1000))

    def reject(self, tenant, reason):
        if reason in ("requests_per_second", "tokens_per_minute"):
            self.denied[tenant] += 1
        if reason != "engine_capacity":  # Already recorded in the native log.
            self.rejects.append(dict(step=self.gateway.engine.stats()["step"], type="rejected",
                                     tenant=tenant, reason=reason, id=None))

    def snapshot(self):
        g, now = self.gateway, self.clock()
        view = g.engine.snapshot(g.max_queue)
        self.trim(self.tokens, now - 1)
        self.trim(self.latencies, now - 5)
        latencies = sorted(ms for _, ms in self.latencies)
        view["signals"] = {"tps": len(self.tokens)}
        for p in (50, 95):
            index = math.ceil(len(latencies) * p / 100) - 1
            view["signals"][f"p{p}"] = round(latencies[index], 2) if latencies else None
        positions = {}
        for i, row in enumerate(view["waiting"]["items"], 1):
            positions.setdefault(row["tenant"], i)
        view["tenants"] = []
        for name, budget in g.budgets.items():
            requests = self.requests[name]
            self.trim(requests, now - 60)
            view["tenants"].append(dict(name=name, rps=sum(t > now - 1 for t, _ in requests),
                                        rps_limit=budget.rps, tpm=sum(n for _, n in requests),
                                        tpm_limit=budget.tpm, limited=self.denied[name],
                                        position=positions.get(name)))
        view["events"] = sorted(view["events"] + list(self.rejects), key=lambda e: e["step"])[-64:]
        view["demo"] = self.status()
        view["prefix"] = self.prefix
        return view

    def status(self):
        return {"running": self.task is not None and not self.task.done(), "rate": self.rate}

    async def load(self, app, keys):
        rng = random.Random(712)
        index = 0
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://tinyserve") as client, asyncio.TaskGroup() as group:
            while True:
                burst = min(self.rate, rng.randint(3, 7))
                for _ in range(burst):
                    prefix = self.prefix if rng.random() < .7 else f"Trace {index} " * 6
                    body = dict(prompt=prefix + str(index), seed=index, priority=rng.randrange(3),
                                max_tokens=rng.randint(80, 200))
                    group.create_task(client.post("/v1/completions", json=body,
                                                  headers={"X-API-Key": keys[index % len(keys)]}))
                    index += 1
                await asyncio.sleep(burst / self.rate)

    async def stop(self):
        async with self.lock:
            if self.task:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
                self.task = None
            return self.status()


def mount_dashboard(app):
    assets = Path(__file__).with_name("ui")
    app.mount("/ui/assets", StaticFiles(directory=assets), name="assets")

    comparison = asyncio.Lock()

    @app.get("/ui/fairness")
    async def fairness():
        return FileResponse(assets / "fairness.html")

    @app.post("/ui/fairness/run")
    async def compare(request: Request):
        gateway = app.state.gateway
        if not gateway.tenant_for(request.headers):
            raise HTTPException(401, "Check the API key and try again.")
        if comparison.locked():
            raise HTTPException(409, "Another comparison is running. Try again shortly.")
        return ComparisonResponse(comparison)

    @app.get("/ui")
    async def ui():
        return FileResponse(assets / "index.html")

    @app.get("/ui/stream")
    async def stream():
        gateway = app.state.gateway

        async def frames():
            while gateway.ready:
                yield "data: " + json.dumps(gateway.dashboard.snapshot(), separators=(",", ":")) + "\n\n"
                await asyncio.sleep(.2)

        return StreamingResponse(frames(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/ui/demo/{action}")
    async def control(action: Literal["start", "stop", "configure"], request: Request,
                      settings: Controls | None = None):
        gateway = app.state.gateway
        if not gateway.tenant_for(request.headers):
            raise HTTPException(401, "Enter a valid API key")
        demo = gateway.dashboard
        if action == "stop":
            return await demo.stop()
        async with demo.lock:
            if settings:
                demo.rate = settings.rate
                gateway.engine.set_mode(settings.mode)
            if action == "start" and not demo.status()["running"]:
                keys = [key for key in ("local-alpha", "local-beta", "local-gamma") if key in gateway.keys]
                if not keys:
                    raise HTTPException(409, "Demo requires the local development tenants")
                demo.task = asyncio.create_task(demo.load(app, keys))
            return demo.status()
