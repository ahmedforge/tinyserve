import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from gateway.app import create_app
from gateway.metrics import RequestTiming
from tinyserve_core import Engine


pytestmark = pytest.mark.asyncio
URL = "/v1/completions"
AUTH = {"Authorization": "Bearer first-key"}


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "tenants.yaml"
    path.write_text("""
max_queue: 8
tenants:
  first:
    api_keys: [first-key, other-first-key]
    requests_per_second: 2
    tokens_per_minute: 60
  second:
    api_keys: [second-key]
    requests_per_second: 30
    tokens_per_minute: 50000
""", encoding="utf-8")
    return path


@asynccontextmanager
async def client_for(app):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            yield client


def instant():
    return Engine(real_time=False)


async def test_liveness_and_readiness_follow_lifespan(config):
    app = create_app(config)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        assert (await client.get("/health/live")).status_code == 200
        assert (await client.get("/health/ready")).status_code == 503
        assert (await client.post(URL, headers=AUTH, json={"prompt": ""})).status_code == 503
        async with app.router.lifespan_context(app):
            assert (await client.get("/health/ready")).status_code == 200
        assert (await client.get("/health/ready")).status_code == 503
        assert (await client.post(URL, headers=AUTH, json={"prompt": ""})).status_code == 503
        assert app.state.gateway.pump.done()


async def test_auth_and_input_rejections_never_submit(config):
    app = create_app(config, engine_factory=instant)
    async with client_for(app) as client:
        for headers in [{}, {"Authorization": "Bearer wrong"}, {"X-API-Key": "wrong"},
                        {"Authorization": "Basic first-key"}, {**AUTH, "X-API-Key": "second-key"}]:
            response = await client.post(URL, headers=headers, json={"prompt": "hi"})
            assert response.status_code == 401
            assert response.headers["WWW-Authenticate"] == "Bearer"
        for fields in [{"max_tokens": 0}, {"max_tokens": -1}, {"seed": -1},
                       {"priority": 2**31}, {"prompt": 3}, {"stream": "yes"}, {"max_tokens": 61}]:
            response = await client.post(URL, headers=AUTH, json={"prompt": "", **fields})
            assert response.status_code == 422
        assert app.state.gateway.engine.stats()["step"] == 0


async def test_request_budget_is_shared_by_keys_and_isolated_by_tenant(config):
    now = [0.0]
    app = create_app(config, clock=lambda: now[0], engine_factory=instant)
    async with client_for(app) as client:
        async def post(headers):
            return await client.post(URL, headers=headers, json={"prompt": "a", "max_tokens": 1})

        assert (await post(AUTH)).status_code == 200
        assert (await post(AUTH)).status_code == 200
        denied = await post({"X-API-Key": "other-first-key"})
        assert denied.status_code == 429
        assert denied.json()["detail"] == "requests_per_second"
        assert denied.headers["Retry-After"] == "1"
        assert (await post({"X-API-Key": "second-key"})).status_code == 200
        now[0] += 0.5
        assert (await post(AUTH)).status_code == 200


async def test_token_refill_rounding_and_atomic_debit(config):
    now = [0.0]
    app = create_app(config, clock=lambda: now[0], engine_factory=instant)
    async with client_for(app) as client:
        async def post(size):
            return await client.post(URL, headers=AUTH, json={"prompt": "é", "max_tokens": size})

        response = await post(56)
        assert response.json()["usage"]["total_tokens"] == 58
        denied = await post(3)
        assert denied.status_code == 429
        assert denied.json()["detail"] == "tokens_per_minute"
        assert denied.headers["Retry-After"] == "3"
        now[0] = 2.25
        assert (await post(3)).headers["Retry-After"] == "1"
        assert (await post(1)).status_code == 200
        now[0] = 6
        assert (await post(3)).status_code == 200


@pytest.mark.parametrize("limit", ["0", "-1", "true", "0.5"])
async def test_invalid_pending_threshold(config, limit):
    config.write_text(config.read_text() + f"\nmax_pending_ms: {limit}\n")
    app = create_app(config)
    with pytest.raises(ValueError, match="max_pending_ms"):
        async with app.router.lifespan_context(app):
            pytest.fail("invalid threshold accepted")


