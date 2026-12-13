import math
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field


class Tenant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    api_keys: list[str] = Field(min_length=1)
    requests_per_second: float = Field(gt=0)
    tokens_per_minute: int = Field(gt=0)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    max_queue: int = Field(gt=0)
    max_pending_ms: int | None = Field(default=None, gt=0)
    tenant_fairness: bool = False
    tenants: dict[str, Tenant] = Field(min_length=1)


class Budget:
    """Both buckets refill together. A failed check never debits either one."""

    def __init__(self, tenant, clock):
        self.clock = clock
        self.updated = clock()
        self.rps = tenant.requests_per_second
        self.tpm = tenant.tokens_per_minute
        self.requests = max(1.0, self.rps)
        self.tokens = float(self.tpm)

    def reserve(self, cost):
        now = self.clock()
        elapsed = now - self.updated
        self.updated = now
        self.requests = min(max(1.0, self.rps), self.requests + elapsed * self.rps)
        self.tokens = min(self.tpm, self.tokens + elapsed * self.tpm / 60)
        request_wait = (1 - self.requests) / self.rps
        token_wait = (cost - self.tokens) * 60 / self.tpm
        if max(request_wait, token_wait) > 0:
            reason = "requests_per_second" if request_wait >= token_wait else "tokens_per_minute"
            return reason, math.ceil(max(request_wait, token_wait))
        self.requests -= 1
        self.tokens -= cost
        return None


def load_config(path, clock):
    config = Config.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
    keys, budgets = {}, {}
    for name, tenant in config.tenants.items():
        if not name.strip():
            raise ValueError("tenant name must not be blank")
        budgets[name] = Budget(tenant, clock)
        for key in tenant.api_keys:
            if not key.strip() or key != key.strip() or key in keys:
                raise ValueError("API keys must be nonblank, trimmed and unique")
            keys[key] = name
    return config, keys, budgets
