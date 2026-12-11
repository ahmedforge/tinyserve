import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from tinyserve_core import Engine

from .limits import load_config


class Completion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    prompt: str
    max_tokens: int = Field(default=16, gt=0, le=2**63 - 1)
    stream: bool = False
    priority: int = Field(default=0, ge=-(2**31), lt=2**31)
    seed: int = Field(default=0, ge=0, lt=2**64)


class Gateway:
    def __init__(self, path, clock, engine_factory):
        self.max_queue, self.keys, self.budgets = load_config(path, clock)
        self.engine = engine_factory()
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
                    queue = self.channels.get(event["id"])
                    if queue is not None:
                        queue.put_nowait(event)
        finally:
            for queue in self.channels.values():
                queue.put_nowait({"type": "unavailable"})

    async def close(self):
        self.closing = True
        await asyncio.to_thread(self.engine.shutdown)
        await self.pump

    def start(self, headers, body):
        scheme, _, bearer = headers.get("authorization", "").partition(" ")
        key = headers.get("x-api-key")
        if scheme.lower() == "bearer":
            key = bearer if key in (None, bearer) else None
        tenant = self.keys.get(key)
        if tenant is None:
            raise HTTPException(401, "Invalid API key", headers={"WWW-Authenticate": "Bearer"})
        if not self.ready or self.engine.stats()["waiting"] >= self.max_queue:
            raise HTTPException(503, "Engine unavailable or queue full")

        # One simulated input token per UTF-8 byte. Reserve the entire output
        # allowance before submission so concurrent streams cannot overspend.
        prompt = list(body.prompt.encode("utf-8"))
        cost = len(prompt) + body.max_tokens
        budget = self.budgets[tenant]
        if cost > budget.tpm:
            raise HTTPException(422, "Request exceeds the tenant's token bucket capacity")
        denied = budget.reserve(cost)
        if denied:
            reason, delay = denied
            raise HTTPException(429, reason, headers={"Retry-After": str(delay)})

        # No await between submission and registration: dispatch cannot race us.
        try:
            request_id = self.engine.submit(prompt, body.max_tokens, tenant,
                                            body.priority, body.seed)
        except RuntimeError as exc:
            raise HTTPException(503, "Engine unavailable") from exc
        self.channels[request_id] = asyncio.Queue()
        return CompletionResponse(self, request_id, len(prompt), body.stream)


class CompletionResponse(StreamingResponse):
    def __init__(self, gateway, request_id, prompt_tokens, stream):
        self.gateway = gateway
        self.request_id = request_id
        self.prompt_tokens = prompt_tokens
        self.stream = stream
        self.queue = gateway.channels[request_id]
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
            response = JSONResponse({"detail": "Request exceeds engine capacity"}, 422)
        elif self.first["type"] != "token":
            response = JSONResponse({"detail": "Engine unavailable"}, 503)
        elif self.stream:
            return await self.stream_response(send)
        else:
            parts = [text async for text in self.tokens()]
            if not self.finished:
                response = JSONResponse({"detail": "Engine stopped"}, 503)
            else:
                data = self.payload("".join(parts), "length")
                data["usage"] = {"prompt_tokens": self.prompt_tokens,
                                 "completion_tokens": len(parts),
                                 "total_tokens": self.prompt_tokens + len(parts)}
                response = JSONResponse(data)
        await response(scope, receive, send)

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
