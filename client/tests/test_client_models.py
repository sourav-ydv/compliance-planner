from planner_client.models import Citation, ModelUse, PlanRequest, parse_plan_response
from fakes import PLAN_JSON


def test_request_without_budget_leaves_it_out():
    assert PlanRequest("some scenario").to_json() == {"scenario": "some scenario"}


def test_request_with_budget():
    assert PlanRequest("some scenario", 0.05).to_json() == {"scenario": "some scenario", "max_cost_usd": 0.05}


def test_parse_full_response():
    result = parse_plan_response(PLAN_JSON)
    step = result.plan[0]
    assert step.step == "Collect a static IP from each client"
    assert step.citations == [Citation("03_NSE_2025-05-05_Implementation-Standards.pdf", 2,
                                       "clients must mandatorily provide the stockbroker with a static IP")]
    assert step.unsupported is False
    assert result.not_allowed[0].alternative == "Use an empanelled provider"
    assert result.not_allowed[0].unsupported is True
    assert result.open_questions[0].why_unclear == "The circulars differ"
    assert result.usage.cost_usd == 0.0018 and result.usage.latency_ms == 4300
    assert result.usage.models == [ModelUse("draft", "groq-gpt-oss-120b")]
    assert result.citation_counts.rejected == 1


def test_missing_unsupported_flag_follows_citations():
    data = {"plan": [{"step": "a", "why": "b"}, {"step": "c", "why": "d", "citations": [{"document": "x", "page": 1,
                                                                                     "quote": "q"}]}]}
    result = parse_plan_response(data)
    assert result.plan[0].unsupported is True
    assert result.plan[1].unsupported is False


def test_missing_sections_give_empty_defaults():
    result = parse_plan_response({})
    assert result.plan == [] and result.not_allowed == [] and result.open_questions == []
    assert result.usage.cost_usd == 0.0 and result.usage.models == []
    assert result.citation_counts.verified == 0


def test_missing_fields_inside_items_are_tolerated():
    result = parse_plan_response({"plan": [{"step": "a"}], "open_questions": [{"question": "q"}]})
    assert result.plan[0].why == ""
    assert result.open_questions[0].why_unclear == ""
