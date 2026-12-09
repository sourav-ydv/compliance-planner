import os
import threading

from app.config import ConfigError

RESERVE_MARGIN = 1.25


class BudgetExceeded(Exception):
    pass


def read_usd(name):
    value = os.environ.get(name, "").strip()
    if not value:
        return None
    try:
        amount = float(value)
    except ValueError:
        raise ConfigError(f"{name} must be a number in USD, got {value!r}") from None
    if amount <= 0:
        raise ConfigError(f"{name} must be above 0, got {value!r}")
    return amount


def request_cap(asked=None):
    env_cap = read_usd("PER_REQUEST_CAP_USD")
    caps = [c for c in (asked, env_cap) if c is not None]
    return min(caps) if caps else None


class BudgetLedger:
    def __init__(self, total_usd=None):
        self.total_usd = total_usd
        self.changed = threading.Condition()
        self.spent_usd = 0.0
        self.reserved_usd = 0.0
        self.calls = 0
        self.refused = 0

    @classmethod
    def from_env(cls):
        return cls(read_usd("TOTAL_BUDGET_USD"))

    def reserve(self, worst_usd):
        amount = worst_usd * RESERVE_MARGIN
        with self.changed:
            while self.total_usd is not None and self.spent_usd + self.reserved_usd + amount > self.total_usd:
                if self.spent_usd + amount > self.total_usd:
                    self.refused += 1
                    raise BudgetExceeded(f"total budget TOTAL_BUDGET_USD={self.total_usd} is used up: spent "
                                         f"{self.spent_usd:.6f} USD, the next call needs up to {amount:.6f} USD")
                self.changed.wait()
            self.reserved_usd += amount
        return amount

    def settle(self, reserved, cost_usd):
        with self.changed:
            self.reserved_usd -= reserved
            self.spent_usd += cost_usd
            self.calls += 1
            self.changed.notify_all()

    def release(self, reserved):
        with self.changed:
            self.reserved_usd -= reserved
            self.changed.notify_all()

    def stats(self):
        with self.changed:
            return {"total_budget_usd": self.total_usd, "spent_usd": round(self.spent_usd, 8),
                    "reserved_usd": round(max(0.0, self.reserved_usd), 8), "calls": self.calls,
                    "refused": self.refused}