@pytest.mark.parametrize("enabled", [False, True])
async def test_first_token_backlog_admission_and_recovery(config, enabled):
    if enabled:
        config.write_text(config.read_text() + "\nmax_pending_ms: 500\n")
    now = [0.0]
    app = create_app(config, clock=lambda: now[0], engine_factory=instant)
    async with client_for(app) as client:
        gateway = app.state.gateway
        # Hold a synthetic channel before its first token without racing the engine.
        pending = RequestTiming(gateway.metrics)
        gateway.channels[-1] = asyncio.Queue(), pending
        body = {"prompt": "", "max_tokens": 1}
        now[0] = .499
        assert not gateway.pending_too_long()
        now[0] = .5
        if not enabled:
            assert (await client.post(URL, headers=AUTH, json=body)).status_code == 200
            return
        for stream in (True, False):
            response = await client.post(URL, headers=AUTH, json={**body, "stream": stream})
            assert response.status_code == 503
            assert response.headers["Retry-After"] == "1"
        assert gateway.engine.stats()["step"] == 0
        budget = gateway.budgets["first"]
        assert (budget.requests, budget.tokens) == (2, 60)
        assert gateway.metrics.registry.get_sample_value(
            "tinyserve_rejections_total", {"tenant": "first", "reason": "first_token_backlog"}
        ) == 2
        pending.token()
        # A stream that already received a token cannot mask another waiting one.
        gateway.channels[-2] = asyncio.Queue(), RequestTiming(gateway.metrics)
        now[0] = 1
        assert gateway.pending_too_long()
        gateway.channels.pop(-2)
        assert not gateway.pending_too_long()
        for _ in range(2):
            assert (await client.post(URL, headers=AUTH, json=body)).status_code == 200


@pytest.mark.parametrize("fair", [False, True])
async def test_guard_is_tenant_scoped_only_with_fairness(config, fair):
    config.write_text(config.read_text() + f"\nmax_pending_ms: 500\ntenant_fairness: {str(fair).lower()}\n")
    now = [0.0]
    app = create_app(config, clock=lambda: now[0])
    async with client_for(app) as client:
        gateway = app.state.gateway
        assert gateway.engine.snapshot()["tenant_fairness"] is fair
        gateway.channels[-1] = asyncio.Queue(), RequestTiming(gateway.metrics, "first")
        now[0] = .5
        body = {"prompt": "", "max_tokens": 1}
        assert (await client.post(URL, headers=AUTH, json=body)).status_code == 503
        second = {"X-API-Key": "second-key"}
        response = await client.post(URL, headers=second, json=body)
        assert response.status_code == (200 if fair else 503)
        gateway.channels[-2] = asyncio.Queue(), RequestTiming(gateway.metrics, "second")
        now[0] = 1
        assert (await client.post(URL, headers=second, json=body)).status_code == 503


async def test_queue_pressure_returns_503_without_charging_tenant(config):
    app = create_app(config, clock=lambda: 0, engine_factory=lambda: Engine(max_batch_size=1))
    async with client_for(app) as client:
        engine = app.state.gateway.engine
        ids = [engine.submit([1], 2000) for _ in range(9)]
        assert engine.stats()["waiting"] >= 8
        response = await client.post(URL, headers=AUTH, json={"prompt": "p"})
        assert response.status_code == 503
        assert "retry-after" not in response.headers
        for request_id in reversed(ids):
            assert engine.cancel(request_id)
        for _ in range(2):
            assert (await client.post(URL, headers=AUTH, json={"prompt": "p"})).status_code == 200


@pytest.mark.parametrize("stream", [False, True])
async def test_engine_rejection_precedes_response_headers(config, stream):
    app = create_app(config, engine_factory=lambda: Engine(total_blocks=1, block_size=4))
    async with client_for(app) as client:
        response = await client.post(URL, headers=AUTH,
                                     json={"prompt": "abc", "max_tokens": 2, "stream": stream})
        assert response.status_code == 422
        assert response.json()["detail"] == "Request exceeds engine capacity"
        assert not app.state.gateway.channels


async def test_submit_failure_returns_503(config):
    class Unavailable(Engine):
        def submit(self, *args):
            raise RuntimeError("engine shut down")

    app = create_app(config, engine_factory=Unavailable)
    async with client_for(app) as client:
        response = await client.post(URL, headers=AUTH, json={"prompt": "abc"})
        assert response.status_code == 503
        assert not app.state.gateway.channels


