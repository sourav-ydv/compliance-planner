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


CHAIN_USAGE = {"cost_usd": 0.0031, "input_tokens": 5200, "output_tokens": 1500, "latency_ms": 9100,
               "models": [{"step": "analyse", "model": "groq-gpt-oss-20b", "status": "fallback", "input_tokens": 300,
                           "output_tokens": 200, "cost_usd": 0.0001, "latency_ms": 900, "note": "BadModelOutput: x"},
                          {"step": "draft", "model": "groq-gpt-oss-120b", "status": "ok", "input_tokens": 4000,
                           "output_tokens": 1000, "cost_usd": 0.0026, "latency_ms": 6000},
                          {"step": "check", "model": "groq-gpt-oss-20b", "status": "ok", "input_tokens": 900,
                           "output_tokens": 300, "cost_usd": 0.0004, "latency_ms": 2200}]}


def test_parse_per_step_usage():
    usage = parse_plan_response({"usage": CHAIN_USAGE}).usage
    assert [m.step for m in usage.models] == ["analyse", "draft", "check"]
    assert usage.models[0].status == "fallback" and usage.models[0].note == "BadModelOutput: x"
    assert usage.models[1].cost_usd == 0.0026 and usage.models[2].latency_ms == 2200
    assert sum(m.input_tokens for m in usage.models) == usage.input_tokens


def test_old_usage_entries_get_defaults():
    use = parse_plan_response(PLAN_JSON).usage.models[0]
    assert use.status == "ok" and use.cost_usd == 0.0 and use.note == ""


def test_removed_count_is_parsed():
    counts = parse_plan_response({"citation_counts": {"verified": 3, "removed": 1}}).citation_counts
    assert counts.removed == 1 and counts.verified == 3
    assert parse_plan_response(PLAN_JSON).citation_counts.removed == 0


def test_repaired_count_is_read():
    result = parse_plan_response({"citation_counts": {"verified": 2, "repaired": 3}})
    assert result.citation_counts.repaired == 3 and result.citation_counts.rejected == 0


def test_old_response_is_complete_by_default():
    result = parse_plan_response(PLAN_JSON)
    assert result.incomplete is False and result.incomplete_reasons == []


def test_incomplete_flag_and_reasons_are_parsed():
    data = dict(PLAN_JSON, incomplete=True, incomplete_reasons=["topics 4-6 skipped: budget", "check skipped: budget"])
    result = parse_plan_response(data)
    assert result.incomplete is True
    assert result.incomplete_reasons == ["topics 4-6 skipped: budget", "check skipped: budget"]
