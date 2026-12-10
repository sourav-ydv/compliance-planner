import pytest

from app.pipeline import Resources
from scripts.load_test import (BIG_PRICE, FLAKY_FAULTS, SMALL_PRICE, budget_run, fallback_run, mock_model, mock_reply,
                               normal_run)
from tests.mock_llm import MockLLM

WINDOW_S = 1.0


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


@pytest.fixture(scope="module")
def servers():
    with MockLLM(reply=mock_reply()) as big, MockLLM(reply=mock_reply()) as small, \
            MockLLM(fault_cycle=FLAKY_FAULTS) as flaky:
        yield big, small, flaky


@pytest.fixture(scope="module")
def models(servers):
    big, small, flaky = servers
    return (mock_model("big", big, BIG_PRICE, rpm=10, tpm=40000),
            mock_model("small", small, SMALL_PRICE, rpm=20, tpm=None),
            mock_model("flaky", flaky, BIG_PRICE, rpm=600, tpm=None, timeout_s=1.0, fallback="big"))


@pytest.fixture(scope="module")
def first(models, resources):
    big, small, _ = models
    return normal_run(big, small, resources, WINDOW_S)


def test_all_25_answered_within_limits(first):
    assert first["answered"] == 25
    for model_id, s in first["models"].items():
        assert s["peak_requests_per_minute"] <= s["limit_requests_per_minute"], model_id
        if s["limit_tokens_per_minute"]:
            assert s["peak_tokens_per_minute"] <= s["limit_tokens_per_minute"], model_id
    assert first["models"]["big"]["waited_s"] > 0


def test_ledger_total_matches_request_costs(first):
    assert first["ledger"]["calls"] == 100
    assert first["ledger"]["spent_usd"] == pytest.approx(first["request_costs"], abs=1e-6)


def test_tight_budget_is_never_passed(first, models, resources):
    big, small, _ = models
    total = round(first["ledger"]["spent_usd"] * 0.4, 6)
    result = budget_run(big, small, resources, WINDOW_S, total)
    assert result["ledger"]["spent_usd"] <= total
    assert 0 < result["answered"] < 25
    assert result["errors"] == {"budget_exceeded": 25 - result["answered"]}
    assert result["ledger"]["spent_usd"] == pytest.approx(result["request_costs"], abs=1e-6)


def test_fallback_answers_when_a_model_keeps_failing(models, resources):
    big, small, flaky = models
    result = fallback_run(flaky, big, small, resources, WINDOW_S)
    assert result["answered"] == 25 and result["fallbacks"] == 25