@pytest.mark.parametrize("stream", [True, False])
async def test_queued_request_cancelled_before_first_token(config, stream):
    app = create_app(config, engine_factory=lambda: Engine(max_batch_size=1))
    async with client_for(app) as client:
        gateway = app.state.gateway
        blocker = gateway.engine.submit([1], 2000)
        async with asyncio.timeout(3):
            pending = asyncio.create_task(client.post(URL, headers=AUTH,
                                                      json={"prompt": "x", "stream": stream}))
            while not gateway.channels:
                await asyncio.sleep(0)
            request_id, = gateway.channels
            assert gateway.engine.cancel(request_id)
            response = await pending
        assert response.status_code == 503
        assert not gateway.channels
        assert gateway.engine.cancel(blocker)


async def test_stream_matches_json_and_concurrent_requests_are_routed(config):
    app = create_app(config, engine_factory=instant)
    async with client_for(app) as client:
        async def post(seed, stream):
            return await client.post(URL, headers={"X-API-Key": "second-key"},
                                     json={"prompt": "same", "seed": seed, "priority": seed,
                                           "stream": stream, "max_tokens": 9})

        results = await asyncio.gather(*(post(i, s) for i in range(5) for s in (False, True)))
        ids, outputs = set(), set()
        for regular, stream in zip(results[::2], results[1::2]):
            assert regular.status_code == stream.status_code == 200
            assert stream.headers["content-type"].startswith("text/event-stream")
            chunks = stream.text.split("\n\n")
            assert chunks[-2:] == ["data: [DONE]", ""]
            events = [json.loads(chunk.removeprefix("data: ")) for chunk in chunks[:-2]]
            assert len(events) == 10
            assert len({event["id"] for event in events}) == 1
            assert all(e["choices"][0]["finish_reason"] is None for e in events[:-1])
            assert events[-1]["choices"][0]["finish_reason"] == "length"
            text = "".join(e["choices"][0]["text"] for e in events)
            assert len(text) == 9 and text == regular.json()["choices"][0]["text"]
            assert regular.json()["usage"] == {"prompt_tokens": 4, "completion_tokens": 9,
                                               "total_tokens": 13}
            ids.update((regular.json()["id"], events[0]["id"]))
            outputs.add(text)
        assert len(ids) == 10 and len(outputs) == 5
        assert not app.state.gateway.channels


@pytest.mark.parametrize("stream", [True, False])
async def test_disconnect_cancels_and_frees_real_kv_blocks(config, stream):
    app = create_app(config, engine_factory=lambda: Engine(prefix_cache=False))
    async with client_for(app) as client:
        engine = app.state.gateway.engine
        # HTTPX buffers ASGI responses. Drive receive/send directly to disconnect
        # during generation, before the response body has been collected.
        request = client.build_request("POST", URL, headers={"X-API-Key": "second-key"},
                                       json={"prompt": "abc", "max_tokens": 2000, "stream": stream})
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                 "method": "POST", "path": URL, "query_string": b"", "scheme": "http",
                 "headers": request.headers.raw, "http_version": "1.1"}
        scope["headers"] = [(key.lower(), value) for key, value in scope["headers"]]
        inbox = asyncio.Queue()
        inbox.put_nowait({"type": "http.request", "body": request.content, "more_body": False})
        first_frame = asyncio.Event()

        async def send(message):
            if message["type"] == "http.response.body":
                assert message["more_body"] and message["body"].startswith(b"data: ")
                first_frame.set()
                await asyncio.Event().wait()

        async with asyncio.timeout(3):
            task = asyncio.create_task(app(scope, inbox.get, send))
            if stream:
                await first_frame.wait()
            else:
                while not engine.stats()["used_blocks"]:
                    await asyncio.sleep(0)
            assert engine.stats()["used_blocks"] > 0
            inbox.put_nowait({"type": "http.disconnect"})
            await task
        assert engine.stats()["used_blocks"] == 0
        assert engine.snapshot()["events"][-1]["type"] == "cancelled"
        assert not app.state.gateway.channels


async def test_duplicate_key_configuration_is_rejected(config):
    config.write_text(config.read_text().replace("second-key", "first-key"))
    app = create_app(config)
    with pytest.raises(ValueError, match="unique"):
        async with app.router.lifespan_context(app):
            pytest.fail("duplicate credentials were accepted")
