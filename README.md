# tinyserve

tinyserve is a single-node LLM inference **simulator** for studying how scheduling and cache decisions affect request latency. A C++17 engine generates deterministic tokens, a Python gateway streams them, and a live dashboard shows which requests own memory and which are waiting. Run the same workload with different batching policies to see where time goes. The model uses no weights or GPU.

## Quickstart

With Git and Docker Compose v2 installed, run these commands in PowerShell or a Linux shell.

```sh
git clone https://github.com/ahmedforge/tinyserve.git
cd tinyserve
docker compose up --build --wait
```

Open the [live dashboard](http://127.0.0.1:8000/ui) and click **Start demo**. The default key is `local-alpha`. Raise the arrival rate and watch the queue, then switch from **Continuous** to **Static**. In static mode, an empty lane waits for the rest of its batch to finish. Click **Stop demo** to let the queue drain.

| Local service | What to check |
| --- | --- |
| [Gateway readiness](http://127.0.0.1:8000/health/ready) | The gateway is accepting work. |
| [Prometheus targets](http://127.0.0.1:9090/targets) | Prometheus scrapes [engine metrics](http://127.0.0.1:8000/metrics) every five seconds. |
| [Grafana dashboard](http://127.0.0.1:3000/d/tinyserve-inference/tinyserve) | View latency, cache use and rejections after a few scrapes. |

Compose binds all three services to loopback. The [development keys](gateway/tenants.yaml) are public and Grafana allows anonymous viewing. Keep this setup local. Run `docker compose down` from the repository root to stop the stack.

## Architecture

```text
Client -- POST /v1/completions --> FastAPI gateway (one process)
   ^                              | API key -> tenant, queue and rate checks
   | JSON or SSE                  | submit / cancel
   +---------- event dispatch <---+--- pybind11 (tinyserve_core)
                                  |
                                  v
                           C++ engine thread
                           +-- priority scheduler
                           +-- paged KV blocks and shared prefixes
                           +-- simulated prefill and decode

Browser  <-- /ui/stream (SSE, 5 Hz) -- gateway <-- engine snapshots
Grafana  --> Prometheus -----------------------> gateway /metrics
```

The engine takes work from a thread-safe queue. Each step admits requests, processes prompt tokens or decodes output, and releases finished sequences. The gateway routes events by request ID. A client disconnect cancels the request, even while it waits for its first token.

### Stream a request

Run this example in a POSIX shell. Set `stream` to `false` for a single JSON response with token counts.

```sh
curl -N http://127.0.0.1:8000/v1/completions \
  -H 'Content-Type: application/json' -H 'X-API-Key: local-alpha' \
  -d '{"prompt":"same prefix here","max_tokens":12,"seed":17,"stream":true}'
```

Each UTF-8 input byte counts as one simulated token. Output IDs map to printable ASCII, so the text has no linguistic meaning. The stream ends with `data: [DONE]`.

## Screenshots and GIF

Recording placeholder for the KV block map and batch lanes under bursty load. To capture it after a local build, run `sh scripts/demo.sh` with port 8000 free and open `/ui`. The script starts the gateway and seeded demo. Press Ctrl+C to stop it.

## Benchmark summary

At 10 Poisson requests per second with continuous batching, prefix caching saved **831.9 ± 176.9 ms** of p95 time to first token (TTFT) in paired runs. Each configuration used the same three traces, with a 75% chance of sharing the first 128 prompt bytes.

| Batching | Prefix cache | p95 TTFT (ms) | Output tokens/s |
| --- | --- | ---: | ---: |
| Continuous | Off | 1,596.8 ± 360.5 | 769.0 ± 8.5 |
| Continuous | On | 764.9 ± 355.0 | 777.8 ± 2.4 |
| Static | On | 905.6 ± 344.5 | 777.8 ± 2.4 |

Values are means ± sample standard deviations across seeds 17, 29 and 43. These are **simulated, virtual-time** scheduler results. They exclude HTTP and gateway costs. At 16 requests/s in bursts, p95 TTFT still reached 14.7 seconds with continuous batching and caching. See the [full sweep and reproduction commands](docs/benchmarks.md) for all 72 runs and the separate HTTP load generator.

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

For an idle server, run `PYTHONPATH=build python -m uvicorn gateway.app:create_app --factory`. Set `TINYSERVE_CONFIG` to a YAML file to override the development tenants. The demo requires at least one built-in development key.

[CI](.github/workflows/ci.yml) caches pip downloads and compiler output. It runs CTest and pytest in Release and with `-DTINYSERVE_ASAN_UBSAN=ON`. Use `-DTINYSERVE_TSAN=ON` in a separate build directory for ThreadSanitizer.

## Limitations

The simulated model uses a linear cost per input token and decoded sequence. It cannot predict real GPU throughput or model quality. One process owns one engine on one node. Queues, tenant budgets and KV blocks live in memory. Preemption supports recomputation only.

## Future work

Measure how block size changes cache reuse and tail waste on the same traces. Compare recomputation with a simulated swap policy at different transfer costs. Track wait times by priority to detect starvation under sustained load.
