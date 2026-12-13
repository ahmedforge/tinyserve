# tinyserve scheduler benchmarks

**The model is simulated.** These runs measure the C++ scheduler in virtual time. HTTP, gateway limits, network delays and host execution time are excluded.

With continuous batching at 10 Poisson requests/s, enabling prefix caching saved **831.9 +/- 176.9 ms** of p95 first-token latency in paired comparisons. At 16 requests/s in bursts, the queue still grew even with caching. Mean p95 time to first token reached **14,719.5 +/- 1,017.4 ms**.

Each value is the mean +/- sample standard deviation across seeds 17, 29 and 43. Each bar shows the mean, scaled to the longest bar in its chart. The second column indicates whether prefix caching is enabled.

## First-token delay and throughput

Poisson arrivals at 10 req/s · p95 time to first token (ms), lower is better

```text
continuous  off  #############################     1,596.8 +/- 360.5
continuous  on   ##############                    764.9 +/- 355.0
static      off  ################################  1,733.6 +/- 341.6
static      on   #################                 905.6 +/- 344.5
```

Bursts at 16 req/s · output tokens/s, higher is better

```text
continuous  off  #############################     836.2 +/- 4.3
continuous  on   ################################  933.8 +/- 9.0
static      off  #############################     836.2 +/- 4.3
static      on   ################################  933.8 +/- 9.0
```

## Poisson arrivals

| Offered req/s | Batching | Cache | Output tokens/s | p95 TTFT (ms) | p95 end-to-end (ms) | Prefix hits (%) |
| ---: | :--- | :--- | ---: | ---: | ---: | ---: |
| 4 | continuous | off | 303.8 +/- 11.8 | 29.8 +/- 0.0 | 334.0 +/- 55.1 | n/a |
| 4 | continuous | on | 303.8 +/- 11.8 | 18.0 +/- 0.1 | 279.2 +/- 36.8 | 67.9 +/- 3.4 |
| 4 | static | off | 303.8 +/- 11.8 | 125.7 +/- 20.3 | 257.1 +/- 29.7 | n/a |
| 4 | static | on | 303.8 +/- 11.8 | 102.1 +/- 14.7 | 224.9 +/- 32.6 | 67.9 +/- 3.4 |
| 10 | continuous | off | 769.0 +/- 8.5 | 1,596.8 +/- 360.5 | 2,362.2 +/- 294.1 | n/a |
| 10 | continuous | on | 777.8 +/- 2.4 | 764.9 +/- 355.0 | 1,483.3 +/- 358.8 | 67.3 +/- 1.2 |
| 10 | static | off | 769.0 +/- 8.5 | 1,733.6 +/- 341.6 | 2,177.7 +/- 351.7 | n/a |
| 10 | static | on | 777.8 +/- 2.4 | 905.6 +/- 344.5 | 1,345.0 +/- 385.5 | 67.3 +/- 1.2 |
| 16 | continuous | off | 838.9 +/- 2.6 | 26,415.3 +/- 631.6 | 27,130.4 +/- 596.0 | n/a |
| 16 | continuous | on | 939.1 +/- 4.0 | 17,510.4 +/- 624.0 | 18,192.3 +/- 565.8 | 67.0 +/- 1.8 |
| 16 | static | off | 838.9 +/- 2.6 | 26,500.4 +/- 555.7 | 26,959.1 +/- 546.1 | n/a |
| 16 | static | on | 939.1 +/- 4.0 | 17,585.1 +/- 645.8 | 18,069.8 +/- 633.0 | 67.0 +/- 1.8 |

## Four-request bursts

