from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily


class EngineCollector:
    """Read one coherent set of engine counters and gauges per scrape."""

    def __init__(self, engine):
        self.engine = engine

    def collect(self):
        stats = self.engine.stats()
        hits = stats["prefix_hit_blocks"]
        lookups = hits + stats["prefix_miss_blocks"]
        total = stats["total_blocks"]
        yield GaugeMetricFamily("tinyserve_queue_depth", "Requests awaiting admission to a batch.",
                                value=stats["waiting"])
        yield GaugeMetricFamily("tinyserve_running_batch_size", "Sequences in the active batch.",
                                value=stats["running"])
        yield GaugeMetricFamily("tinyserve_kv_block_utilization_ratio",
                                "Fraction of KV blocks in use, including cached blocks.",
                                value=stats["used_blocks"] / total if total else 0)
        yield GaugeMetricFamily("tinyserve_prefix_hit_ratio", "Fraction of prefix lookups that hit.",
                                value=hits / lookups if lookups else 0)
        yield CounterMetricFamily("tinyserve_preemptions", "Running sequences preempted.",
                                  value=stats["preemptions"])


class Metrics:
    def __init__(self, engine, clock):
        self.clock = clock
        self.on_reject = None
        self.registry = CollectorRegistry()
        self.registry.register(EngineCollector(engine))
        buckets = (.0001, .00025, .0005, .001, .0025, .005, .01, .025, .05, .1,
                   .25, .5, 1, 2.5, 5, 10, 30, 60)
        self.ttft = Histogram("tinyserve_ttft_seconds", "Admission to first token at the gateway.",
                              buckets=buckets, registry=self.registry)
        self.inter_token = Histogram("tinyserve_inter_token_seconds",
                                     "Time between consecutive tokens of one request.",
                                     buckets=buckets, registry=self.registry)
        self.e2e = Histogram("tinyserve_e2e_seconds", "Admission to successful response delivery.",
                             buckets=buckets, registry=self.registry)
        self.rejections = Counter("tinyserve_rejections", "Rejected completion requests.",
                                  ("tenant", "reason"), registry=self.registry)

    def reject(self, tenant, reason):
        self.rejections.labels(tenant or "unauthenticated", reason).inc()
        if self.on_reject:
            self.on_reject(tenant, reason)

    def render(self):
        return generate_latest(self.registry)


class RequestTiming:
    def __init__(self, metrics, tenant=None):
        self.metrics = metrics
        self.tenant = tenant
        self.start = metrics.clock()
        self.previous = None

    def token(self):
        now = self.metrics.clock()
        first = self.previous is None
        if self.previous is None:
            self.metrics.ttft.observe(now - self.start)
        else:
            self.metrics.inter_token.observe(now - self.previous)
        self.previous = now
        return now, now - self.start if first else None

    def complete(self):
        self.metrics.e2e.observe(self.metrics.clock() - self.start)
