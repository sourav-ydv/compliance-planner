import json

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.budget import BudgetLedger
from app.evaluate import run_eval, summarize
from app.guard import Guard
from app.pipeline import Resources, incomplete_reasons, run_plan
from tests.plan_replies import (GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, analysis_reply, chain_replies, reply_with,
                                verdicts_reply)

TOPICS = [{"topic": f"topic {n}", "queries": [f"static ip query {n}"]} for n in range(1, 4)]
LONG_REPLY = json.dumps({"plan": [{"step": "Broker: map static IP", "why": "word " * 1500, "citations": GOOD_PLAN}],
                         "not_allowed": [], "open_questions": []})


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def step(name, status="ok", cause=None):
    s = {"step": name, "status": status}
    if cause:
        s["cause"] = cause
    return s


def good_chain():
    return chain_replies(analysis_reply(["static ip api key"]), reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED),
                         verdicts_reply(True, True))


def dear_check(make_cfg):
    cheap = make_cfg()
    return {"analyse": cheap, "draft": cheap, "check": make_cfg(id="dear", price_input=1000.0, price_output=1000.0)}


def dear_topics(make_cfg):
    free = make_cfg(price_input=0.0, price_output=0.0)
    return {"analyse": free, "draft": make_cfg(id="dear", price_input=0.0, price_output=1000.0), "check": free}


def test_no_reasons_when_every_step_ran():
    assert incomplete_reasons([step("analyse"), step("draft 1"), step("check")]) == []


def test_skipped_topics_are_grouped():
    steps = [step("analyse"), step("draft 1"), step("draft 2", "skipped", "budget"), step("draft 3", "skipped", "budget"),
             step("check", "skipped", "budget")]
    assert incomplete_reasons(steps) == ["topics 2-3 skipped: budget", "check skipped: budget"]


def test_one_failed_topic_and_a_skipped_analyse():
    steps = [step("analyse", "skipped", "budget"), step("draft 2", "failed", "error")]
    assert incomplete_reasons(steps) == ["topic 2 failed: error", "analyse skipped: budget"]


def test_analyse_fallback_is_not_incomplete():
    assert incomplete_reasons([step("analyse", "fallback"), step("draft")]) == []


def test_normal_run_is_complete(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.incomplete is False and result.incomplete_reasons == []


def test_budget_skipped_check_is_incomplete(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    result = run_plan(SCENARIO, dear_check(make_cfg), resources, today="2026-12-08", max_cost_usd=0.05)
    assert result.incomplete is True and result.incomplete_reasons == ["check skipped: budget"]


def test_budget_skipped_topics_are_incomplete(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies(json.dumps({"topics": TOPICS}), LONG_REPLY, verdicts_reply(True))
    result = run_plan(SCENARIO, dear_topics(make_cfg), resources, today="2026-12-08", mode="topics", max_cost_usd=3.0)
    assert result.plan and result.incomplete is True
    assert result.incomplete_reasons == ["topics 2-3 skipped: budget"]


def test_check_model_error_is_incomplete(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    mock_llm.faults = [{}, {}, {"status": 429, "retry_after": 1}]
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.incomplete_reasons == ["check skipped: error"]


def test_api_returns_incomplete_flag_on_tight_budget(mock_llm, make_cfg, resources):
    client = TestClient(create_app(dear_check(make_cfg), resources, Guard()), raise_server_exceptions=False)
    mock_llm.reply = good_chain()
    resp = client.post("/v1/plan", json={"scenario": SCENARIO, "max_cost_usd": 0.05})
    assert resp.status_code == 200
    data = resp.json()
    assert data["incomplete"] is True and data["incomplete_reasons"] == ["check skipped: budget"]
    assert data["plan"]


def test_api_normal_run_is_complete(mock_llm, make_cfg, resources):
    client = TestClient(create_app(make_cfg(), resources, Guard()), raise_server_exceptions=False)
    mock_llm.reply = good_chain()
    data = client.post("/v1/plan", json={"scenario": SCENARIO}).json()
    assert data["incomplete"] is False and data["incomplete_reasons"] == []


def test_draft_that_cannot_run_is_still_402(mock_llm, make_cfg, resources):
    client = TestClient(create_app(make_cfg(), resources, Guard()), raise_server_exceptions=False)
    resp = client.post("/v1/plan", json={"scenario": SCENARIO, "max_cost_usd": 0.000001})
    assert resp.status_code == 402 and resp.json()["error"]["type"] == "budget_exceeded"


def test_eval_counts_incomplete_answers(mock_llm, make_cfg, resources):
    scenario = {"id": "s1", "scenario": SCENARIO, "key_points": [{"point": "static IP", "keywords": ["static ip"]}]}
    mock_llm.reply = chain_replies(json.dumps({"topics": TOPICS}), LONG_REPLY, verdicts_reply(True))
    rows = run_eval([scenario], dear_topics(make_cfg), resources, today="2026-12-08", mode="topics",
                    ledger=BudgetLedger(4.0))
    assert rows[0]["incomplete"] == 1 and rows[0]["incomplete_reasons"] == ["topics 2-3 skipped: budget"]
    assert rows[0]["answer"]["incomplete"] is True
    assert summarize(rows)["incomplete"] == 1