| Offered req/s | Batching | Cache | Output tokens/s | p95 TTFT (ms) | p95 end-to-end (ms) | Prefix hits (%) |
| ---: | :--- | :--- | ---: | ---: | ---: | ---: |
| 4 | continuous | off | 276.7 +/- 40.5 | 237.0 +/- 121.4 | 1,021.2 +/- 143.7 | n/a |
| 4 | continuous | on | 276.8 +/- 40.5 | 135.7 +/- 150.9 | 834.9 +/- 125.1 | 67.6 +/- 4.4 |
| 4 | static | off | 276.7 +/- 40.5 | 445.5 +/- 61.3 | 790.5 +/- 118.2 | n/a |
| 4 | static | on | 276.8 +/- 40.5 | 341.4 +/- 67.4 | 662.8 +/- 90.3 | 67.6 +/- 4.4 |
| 10 | continuous | off | 702.4 +/- 29.8 | 2,113.9 +/- 352.5 | 2,897.5 +/- 299.9 | n/a |
| 10 | continuous | on | 710.0 +/- 34.4 | 1,426.8 +/- 430.2 | 2,078.0 +/- 411.3 | 67.1 +/- 0.9 |
| 10 | static | off | 702.4 +/- 29.8 | 2,178.4 +/- 400.3 | 2,717.6 +/- 305.3 | n/a |
| 10 | static | on | 710.0 +/- 34.4 | 1,523.2 +/- 408.8 | 1,937.8 +/- 371.0 | 67.1 +/- 0.9 |
| 16 | continuous | off | 836.2 +/- 4.3 | 23,220.9 +/- 1,543.4 | 23,859.3 +/- 1,534.4 | n/a |
| 16 | continuous | on | 933.8 +/- 9.0 | 14,719.5 +/- 1,017.4 | 15,318.7 +/- 1,010.9 | 66.9 +/- 2.1 |
| 16 | static | off | 836.2 +/- 4.3 | 23,190.1 +/- 1,474.6 | 23,718.4 +/- 1,510.6 | n/a |
| 16 | static | on | 933.8 +/- 9.0 | 14,728.0 +/- 961.2 | 15,243.0 +/- 986.0 | 66.9 +/- 2.1 |

## How to read the results

- TTFT runs from scheduled arrival to the end of the first step emitting a token. End-to-end latency runs to the last such step. Each run uses nearest-rank p95 before averaging.
- Arrivals span 60 seconds. All queued work drains. Throughput divides completed output tokens by the longer of 60 seconds and time to final completion. An overloaded run can accumulate seconds of delay.
- The simulator charges 100 microseconds per uncached input token and 1 millisecond per decoded sequence per step. Batching changes when requests join and finish. Its cost scales linearly with batch size, so similar throughput can coexist with different tail latencies.
- Each configuration starts cold with 256 blocks of 16 tokens, 8 slots and a 512-token step budget. Hit percentage counts reused full prompt blocks divided by all full-block lookups. Disabled caches perform no lookups.

## Reproduce

Run from the repository root with Python 3.12 and the dependencies in `requirements.txt` installed.

```sh
cmake -S . -B build -DBUILD_TESTING=ON -Dpybind11_DIR="$(python -m pybind11 --cmakedir)"
cmake --build build --target tinyserve_bench
PYTHONPATH=build python scripts/benchmark.py --json build/runs.json
```

Each of 18 seeded traces is reused for all four configurations. Tenants rotate through alpha, beta and gamma at equal priority. The Poisson process schedules individual requests. Bursts use a Poisson process at one quarter of the offered rate with four simultaneous requests per arrival.

Prompts have 144 ASCII bytes. Each has a 75% chance of starting with the same 128 bytes, followed by a unique 16-byte suffix. Output lengths are sampled uniformly from 32, 64 and 128 tokens.

## HTTP streaming

With the default 64-place waiting queue, doubling the offered rate from 6 to 12 requests/s increased streamed throughput by 31%, while p95 time to first token grew about 23-fold. At 30 requests/s the gateway rejected 502 of 742 requests (67.7%). The similar p95 values at 12 and 30 requests/s only describe streams that finished.

| Offered req/s | Sent | Finished | HTTP 429 | HTTP 503 | Peak in flight | Tokens/s | Peak server MiB |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 6 | 132 | 132 | 0 | 0 | 13 | 408.4 | 62.9 |
| 12 | 282 | 236 | 0 | 46 | 75 | 533.0 | 70.1 |
| 30 | 742 | 240 | 45 | 457 | 83 | 538.2 | 76.4 |

