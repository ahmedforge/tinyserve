import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST
from pydantic import BaseModel, ConfigDict, Field

from tinyserve_core import Engine

from .limits import load_config
from .metrics import Metrics, RequestTiming
from .dashboard import Dashboard, mount_dashboard


class Completion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    prompt: str
    max_tokens: int = Field(default=16, gt=0, le=2**63 - 1)
    stream: bool = False
    priority: int = Field(default=0, ge=-(2**31), lt=2**31)
    seed: int = Field(default=0, ge=0, lt=2**64)


class Gateway:
    def __init__(self, path, clock, engine_factory):
        config, self.keys, self.budgets = load_config(path, clock)
        self.max_queue = config.max_queue
        self.max_pending_ms = config.max_pending_ms
        self.tenant_fairness = config.tenant_fairness
        self.engine = engine_factory(tenant_fairness=True) if self.tenant_fairness else engine_factory()
        self.metrics = Metrics(self.engine, clock)
        self.dashboard = Dashboard(self, clock)
        self.metrics.on_reject = self.dashboard.reject
        self.channels = {}
        self.closing = False
        self.pump = asyncio.create_task(self.dispatch())

    @property
    def ready(self):
        return not self.closing and not self.pump.done()

    async def dispatch(self):
        # Engine.poll is a single shared FIFO. Only this task consumes it.
        try:
            while not self.closing:
                first = await asyncio.to_thread(self.engine.poll, 1000)
                for index in range(128):
                    event = first if index == 0 else self.engine.poll()
                    if event is None:
                        break
                    channel = self.channels.get(event["id"])
                    if channel is not None:
                        queue, timing = channel
                        if event["type"] == "token":
                            self.dashboard.token(*timing.token())
                        queue.put_nowait(event)
        finally:
            for queue, _ in self.channels.values():
                queue.put_nowait({"type": "unavailable"})

    async def close(self):
        self.closing = True
        await self.dashboard.stop()
        await asyncio.to_thread(self.engine.shutdown)
        await self.pump

    def tenant_for(self, headers):
        scheme, _, bearer = headers.get("authorization", "").partition(" ")
        key = headers.get("x-api-key")
        if scheme.lower() == "bearer":
            key = bearer if key in (None, bearer) else None
        return self.keys.get(key)

    def pending_too_long(self, tenant=None):
        if self.max_pending_ms is None:
            return False
        # Channels retain admission order. Skip streams already delivering tokens.
        for _, timing in self.channels.values():
            if self.tenant_fairness and timing.tenant != tenant:
                continue
            if timing.previous is None:
                return self.metrics.clock() >= timing.start + self.max_pending_ms / 1000
        return False

    def start(self, headers, body):
        tenant = self.tenant_for(headers)
        if tenant is None:
            self.metrics.reject(None, "invalid_api_key")
            raise HTTPException(401, "Invalid API key", headers={"WWW-Authenticate": "Bearer"})
        if not self.ready or self.engine.stats()["waiting"] >= self.max_queue:
            self.metrics.reject(tenant, "queue_full" if self.ready else "unavailable")
            raise HTTPException(503, "Engine unavailable or queue full")
        if self.pending_too_long(tenant):
            self.metrics.reject(tenant, "first_token_backlog")
            raise HTTPException(503, "First-token backlog", headers={"Retry-After": "1"})

        # One simulated input token per UTF-8 byte. Reserve the entire output
        # allowance before submission so concurrent streams cannot overspend.
        prompt = list(body.prompt.encode("utf-8"))
        cost = len(prompt) + body.max_tokens
        budget = self.budgets[tenant]
        if cost > budget.tpm:
            self.metrics.reject(tenant, "token_capacity")
            raise HTTPException(422, "Request exceeds the tenant's token bucket capacity")
        denied = budget.reserve(cost)
        if denied:
            reason, delay = denied
            self.metrics.reject(tenant, reason)
            raise HTTPException(429, reason, headers={"Retry-After": str(delay)})

        # No await between submission and registration: dispatch cannot race us.
        timing = RequestTiming(self.metrics, tenant)
        try:
            request_id = self.engine.submit(prompt, body.max_tokens, tenant,
                                            body.priority, body.seed)
        except RuntimeError as exc:
            self.metrics.reject(tenant, "unavailable")
            raise HTTPException(503, "Engine unavailable") from exc
        self.channels[request_id] = asyncio.Queue(), timing
        self.dashboard.admit(tenant, cost)
        return CompletionResponse(self, request_id, len(prompt), body.stream, tenant)


