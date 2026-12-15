import asyncio
import json
from typing import Literal

import httpx
import pytest
import pytest_asyncio
from pydantic import BaseModel

from gateway.app import create_app
from gateway import fairness


pytestmark = pytest.mark.asyncio
AUTH = {"X-API-Key": "local-alpha"}


class Block(BaseModel):
    id: int
    state: Literal["free", "owned", "shared"]
    ref_count: int
    owner: int | None
    priority: int | None
    prefix_hash: str | None


class Slot(BaseModel):
    id: int
    tenant: str
    priority: int
    phase: Literal["prefill", "decode", "waiting"]
    prefilled: int
    prompt_size: int
    generated: int
    target: int


class Waiting(BaseModel):
    length: int
    items: list[Slot]


class Tenant(BaseModel):
    name: str
    rps: int
    rps_limit: float
    tpm: int
    tpm_limit: int
    limited: int
    position: int | None


class Event(BaseModel):
    step: int
    type: Literal["preempted", "cache_hit", "finished", "rejected", "cancelled"]
    id: int | None


class Snapshot(BaseModel):
    step: int
    stats: dict[str, int]
    mode: Literal["static", "continuous"]
    max_batch_size: int
    blocks: list[Block]
    running: list[Slot]
    waiting: Waiting
    tenants: list[Tenant]
    signals: dict[str, float | None]
    events: list[Event]
    demo: dict[str, bool | int]


@pytest_asyncio.fixture
async def console():
    app = create_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            yield app, client


async def test_local_dashboard_assets(console):
    _, client = console
    page = await client.get("/ui")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "https://" not in page.text and "http://" not in page.text
    assert 'id="map"' in page.text and 'id="prompt"' in page.text
    assert 'href="/ui/fairness"' in page.text
    for name in ("console.js", "console.css"):
        path = "/ui/assets/" + name
        assert path in page.text
        assert (await client.get(path)).status_code == 200


async def test_scheduler_lab_recording(console):
    _, client = console
    page = await client.get("/ui/fairness")
    assert page.status_code == 200
    for name in ("fairness.js", "fairness-live.js", "fairness.css"):
        url = "/ui/assets/" + name
        assert url in page.text and (await client.get(url)).status_code == 200
    sample = (await client.get("/ui/assets/sample.json")).json()
    assert sample["done"]
    assert len(sample["rows"]) == len(fairness.traffic()) == 120
    for row, (_, name, _) in zip(sample["rows"], fairness.traffic(), strict=True):
        assert row["tenant"] == name
        for i in (0, 1):
            assert row["at"] <= row["first"][i] <= row["end"][i] <= sample["ms"]


async def test_scheduler_lab_isolated_live_engines(console, monkeypatch):
    app, client = console
    path = "/ui/fairness/run"
    assert (await client.post(path)).status_code == 401
    monkeypatch.setattr(fairness, "traffic", lambda: [(0, "alpha", 2), (.12, "beta", 1)])
    gateway = app.state.gateway
    for _ in range(2):
        response = await client.post(path, headers=AUTH)
        assert response.status_code == 200
        assert "local-alpha" not in response.text
        frames = [json.loads(line) for line in response.text.splitlines()]
        assert not frames[0]["done"] and frames[-1]["done"]
        assert frames[-1]["ms"] >= 120
        assert [row["tenant"] for row in frames[-1]["rows"]] == ["alpha", "beta"]
        for row in frames[-1]["rows"]:
            for i in (0, 1):
                assert row["at"] <= row["first"][i] <= row["end"][i] <= frames[-1]["ms"]
    assert gateway.engine.stats()["step"] == 0
    assert not gateway.channels


async def test_real_sse_frames_validate_and_disconnect(console):
    app, client = console
    await client.post("/v1/completions", json={"prompt": "no credentials"})
    await client.post("/v1/completions", json={"prompt": "hello", "max_tokens": 1}, headers=AUTH)
    # HTTPX buffers infinite streams, so consume two actual ASGI frames directly.
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
             "method": "GET", "path": "/ui/stream", "query_string": b"", "scheme": "http",
             "headers": [], "http_version": "1.1"}
    frames, disconnect = [], asyncio.Event()

    async def receive():
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
            assert dict(message["headers"])[b"content-type"].startswith(b"text/event-stream")
            return
        raw = message["body"]
        assert raw.startswith(b"data: ") and raw.endswith(b"\n\n")
        assert b"local-alpha" not in raw
        frames.append(Snapshot.model_validate(json.loads(raw[6:]), strict=True))
        if len(frames) == 2:
            disconnect.set()

    async with asyncio.timeout(3):
        await app(scope, receive, send)
    assert len(frames) == 2
    for view in frames:
        assert len(view.blocks) == view.stats["total_blocks"]
        assert len(view.running) == view.stats["running"]
        assert view.waiting.length == view.stats["waiting"]
        assert set(view.signals) == {"tps", "p50", "p95"}
        assert {e.type for e in view.events} == {"finished", "rejected"}
        assert view.tenants[0].tpm == 6


async def test_demo_control_and_cleanup(console):
    app, client = console
    gateway = app.state.gateway
    path = "/ui/demo/"
    assert (await client.post(path + "start")).status_code == 401
    assert (await client.post(path + "configure", headers=AUTH,
                              json={"rate": 0, "mode": "static"})).status_code == 422
    for _ in range(2):
        response = await client.post(path + "start", headers=AUTH, json={"rate": 6, "mode": "static"})
        assert response.json() == {"running": True, "rate": 6}
        task = gateway.dashboard.task
        await client.post(path + "start", headers=AUTH)
        assert gateway.dashboard.task is task
        async with asyncio.timeout(3):
            while len(gateway.channels) < 3:
                await asyncio.sleep(.001)
        view = Snapshot.model_validate(gateway.dashboard.snapshot(), strict=True)
        assert view.mode == "static" and view.demo["running"]
        assert len([t for t in view.tenants if t.tpm > 0]) == 3
        updated = await client.post(path + "configure", headers=AUTH,
                                    json={"rate": 12, "mode": "continuous"})
        assert updated.json() == {"running": True, "rate": 12}
        assert gateway.engine.snapshot()["mode"] == "continuous"
        for _ in range(2):
            assert not (await client.post(path + "stop", headers=AUTH)).json()["running"]
        assert task.done() and not gateway.channels
        assert gateway.engine.stats()["waiting"] == gateway.engine.stats()["running"] == 0


async def test_lifespan_stops_live_demo():
    app = create_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            await client.post("/ui/demo/start", headers=AUTH)
            gateway = app.state.gateway
            task = gateway.dashboard.task
            async with asyncio.timeout(3):
                while not gateway.channels:
                    await asyncio.sleep(.001)
    assert task.done() and gateway.pump.done()
    assert not gateway.channels and not gateway.dashboard.status()["running"]