| Offered req/s | First token p50 / p95 / p99 (ms) | Completion p50 / p95 / p99 (ms) | Dispatch lag p95 (ms) | Window + drain (s) |
| ---: | ---: | ---: | ---: | ---: |
| 6 | 43 / 407 / 499 | 906 / 2,002 / 2,252 | 13.3 | 24.68 |
| 12 | 5,826 / 9,344 / 9,539 | 6,471 / 10,841 / 11,299 | 13.5 | 34.34 |
| 30 | 8,340 / 9,248 / 9,487 | 9,213 / 10,857 / 11,154 | 28.3 | 34.48 |

**Method.** One cold run per rate on Windows x64, AMD Ryzen AI 7 445, Python 3.12.10, Uvicorn 0.56.0, HTTPX 0.29.0, Release engine at `ee4d083`. The client and single server process shared the machine over loopback. Each run used the prompt mix above, a fresh server, default tenants and no dashboard traffic. This short, single-seed sample cannot establish sustained capacity or GPU performance.

The client measures from dispatch to first nonempty SSE token and to stream completion. Nearest-rank latency percentiles include only streams with the requested token count and `[DONE]`. Dispatch lag covers all scheduled requests. Peak in flight counts overlapping client requests, including those awaiting admission. Throughput divides observed tokens by the arrival window plus drain time. No streams were incomplete and no transport errors occurred.

HTTP 429 indicates tenant throttling. HTTP 503 can mean a full queue or an unavailable engine. The client cannot distinguish these causes. Peak memory is the Windows server process peak working set since startup, read after drain with `(Get-Process -Id <server-pid>).PeakWorkingSet64 / 1MB` in PowerShell.

### Reproduce the HTTP runs

