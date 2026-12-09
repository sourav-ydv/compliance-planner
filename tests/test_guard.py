import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.budget import BudgetLedger
from app.config import Limits
from app.guard import Guard
from app.llm import LLMServerError
from app.pipeline import BudgetExceeded, Resources, run_plan
from app.ratelimit import Limiters
from tests.mock_llm import MockLLM
from tests.plan_replies import GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, reply_with

GOOD_REPLY = reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED)


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def quick_guard(catalog=None, ledger=None, attempts=3):
    return Guard(Limiters(), ledger, catalog or {}, attempts, sleep=lambda s: None)


def test_retry_then_success_is_counted(mock_llm, make_cfg, resources):
    mock_llm.reply = GOOD_REPLY
    mock_llm.faults = [{"status": 500}, {"status": 429, "retry_after": 1}]
    result = run_plan(SCENARIO, make_cfg(), resources, steps="draft", guard=quick_guard())
    assert result.steps[0]["retries"] == 2 and result.steps[0]["status"] == "ok"
    assert len(mock_llm.requests) == 3


def test_fallback_model_answers_when_primary_keeps_failing(mock_llm, make_cfg, resources):
    mock_llm.reply = GOOD_REPLY
    with MockLLM(fault_cycle=[{"status": 500}]) as broken:
        primary = make_cfg(id="broken", base_url=broken.url + "/v1", fallback="m1")
        backup = make_cfg()
        guard = quick_guard({"broken": primary, "m1": backup})
        result = run_plan(SCENARIO, primary, resources, steps="draft", guard=guard)
        assert broken.cycle_count == 3
    step = result.steps[0]
    assert step["model"] == "m1" and step["fallback_from"] == "broken" and "LLMServerError" in step["note"]
    assert result.citation_counts["verified"] == 2


def test_no_fallback_raises_the_last_error(make_cfg, resources):
    with MockLLM(fault_cycle=[{"status": 500}]) as broken:
        cfg = make_cfg(id="broken", base_url=broken.url + "/v1")
        with pytest.raises(LLMServerError) as info:
            run_plan(SCENARIO, cfg, resources, steps="draft", guard=quick_guard({"broken": cfg}))
    assert info.value.cost_usd == 0


def test_fallback_loop_stops(make_cfg, resources):
    with MockLLM(fault_cycle=[{"status": 500}]) as broken:
        a = make_cfg(id="a", base_url=broken.url + "/v1", fallback="b")
        b = make_cfg(id="b", base_url=broken.url + "/v1", fallback="a")
        with pytest.raises(LLMServerError):
            run_plan(SCENARIO, a, resources, steps="draft", guard=quick_guard({"a": a, "b": b}, attempts=1))
        assert broken.cycle_count == 2


def test_total_budget_stops_the_draft_and_reports_spend(mock_llm, make_cfg, resources):
    mock_llm.reply = GOOD_REPLY
    ledger = BudgetLedger(0.000001)
    with pytest.raises(BudgetExceeded, match="TOTAL_BUDGET_USD"):
        run_plan(SCENARIO, make_cfg(), resources, steps="draft", guard=quick_guard(ledger=ledger))
    assert mock_llm.requests == [] and ledger.stats()["refused"] == 1


def test_ledger_matches_the_reported_cost(mock_llm, make_cfg, resources):
    mock_llm.reply = GOOD_REPLY
    ledger = BudgetLedger(10.0)
    result = run_plan(SCENARIO, make_cfg(), resources, steps="draft", guard=quick_guard(ledger=ledger))
    assert ledger.stats()["spent_usd"] == pytest.approx(result.cost_usd)
    assert ledger.stats()["reserved_usd"] == 0


def test_api_uses_per_request_cap_from_env(mock_llm, make_cfg, resources, monkeypatch):
    monkeypatch.setenv("PER_REQUEST_CAP_USD", "0.000001")
    client = TestClient(create_app(make_cfg(), resources, quick_guard()), raise_server_exceptions=False)
    resp = client.post("/v1/plan", json={"scenario": SCENARIO})
    assert resp.status_code == 402 and resp.json()["error"]["type"] == "budget_exceeded"
    assert mock_llm.requests == []


def test_api_total_budget_from_env_and_usage_endpoint(mock_llm, make_cfg, resources, monkeypatch):
    monkeypatch.setenv("PLAN_STEPS", "draft")
    monkeypatch.setenv("TOTAL_BUDGET_USD", "0.01")
    mock_llm.reply = GOOD_REPLY
    client = TestClient(create_app(make_cfg(limits=Limits(max_output_tokens=2000)), resources),
                        raise_server_exceptions=False)
    statuses = [client.post("/v1/plan", json={"scenario": SCENARIO}).status_code for _ in range(10)]
    assert 200 in statuses and 402 in statuses
    usage = client.get("/v1/usage").json()
    assert usage["budget"]["total_budget_usd"] == 0.01
    assert 0 < usage["budget"]["spent_usd"] <= 0.01
    assert usage["models"]["m1"]["limit_requests_per_minute"] == 30


def test_error_reply_carries_cost_already_spent(mock_llm, make_cfg, resources):
    mock_llm.reply = "not json"
    client = TestClient(create_app(make_cfg(), resources, quick_guard()), raise_server_exceptions=False)
    resp = client.post("/v1/plan", json={"scenario": SCENARIO})
    assert resp.status_code == 502
    assert resp.json()["error"]["cost_usd"] > 0
