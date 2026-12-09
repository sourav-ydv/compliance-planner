import time
from dataclasses import dataclass, field
from typing import Callable

from app.budget import BudgetLedger
from app.ratelimit import Limiters
from app.retry import MAX_ATTEMPTS


@dataclass
class Guard:
    limiters: Limiters | None = None
    ledger: BudgetLedger | None = None
    catalog: dict = field(default_factory=dict)
    attempts: int = 1
    sleep: Callable = time.sleep

    @classmethod
    def from_env(cls, catalog):
        return cls(Limiters(), BudgetLedger.from_env(), dict(catalog), MAX_ATTEMPTS)

    def limiter(self, cfg):
        return self.limiters.get(cfg) if self.limiters else None

    def fallback_for(self, cfg):
        return self.catalog.get(cfg.fallback) if cfg.fallback else None

    def stats(self):
        budget = self.ledger.stats() if self.ledger else {}
        return {"budget": budget, "models": self.limiters.stats() if self.limiters else {}}
