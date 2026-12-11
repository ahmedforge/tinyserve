import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
import yaml
from prometheus_client.parser import text_string_to_metric_families

from gateway.app import create_app
from gateway.metrics import Metrics, RequestTiming
from tinyserve_core import Engine


def samples(text):
    return {(s.name, tuple(sorted(s.labels.items()))): s.value
            for family in text_string_to_metric_families(text) for s in family.samples}


def value(data, name, **labels):
    return data["tinyserve_" + name, tuple(sorted(labels.items()))]


@asynccontextmanager
async def client_for(app):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            yield client


def test_overlapping_requests_keep_independent_timings():
    now = [0.0]
    engine = Engine(real_time=False)
    try:
        metrics = Metrics(engine, lambda: now[0])
        first = RequestTiming(metrics)
        now[0] = .125
        second = RequestTiming(metrics)
        first.token()
        now[0] = .25
        second.token()
        second.complete()
        now[0] = .5
        first.token()
        now[0] = .75
        first.complete()
        data = samples(metrics.render().decode())
        assert value(data, "ttft_seconds_sum") == .25
        assert value(data, "inter_token_seconds_sum") == .375
        assert value(data, "inter_token_seconds_count") == 1
        assert value(data, "e2e_seconds_sum") == .875
    finally:
        engine.shutdown()


@pytest.mark.asyncio
async def test_json_and_sse_histograms_and_cache_usage():
    app = create_app(engine_factory=lambda: Engine(real_time=False, total_blocks=8, block_size=4))
    async with client_for(app) as client:
        cold = samples((await client.get("/metrics")).text)
        assert value(cold, "prefix_hit_ratio") == 0
        for stream in [False, True]:
            response = await client.post("/v1/completions", headers={"X-API-Key": "local-alpha"},
                                         json={"prompt": "abcd", "max_tokens": 3, "stream": stream})
            assert response.status_code == 200
        scrape = await client.get("/metrics")
        assert scrape.status_code == 200
        assert scrape.headers["content-type"].startswith("text/plain")
        data = samples(scrape.text)
        for metric, count in [("ttft", 2), ("inter_token", 4), ("e2e", 2)]:
            assert value(data, f"{metric}_seconds_count") == count
            assert value(data, f"{metric}_seconds_bucket", le="+Inf") == count
        assert value(data, "prefix_hit_ratio") == .5
        assert value(data, "kv_block_utilization_ratio") == .125
        assert value(data, "queue_depth") == value(data, "running_batch_size") == 0
    async with client_for(app) as client:
        assert value(samples((await client.get("/metrics")).text), "ttft_seconds_count") == 0


def test_one_engine_read_per_scrape_and_no_counter_double_count():
    class EngineStats:
        calls = 0

        def stats(self):
            self.calls += 1
            return dict(waiting=11, running=3, used_blocks=6, total_blocks=8,
                        prefix_hit_blocks=3, prefix_miss_blocks=1, preemptions=7)

    engine = EngineStats()
    metrics = Metrics(engine, lambda: 0)
    for i in range(2):
        data = samples(metrics.render().decode())
        assert engine.calls == i + 1
        assert value(data, "preemptions_total") == 7
        assert value(data, "queue_depth") == 11
        assert value(data, "running_batch_size") == 3
        assert value(data, "kv_block_utilization_ratio") == .75
        assert value(data, "prefix_hit_ratio") == .75


@pytest.mark.asyncio
async def test_rejection_labels_are_bounded_and_do_not_leak_keys(tmp_path):
    config = tmp_path / "limits.yml"
    config.write_text("""
max_queue: 1
tenants:
  alpha: {api_keys: [private-key], requests_per_second: 1, tokens_per_minute: 30}
  beta: {api_keys: [second-key], requests_per_second: 3, tokens_per_minute: 10}
""")
    app = create_app(config, clock=lambda: 0, engine_factory=lambda: Engine(
        total_blocks=1, block_size=8, real_time=False))
    async with client_for(app) as client:
        async def post(key, count, status):
            response = await client.post("/v1/completions", headers={"X-API-Key": key},
                                         json={"prompt": "test", "max_tokens": count})
            assert response.status_code == status

        await post("untrusted-identifier", 1, 401)
        await post("private-key", 0, 422)
        await post("private-key", 32, 422)
        await post("private-key", 6, 422)
        await post("private-key", 1, 429)
        await post("second-key", 2, 200)
        await post("second-key", 1, 429)
        scrape = (await client.get("/metrics")).text
        assert all(secret not in scrape for secret in ["untrusted-identifier", "private-key", "second-key"])
        data = samples(scrape)
        expected = [("unauthenticated", "invalid_api_key"), ("alpha", "invalid_request"),
                    ("alpha", "token_capacity"), ("alpha", "engine_capacity"),
                    ("alpha", "requests_per_second"), ("beta", "tokens_per_minute")]
        for tenant, reason in expected:
            assert value(data, "rejections_total", tenant=tenant, reason=reason) == 1
        assert value(data, "e2e_seconds_count") == value(data, "ttft_seconds_count") == 1


@pytest.mark.asyncio
async def test_queue_rejection_is_distinct_from_tenant_limits():
    class Busy(Engine):
        def stats(self):
            return {**super().stats(), "waiting": 64}

    async with client_for(create_app(engine_factory=Busy)) as client:
        response = await client.post("/v1/completions", headers={"X-API-Key": "local-beta"},
                                     json={"prompt": "queue"})
        assert response.status_code == 503
        data = samples((await client.get("/metrics")).text)
        assert value(data, "queue_depth") == 64
        assert value(data, "rejections_total", tenant="beta", reason="queue_full") == 1
        assert value(data, "ttft_seconds_count") == value(data, "e2e_seconds_count") == 0


@pytest.mark.asyncio
async def test_provisioned_queries_use_exported_metrics():
    root = Path(__file__).resolve().parents[1] / "monitoring"
    job, = yaml.safe_load((root / "prometheus.yml").read_text())["scrape_configs"]
    grafana = root / "grafana"
    provisioning = grafana / "provisioning"
    source, = yaml.safe_load((provisioning / "datasources/prometheus.yml").read_text())["datasources"]
    provider, = yaml.safe_load((provisioning / "dashboards/tinyserve.yml").read_text())["providers"]
    assert provider["options"]["path"] == "/var/lib/grafana/dashboards"
    assert source["url"] == "http://prometheus:9090"
    assert job["static_configs"][0]["targets"] == ["tinyserve:8000"]
    dashboard = json.loads((grafana / "dashboards/tinyserve.json").read_text(encoding="utf-8"))
    async with client_for(create_app()) as client:
        await client.post("/v1/completions", json={"prompt": "unauthenticated"})
        exported = samples((await client.get(job["metrics_path"])).text)
    names = {name for name, _ in exported}
    for panel in dashboard["panels"]:
        assert panel["datasource"]["uid"] == source["uid"]
        for target in panel["targets"]:
            assert f'job="{job["job_name"]}"' in target["expr"]
            referenced = set(re.findall(r"tinyserve_\w+", target["expr"]))
            assert referenced and referenced <= names