After the [native build](../README.md#build-and-test-on-linux), start an idle gateway in one terminal with the default configuration. Wait for readiness and run the client in a second terminal from the repository root. Repeat with a fresh server for rates 12 and 30. The seed fixes arrivals and payloads, while wall-clock timings depend on the host.

```sh
PYTHONPATH=build python -m uvicorn gateway.app:create_app --factory --host 127.0.0.1 --port 18247 --no-access-log
```

```sh
rate=6
curl -fsS http://127.0.0.1:18247/health/ready &&
python scripts/loadgen.py --url http://127.0.0.1:18247 --pattern poisson --rate "$rate" --duration 24 --shared-ratio 0.75 --seed 17 --output "build/http-$rate.json"
```

Each file includes the trace settings, outcomes, elapsed time, throughput, a `summary` object and individual request measurements. Empty percentile populations produce JSON `null`.

## First-token admission control

At 12 offered requests/s, [enabling the guard](../README.md#optional-first-token-admission-control) brought p95 time to first token down **88%**, from 9.86 s to 1.21 s. It also cost **49 completions**. For an interactive workload, 168 of 282 requests finished with a first token within one second, up from 40. For a batch job where every request matters, the default completed more work.

| Offered req/s | Guard | Sent | Finished | Timely | 429 | 503 | p95 TTFT (ms) | Peak in flight | Tokens/s |
| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 6 | Off | 132 | 132 | 132 | 0 | 0 | 380 | 13 | 408.8 |
| 6 | 500 ms | 132 | 132 | 132 | 0 | 0 | 378 | 13 | 407.2 |
| 12 | Off | 282 | 235 | 40 | 0 | 47 | 9,865 | 75 | 526.7 |
| 12 | 500 ms | 282 | 186 | 168 | 0 | 96 | 1,206 | 20 | 534.8 |
| 30 | Off | 742 | 244 | 16 | 45 | 453 | 9,689 | 83 | 543.5 |
| 30 | 500 ms | 742 | 187 | 95 | 26 | 529 | 2,273 | 29 | 527.6 |

**Timely** counts finished requests with client TTFT at most 1,000 ms. This illustrative target includes failures as misses when divided by all arrivals. The p95 column covers finished streams only. Tokens/s includes drain time. At 12 requests/s the guarded run ended after 26.15 s versus 34.57 s by default, which explains how similar token rates can accompany fewer completions.

The 500 ms threshold is reactive. During a burst, new requests can enter until the oldest pending request crosses that threshold. At 30 requests/s, p95 still exceeded two seconds. Prometheus attributed every 503 in the guarded runs to `first_token_backlog` and every baseline 503 to `queue_full`. HTTP 429 responses came from tenant request limits.

**Reproduction.** Repeat the [HTTP procedure](#reproduce-the-http-runs) with a fresh process for each setting, first with the default config and then with `max_pending_ms: 500` uncommented. Use distinct output paths and capture `/metrics` after each drain. These are fresh baseline measurements, one pair per rate on the same Windows host, using seed 17, no retries and the same 24-second Poisson arrival windows. Host load and scheduling vary. The single seed and short runs limit generalization.

To compute the timely count from a load-generator JSON file:

```python
import json
from pathlib import Path

run = json.loads(Path("build/http-12.json").read_text(encoding="utf-8"))
print(sum(r["outcome"] == "finished" and r["ttft_ms"] <= 1000 for r in run["requests"]))
```

## Noisy neighbor experiment

How much does a short request wait behind another tenant's long generations? With the backlog guard off, [tenant rotation](../README.md#tenant-fairness) cut the quiet tenant's p95 time to first token from **18.96 s to 1.34 s**. Of its 32 requests, 16 finished with a first token within one second, up from two. The busy tenant paid a cost: its p95 rose from 18.97 s to 21.86 s.

| Run | Fairness | Guard | Quiet finished / 32 | Quiet timely / 32 | Quiet p50 / p95 TTFT (ms) | Busy finished / 144 | Busy p95 TTFT (ms) | Total time (s) |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| fifo | Off | Off | 22 | 2 | 10,741 / 18,965 | 100 | 18,970 | 36.30 |
| rotate | On | Off | 24 | 16 | 579 / 1,336 | 112 | 21,862 | 39.42 |
| global | Off | 500 ms shared | 10 | 4 | 1,458 / 2,162 | 53 | 1,978 | 19.34 |
| scoped | On | 500 ms per tenant | 18 | 12 | 142 / 2,039 | 52 | 2,203 | 19.50 |

The first pair isolates scheduling. The second pair changes both scheduling and guard scope. With the guard enabled the quiet tenant still had 14 rejections under rotation. A busy tenant can occupy all eight slots before a probe arrives. Rotation takes effect when a slot opens.

**Workload.** Each fresh local gateway took the same 16 seconds of equal-priority arrivals, followed by drain. Alpha sent nine requests/s for 192 tokens each. Beta sent two requests/s for 16 tokens each, starting at 250 ms. Both used 144-byte prompts with a common 128-byte prefix. The client never retried. The same Windows host and simulated model as the HTTP runs were used. These are single runs with small samples, especially for the quiet tenant. Compare timely counts as well as percentiles, which cover only finished streams. All other requests returned HTTP 503. Prometheus recorded queue saturation in the unguarded runs and first-token backlog in both guarded runs.

### Reproduce

Build the Python extension from the current sources. Copy `gateway/tenants.yaml` to `build/fifo.yaml`, `build/rotate.yaml`, `build/global.yaml` and `build/scoped.yaml`. Set `tenant_fairness: true` only in rotate and scoped. Uncomment `max_pending_ms: 500` only in global and scoped. Keep all other settings unchanged.

Run these commands from the repository root in separate terminals, using the same run name in each. Stop the gateway after each client run and repeat for the other three names.

```sh
run=fifo
TINYSERVE_CONFIG="build/$run.yaml" PYTHONPATH=build python -m uvicorn gateway.app:create_app --factory --host 127.0.0.1 --port 18247 --no-access-log
```

```sh
run=fifo
python -m scripts.noisy_neighbor --config "build/$run.yaml" --port 18247 --output "build/$run.json"
curl -fsS http://127.0.0.1:18247/metrics | grep '^tinyserve_rejections_total'
```

The client writes raw request timings and a `by_tenant` summary. The settings are read from the client-side copy of the YAML, so make sure the server uses that same file.