class CompletionResponse(StreamingResponse):
    def __init__(self, gateway, request_id, prompt_tokens, stream, tenant):
        self.gateway = gateway
        self.request_id = request_id
        self.prompt_tokens = prompt_tokens
        self.stream = stream
        self.tenant = tenant
        self.finished = False
        self.queue, self.timing = gateway.channels[request_id]
        super().__init__(self.frames(), media_type="text/event-stream",
                         headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    def payload(self, text, finish=None):
        return {"id": f"cmpl-{self.request_id}", "object": "text_completion",
                "choices": [{"index": 0, "text": text, "finish_reason": finish}]}

    async def tokens(self):
        event = self.first
        while event["type"] == "token":
            # The simulated model has no vocabulary. Map IDs to printable ASCII.
            yield chr(32 + event["token"] % 95)
            event = await self.queue.get()
        self.finished = event["type"] == "finished"

    async def frames(self):
        async for text in self.tokens():
            yield f"data: {json.dumps(self.payload(text))}\n\n"
        final = self.payload("", "length") if self.finished else {"error": "Engine stopped"}
        yield f"data: {json.dumps(final)}\n\n"
        yield "data: [DONE]\n\n"

    async def respond(self, scope, receive, send):
        # Wait for acceptance before sending HTTP 200 or any SSE headers.
        self.first = await self.queue.get()
        if self.first["type"] == "rejected":
            self.gateway.metrics.reject(self.tenant, "engine_capacity")
            response = JSONResponse({"detail": "Request exceeds engine capacity"}, 422)
        elif self.first["type"] != "token":
            self.gateway.metrics.reject(self.tenant, "unavailable")
            response = JSONResponse({"detail": "Engine unavailable"}, 503)
        elif self.stream:
            await self.stream_response(send)
            if self.finished:
                self.timing.complete()
            return
        else:
            parts = [text async for text in self.tokens()]
            if not self.finished:
                self.gateway.metrics.reject(self.tenant, "unavailable")
                response = JSONResponse({"detail": "Engine stopped"}, 503)
            else:
                data = self.payload("".join(parts), "length")
                data["usage"] = {"prompt_tokens": self.prompt_tokens,
                                 "completion_tokens": len(parts),
                                 "total_tokens": self.prompt_tokens + len(parts)}
                response = JSONResponse(data)
        await response(scope, receive, send)
        if self.finished:
            self.timing.complete()

    async def __call__(self, scope, receive, send):
        # A single disconnect listener covers non-streaming requests, time in
        # the waiting queue and SSE, including clients that leave before token 1.
        writer = asyncio.create_task(self.respond(scope, receive, send))
        listener = asyncio.create_task(self.listen_for_disconnect(receive))
        try:
            done, _ = await asyncio.wait((writer, listener), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except OSError:
            # ASGI 2.4 servers can signal a closed socket directly from send().
            pass
        finally:
            self.gateway.channels.pop(self.request_id, None)
            self.gateway.engine.cancel(self.request_id)
            writer.cancel()
            listener.cancel()
            await asyncio.gather(writer, listener, return_exceptions=True)


def create_app(config_path=None, *, clock=time.monotonic, engine_factory=Engine):
    path = config_path or os.environ.get("TINYSERVE_CONFIG", Path(__file__).with_name("tenants.yaml"))

    @asynccontextmanager
    async def lifespan(app):
        gateway = Gateway(path, clock, engine_factory)
        app.state.gateway = gateway
        try:
            yield
        finally:
            await gateway.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.gateway = None
    mount_dashboard(app)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        gateway = app.state.gateway
        if gateway is not None and request.scope["route"].path == "/v1/completions":
            gateway.metrics.reject(gateway.tenant_for(request.headers), "invalid_request")
        return await request_validation_exception_handler(request, exc)

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        gateway = app.state.gateway
        if gateway is None:
            raise HTTPException(503, "Engine unavailable")
        return Response(gateway.metrics.render(), headers={"Content-Type": CONTENT_TYPE_LATEST})

    @app.get("/health/live")
    async def live():
        return {"status": "live"}

    @app.get("/health/ready")
    async def ready():
        gateway = app.state.gateway
        if gateway is None or not gateway.ready:
            raise HTTPException(503, "Engine unavailable")
        return {"status": "ready"}

    @app.post("/v1/completions")
    async def completions(request: Request, body: Completion):
        gateway = app.state.gateway
        if gateway is None:
            raise HTTPException(503, "Engine unavailable")
        return gateway.start(request.headers, body)

    return app
