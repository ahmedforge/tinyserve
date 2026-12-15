# tinyserve

[![Linux build, tests and sanitizers](https://github.com/ahmedforge/tinyserve/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ahmedforge/tinyserve/actions/workflows/ci.yml)
**C++17 · Python 3.12 · FastAPI · pybind11**

tinyserve is a **single-node LLM inference simulator**. It lets you watch a request wait for a batch slot, reuse a cached prompt, and stream tokens back to a client. A C++ scheduler manages paged key/value (KV) memory while a FastAPI gateway handles multiple tenants. The model generates deterministic tokens, so you can compare scheduling policies without a GPU or model weights.

**[Try the interactive replay →](https://ahmedforge.github.io/tinyserve/)** Compare FIFO and fair rotation on 120 recorded requests. No installation or API key required.

[Quickstart](#quickstart) · [Scheduler lab](#scheduler-lab) · [Architecture](#architecture) · [Batching](#continuous-vs-static-batching) · [API](#stream-a-request) · [Benchmarks](#benchmark-summary) · [Build and test](#build-and-test-on-linux)

![Live tinyserve console with all eight batch slots occupied, seven requests queued, and 190 of 256 KV blocks in use](docs/dashboard.jpg)

*Eight requests are running and seven are waiting. When a lane frees up, the scheduler can refill it on the next step.*

<details>
<summary>Watch 7.5 seconds of continuous batching</summary>

![Live demo showing lanes refilling as sequences finish and KV blocks change ownership](docs/batching.gif)

Follow the sequence IDs on the right. On the left, hollow cells are free, solid cells have one reference, and hatched cells have more than one. The prefix cache itself can hold a reference.

</details>

## Quickstart

With Git and Docker Compose v2 installed, run these commands in PowerShell or a Linux shell.

```sh
git clone https://github.com/ahmedforge/tinyserve.git
cd tinyserve
docker compose up --build --wait
```

Open the [live dashboard](http://127.0.0.1:8000/ui) and click **Start demo**. The prefilled key is `local-alpha`. The demo sends seeded bursts across three tenants.

1. Raise **Arrival rate** until requests begin to queue. Watch how quickly the sequence IDs change in **Batch lanes**.
2. Switch to **Static**. A lane can now sit idle while another sequence finishes, even with requests waiting.
3. Switch back to **Continuous**. In the playground, enable **Shared prefix** and send a prompt twice. Look for `CACHE_HIT` in the event log.

Click **Stop demo** to stop the generated traffic. The playground remains available.

| Local service | What to check |
| --- | --- |
| [Gateway readiness](http://127.0.0.1:8000/health/ready) | The gateway is accepting work. |
| [Prometheus targets](http://127.0.0.1:9090/targets) | Prometheus scrapes [engine metrics](http://127.0.0.1:8000/metrics) every five seconds. |
| [Grafana dashboard](http://127.0.0.1:3000/d/tinyserve-inference/tinyserve) | View latency, cache use and rejections after a few scrapes. |

Compose binds all three services to loopback. The [development keys](gateway/tenants.yaml) are public and Grafana allows anonymous viewing. Keep this setup local. Run `docker compose down` from the repository root to stop the stack.

## Scheduler lab

Open the [browser replay](https://ahmedforge.github.io/tinyserve/) and press **Replay**, or open the [local Scheduler lab](http://127.0.0.1:8000/ui/fairness) after the quickstart. The local version adds **Run live** to send the same 120 requests to two isolated C++ engines. One takes requests in arrival order (FIFO). The other rotates between tenants each time a slot opens. Both use eight slots and equal priorities.

![Scheduler lab comparing first-token waits for Beta and showing the eight decode lanes under fair rotation](docs/scheduler-lab.png)

1. Follow **Beta** to see what happens to short requests during Alpha's bursts. Select **Alpha** to inspect the cost to the busy tenant.
2. Hover over the plot or focus it and use the arrow keys to compare the same request on both engines. The p95 values update as first tokens arrive.
3. Switch between **FIFO** and **Fair rotation** in Batch history. Replay the run or drag the playhead to review the same moment in each policy.

The lab measures submission to first observed token on the server. It bypasses gateway admission and leaves the main engine unchanged. Each live run requires a valid API key and one comparison can run at a time per server process. For client-side measurements with real HTTP requests and admission limits, see the [noisy neighbor experiment](docs/benchmarks.md#noisy-neighbor-experiment).

To build an offline copy of the replay, run `python scripts/build_pages.py` with Python 3.12 and open `build/pages/index.html`. The [Pages workflow](.github/workflows/pages.yml) publishes that file from the shared chart code and [recorded trace](gateway/ui/sample.json).

## Architecture

![FastAPI passes requests to a dedicated C++ engine thread through pybind11. Per-request events flow back to clients. Snapshots feed the dashboard and metrics feed Prometheus and Grafana.](docs/architecture.svg)

The gateway and engine share one process. The Python event loop owns the HTTP connections. A dedicated C++ thread advances the batch, so an idle client connection never needs its own inference thread.

### How a request moves through the server

1. **Admit.** The [gateway](gateway/app.py) maps the API key to a tenant, checks queue capacity, then reserves a request and a token budget in the [tenant's two buckets](gateway/limits.py).
2. **Enqueue.** The [pybind11 bridge](src/bindings.cpp) releases the Python GIL during submission. The [engine](src/engine.cpp) assigns a request ID and moves pending work into the scheduler at the next step.
3. **Schedule.** The [scheduler](src/scheduler.cpp) admits higher priorities first and breaks ties in arrival order. By default, up to eight sequences share a budget of 512 tokens per step.
4. **Prefill and decode.** The [prefix cache](src/prefix_cache.cpp) checks full blocks against the prompt and its preceding blocks. The [model](src/model.cpp) processes the remaining prompt tokens. A sequence ready to decode emits one token per decode step.
5. **Deliver.** One dispatcher polls the engine and routes events by request ID. The gateway streams server-sent events (SSE) or collects a JSON response. A disconnect cancels the request, including while it waits for the first token.

The [dashboard](gateway/dashboard.py) reads snapshots at 5 Hz. It never consumes completion events. [Prometheus](monitoring/prometheus.yml) scrapes the [metrics endpoint](gateway/metrics.py) every five seconds for the [Grafana dashboard](monitoring/grafana/dashboards/tinyserve.json).

<details>
<summary>Plain-text architecture</summary>

```text
Client  -- POST /v1/completions --> FastAPI gateway
Client  <-- JSON or SSE -----------    |       ^
                                       |       | poll events
                         submit/cancel |       |
                               [ tinyserve_core / pybind11 ]
                                       |       |
                                       v       |
                                   C++ engine thread
                                    |-- Priority scheduler
                                    |-- Paged KV blocks and prefix cache
                                    +-- Simulated prefill and decode

Browser  <-- /ui/stream -- FastAPI <-- snapshot()
Grafana  <-- Prometheus <-- /metrics <-- gateway timings and engine stats
```

</details>

## Continuous vs. static batching

Suppose A and B start together and C is waiting. A and C each need two decode steps, while B needs five. Each letter represents one emitted token and a dot marks an idle lane. This example leaves out prefill and preemption.

```text
Step                 1   2   3   4   5   6   7
Continuous   lane 1  A   A   C   C   .   .   .
             lane 2  B   B   B   B   B   .   .

Static       lane 1  A   A   .   .   .   C   C
             lane 2  B   B   B   B   B   .   .
```

With continuous batching, C starts on step 3. With static batching it waits until step 6, after B finishes. A step's simulated cost depends on the work done, so a three-step head start does not imply a fixed number of milliseconds saved.

## Stream a request

Send a request with the default demo key. Use `stream: false` for one JSON response with token counts.

**PowerShell**

```powershell
$body = @{ prompt = "same prefix here"; max_tokens = 12; seed = 17; stream = $true } | ConvertTo-Json -Compress
$body | curl.exe -N http://127.0.0.1:8000/v1/completions -H "Content-Type: application/json" -H "X-API-Key: local-alpha" --data-binary "@-"
```

**Linux or macOS**

```sh
curl -N http://127.0.0.1:8000/v1/completions \
  -H 'Content-Type: application/json' -H 'X-API-Key: local-alpha' \
  -d '{"prompt":"same prefix here","max_tokens":12,"seed":17,"stream":true}'
```

Each UTF-8 input byte counts as one simulated token. Output IDs map to printable ASCII, so the text has no linguistic meaning. The stream ends with `data: [DONE]`.

| HTTP status | What happened |
| --- | --- |
| `401` | The key is missing or invalid. |
| `422` | The input is invalid, or the request cannot fit the tenant's token capacity or the engine's block pool. |
| `429` | The tenant has used its current request or token allowance. The `Retry-After` header gives the delay in seconds. |
| `503` | The engine is unavailable, the waiting queue is full, or the optional first-token backlog guard is active. |

### Optional first-token admission control

Uncomment `max_pending_ms: 500` in [tenants.yaml](gateway/tenants.yaml) and restart the gateway to try it. Omit the field to keep the default behavior. The value must be a positive integer in milliseconds.

If any admitted request has waited at least that long for its first token at the gateway, new authenticated requests receive HTTP 503 with `Retry-After: 1` before spending tenant budget. The gateway checks again on each arrival. Existing streams continue. The hard queue limit takes precedence. Count these rejections with `sum(tinyserve_rejections_total{reason="first_token_backlog"})` in Prometheus.

By default this signal is shared. One slow prompt can temporarily block other tenants. Requests admitted during a burst can exceed the threshold, and the retry delay is advisory.

### Tenant fairness

Set `tenant_fairness: true` in [tenants.yaml](gateway/tenants.yaml) and restart the gateway after rebuilding the native module. The default is `false`. Direct Python callers can use `Engine(tenant_fairness=True)`.

* **Scheduling.** The highest priority still wins. Within that class the oldest waiter goes first, then the scheduler rotates through waiting tenant names in sorted order, taking the front request of each tenant. It resets the rotation when the class drains. A lone tenant can fill every slot. Each selection scans the highest priority waiting class.
* **Admission.** If `max_pending_ms` is set, the gateway checks only requests from the authenticated tenant, including its other API keys. The hard queue limit remains global.
* **Limits.** Rotation shares admission turns. A long sequence keeps its slot until it finishes or is preempted under memory pressure. Tenants can still compete for KV memory, and higher priorities can starve lower ones. Dashboard queue positions show storage order, which can differ from the next admission order.

## Benchmark summary

### HTTP streaming on localhost

At **6 offered requests/s**, all 132 streams finished and p95 time to first token was **407 ms**. At **12 requests/s**, 46 of 282 requests returned HTTP 503 and successful streams took **9.34 s** at p95 to deliver their first token. Increasing the load to 30 requests/s added just four completions over the same 24-second arrival window plus drain.

These are client wall-clock measurements through FastAPI and the C++ simulator on one Windows laptop-class CPU. The model emits synthetic tokens. See [latency, memory, rejection counts and reproduction steps](docs/benchmarks.md#http-streaming).

### Scheduler replay in simulated time

At 10 requests per second with Poisson arrivals and continuous batching, prefix caching reduced mean p95 time to first token (TTFT) by **52%**. The paired reduction was **831.9 ± 176.9 ms**. Each configuration used the same three traces, with a 75% chance of sharing the first 128 prompt bytes.

| Batching | Prefix cache | p95 TTFT (ms) | Output tokens/s |
| --- | --- | ---: | ---: |
| Continuous | Off | 1,596.8 ± 360.5 | 769.0 ± 8.5 |
| Continuous | On | 764.9 ± 355.0 | 777.8 ± 2.4 |
| Static | Off | 1,733.6 ± 341.6 | 769.0 ± 8.5 |
| Static | On | 905.6 ± 344.5 | 777.8 ± 2.4 |

The table reports means ± sample standard deviations across seeds 17, 29 and 43. The [benchmark](scripts/benchmark.py) replays the C++ scheduler in **simulated time**, excluding HTTP and gateway costs. Decode cost scales linearly with batch size, so both policies can deliver the same throughput while clients see different first-token delays.

At 16 requests/s in bursts, mean p95 TTFT still reached 14.7 seconds with continuous batching and caching. See the [full results and reproduction commands](docs/benchmarks.md) for all 72 runs. Use the [HTTP load generator](scripts/loadgen.py) to measure the running gateway in wall-clock time.

## Design decisions and tradeoffs

- **Recompute on preemption.** Under memory pressure the scheduler first tries to evict idle prefixes. If that fails, it releases the youngest sequence in the lowest priority class and puts it at the front of that class. Replaying its prompt and generated history costs extra work but avoids a second storage tier and swap transfers.
- **16 tokens per block.** The default pool has 256 blocks. A private tail can waste up to 15 slots. Smaller blocks reduce that waste and allow shorter prefix matches, while larger blocks reduce table entries and hash lookups.
- **Rate limits and admission control.** A tenant reserves one request and the prompt plus maximum output tokens up front. A depleted bucket returns HTTP 429 with `Retry-After`. The shared queue guard runs first and returns HTTP 503 at 64 waiting requests by default, preserving the tenant's budget.
- **Evict only idle prefixes.** The least recently used eligible block has zero sequence references. Its total reference count is still one because the cache owns it. Dropping that last reference frees the block. Skipping pinned entries protects active sequences at the cost of scanning past them.

## Invariants and how they're tested

| Invariant | Evidence |
| --- | --- |
| References equal sequence table entries plus cache ownership. Free and used blocks partition the pool. | [Block tests](tests/block_manager_test.cpp) reconstruct ownership after each of 10,000 seeded operations. [Cache tests](tests/preemption_test.cpp) check shared blocks, idle eviction and pinned entries. |
| Every submitted ID gets exactly one finish, cancellation or rejection. | [Engine stress test](tests/test_engine.py) tracks 160 requests across eight producers and checks terminal events and token counts. |
| Preemption preserves every token and its position. | [Recompute test](tests/preemption_test.cpp) compares output under memory pressure against an uninterrupted run. |
| Shutdown joins the worker and releases active requests. | [Shutdown test](tests/test_engine.py) calls shutdown from four threads, drains terminal events and checks that polling returns and new submissions fail. [UI tests](tests/test_ui.py) cover demo cleanup. |

## Build and test on Linux

Use Python 3.12 with development headers and venv support, CMake 3.20+, a C++17 compiler and Make. The first test build fetches GoogleTest. Run from the repository root.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON \
  -DPython_EXECUTABLE="$(command -v python)" -Dpybind11_DIR="$(python -m pybind11 --cmakedir)"
cmake --build build --parallel 2
ctest --test-dir build --output-on-failure
PYTHONPATH=build python -m pytest -q tests
```

To start the gateway with demo traffic, run `sh scripts/demo.sh` with port 8000 free. For an idle server, run `PYTHONPATH=build python -m uvicorn gateway.app:create_app --factory`. Set `TINYSERVE_CONFIG` to a YAML file to override the development tenants. The demo requires at least one built-in development key.

[CI](.github/workflows/ci.yml) runs CTest and pytest in Release and with `-DTINYSERVE_ASAN_UBSAN=ON`. The Release job also starts Docker Compose, fetches the console and provisioned Grafana dashboard, and checks that Prometheus reports the gateway as up. Use `-DTINYSERVE_TSAN=ON` in a separate build directory for ThreadSanitizer.

## Limitations

The simulated model uses a linear cost per input token and decoded sequence. It cannot predict real GPU throughput or model quality. One process owns one engine on one node. Queues, tenant budgets and KV blocks live in memory. Preemption supports recomputation only.

## Future work

Measure how block size changes cache reuse and tail waste on the same traces. Compare recomputation with a simulated swap policy at different transfer costs. Track wait times by priority to detect starvation under sustained load.
