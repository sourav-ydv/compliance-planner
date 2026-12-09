import threading

import pytest

from app.budget import RESERVE_MARGIN, BudgetExceeded, BudgetLedger, read_usd, request_cap
from app.config import ConfigError


def test_read_usd(monkeypatch):
    monkeypatch.delenv("TOTAL_BUDGET_USD", raising=False)
    assert read_usd("TOTAL_BUDGET_USD") is None
    monkeypatch.setenv("TOTAL_BUDGET_USD", "2.5")
    assert read_usd("TOTAL_BUDGET_USD") == 2.5
    for bad in ("abc", "0", "-1"):
        monkeypatch.setenv("TOTAL_BUDGET_USD", bad)
        with pytest.raises(ConfigError):
            read_usd("TOTAL_BUDGET_USD")


def test_request_cap_takes_the_smaller_cap(monkeypatch):
    monkeypatch.delenv("PER_REQUEST_CAP_USD", raising=False)
    assert request_cap() is None
    assert request_cap(0.5) == 0.5
    monkeypatch.setenv("PER_REQUEST_CAP_USD", "0.1")
    assert request_cap() == 0.1
    assert request_cap(0.5) == 0.1
    assert request_cap(0.01) == 0.01


def test_no_total_means_no_limit():
    ledger = BudgetLedger()
    reserved = ledger.reserve(1000)
    ledger.settle(reserved, 900)
    assert ledger.stats()["spent_usd"] == 900


def test_reserve_settle_and_release():
    ledger = BudgetLedger(1.0)
    reserved = ledger.reserve(0.2)
    assert reserved == pytest.approx(0.2 * RESERVE_MARGIN)
    assert ledger.stats()["reserved_usd"] == pytest.approx(0.25)
    ledger.settle(reserved, 0.1)
    other = ledger.reserve(0.2)
    ledger.release(other)
    stats = ledger.stats()
    assert stats["spent_usd"] == pytest.approx(0.1) and stats["reserved_usd"] == 0 and stats["calls"] == 1


def test_refuses_when_the_worst_case_does_not_fit():
    ledger = BudgetLedger(0.3)
    ledger.settle(ledger.reserve(0.1), 0.2)
    with pytest.raises(BudgetExceeded, match="TOTAL_BUDGET_USD"):
        ledger.reserve(0.1)
    assert ledger.stats()["refused"] == 1


def test_waits_for_calls_in_flight_before_deciding():
    ledger = BudgetLedger(1.0)
    first = ledger.reserve(0.6)
    result = []

    def second():
        try:
            result.append(ledger.reserve(0.6))
        except BudgetExceeded:
            result.append("refused")

    t = threading.Thread(target=second)
    t.start()
    t.join(0.2)
    assert t.is_alive()
    ledger.settle(first, 0.1)
    t.join(2)
    assert result == [pytest.approx(0.75)]


def test_spend_never_goes_over_under_threads():
    ledger = BudgetLedger(0.05)
    outcome = {"ok": 0, "refused": 0}
    lock = threading.Lock()

    def work():
        for _ in range(10):
            try:
                reserved = ledger.reserve(0.001)
            except BudgetExceeded:
                with lock:
                    outcome["refused"] += 1
                return
            ledger.settle(reserved, 0.001)
            with lock:
                outcome["ok"] += 1

    threads = [threading.Thread(target=work) for _ in range(25)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stats = ledger.stats()
    assert stats["spent_usd"] <= 0.05
    assert stats["spent_usd"] == pytest.approx(outcome["ok"] * 0.001)
    assert outcome["refused"] > 0 and stats["reserved_usd"] == 0
