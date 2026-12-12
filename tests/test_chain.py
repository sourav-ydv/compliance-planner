import json

import pytest

from app.config import ConfigError
from app.pipeline import (ANALYSE_PROMPT, CHECK_PROMPT, BudgetExceeded, Resources, apply_verdicts,
                          build_check_prompt, flat_queries, pick_steps, read_analysis, read_verdicts, run_plan)
from tests.plan_replies import (DOC_03, DOC_12, GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, analysis_reply, chain_replies,
                                reply_with, step_of, verdicts_reply)

OPS_QUERY = "order per second threshold for client algo registration"
OPS_PAGE = f"[{DOC_03} | page 3 |"


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def draft_prompt(mock_llm):
    for request in mock_llm.requests:
        if step_of(request) == "draft":
            return request["body"]["messages"][1]["content"]
    return ""


def steps_seen(mock_llm):
    return [step_of(r) for r in mock_llm.requests]


def good_chain(check=None):
    return chain_replies(analysis_reply([OPS_QUERY], ["registration threshold"]),
                         reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED), check or verdicts_reply(True, True))


def test_full_chain_calls_three_steps_in_order(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert steps_seen(mock_llm) == ["analyse", "draft", "check"]
    assert [s["status"] for s in result.steps] == ["ok", "ok", "ok"]
    assert result.queries == [OPS_QUERY] and result.topics == ["registration threshold"]
    assert result.citation_counts == {"verified": 2, "fixed": 0, "repaired": 0, "rejected": 0, "removed": 0,
                                      "moved": 0}


def test_analyse_queries_reach_the_threshold_page(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="single")
    prompt = draft_prompt(mock_llm)
    assert OPS_PAGE in prompt
    assert "Topics to cover:\n- registration threshold" in prompt


def test_without_analyse_the_threshold_page_is_missing(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft")
    prompt = draft_prompt(mock_llm)
    assert OPS_PAGE not in prompt and "Topics to cover" not in prompt


def test_every_prompt_has_the_date(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert all("Today's date: 2026-12-08" in r["body"]["messages"][1]["content"] for r in mock_llm.requests)


@pytest.mark.parametrize("bad", ["no json here", '{"topics": ["a"]}', '{"queries": "one string"}'])
def test_bad_analyse_reply_falls_back_to_scenario(mock_llm, make_cfg, resources, bad):
    mock_llm.reply = chain_replies(bad, reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED), verdicts_reply(True, True))
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.steps[0]["step"] == "analyse" and result.steps[0]["status"] == "fallback"
    assert "BadModelOutput" in result.steps[0]["note"]
    assert result.queries == [] and "Topics to cover" not in draft_prompt(mock_llm)
    assert result.citation_counts["verified"] == 2


def test_analyse_model_error_falls_back(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    mock_llm.faults = [{"status": 500}]
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.steps[0]["status"] == "fallback" and "LLMServerError" in result.steps[0]["note"]
    assert result.plan and result.steps[1]["status"] == "ok"


def test_check_removes_citation_that_does_not_support_claim(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain(verdicts_reply(False, True))
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.plan == []
    assert result.not_allowed[0]["citations"] and result.not_allowed[0]["unsupported"] is False
    assert result.open_questions[-1]["question"].startswith("Collect a static IP from each client")
    assert result.citation_counts == {"verified": 2, "fixed": 0, "repaired": 0, "rejected": 0, "removed": 1,
                                      "moved": 1}
    assert [d["status"] for d in result.dropped] == ["removed_by_check"]


def test_check_sees_claims_and_quotes_but_no_excerpts(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    check = [r for r in mock_llm.requests if step_of(r) == "check"][0]["body"]["messages"][1]["content"]
    assert "Claim C1: Collect a static IP" in check and "Q2:" in check
    assert " | page " not in check and DOC_12 not in check


@pytest.mark.parametrize("bad", ["not json", '{"verdicts": "yes"}'])
def test_bad_check_reply_keeps_the_draft(mock_llm, make_cfg, resources, bad):
    mock_llm.reply = good_chain(bad)
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.steps[2]["status"] == "skipped"
    assert result.citation_counts["removed"] == 0
    assert result.plan[0]["citations"] and result.not_allowed[0]["citations"]


def test_check_model_error_keeps_the_draft(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    mock_llm.faults = [{}, {}, {"status": 429, "retry_after": 1}]
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.steps[2]["status"] == "skipped" and "LLMRateLimited" in result.steps[2]["note"]
    assert result.plan[0]["citations"]


def test_check_is_not_called_without_citations(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies(analysis_reply(["static ip"]), reply_with([]), verdicts_reply())
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert steps_seen(mock_llm) == ["analyse", "draft"]


def test_usage_totals_add_up_over_steps(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.input_tokens == sum(s["input_tokens"] for s in result.steps) > 0
    assert result.output_tokens == sum(s["output_tokens"] for s in result.steps) > 0
    assert result.cost_usd == pytest.approx(sum(s["cost_usd"] for s in result.steps))
    assert all(s["cost_usd"] > 0 for s in result.steps)


def test_each_step_uses_its_own_model(mock_llm, make_cfg, resources):
    small, big = make_cfg(id="small", model="fake-small"), make_cfg(id="big", model="fake-big")
    mock_llm.reply = good_chain()
    result = run_plan(SCENARIO, {"analyse": small, "draft": big, "check": small}, resources, today="2026-12-08")
    assert [r["body"]["model"] for r in mock_llm.requests] == ["fake-small", "fake-big", "fake-small"]
    assert [s["model"] for s in result.steps] == ["small", "big", "small"]
    assert result.model_id == "big"


def test_budget_stops_before_draft_that_cannot_fit(mock_llm, make_cfg, resources):
    mock_llm.reply = good_chain()
    with pytest.raises(BudgetExceeded) as e:
        run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", max_cost_usd=0.004)
    assert steps_seen(mock_llm) == ["analyse"]
    assert "step draft" in str(e.value)


def test_budget_skips_check_that_cannot_fit(mock_llm, make_cfg, resources):
    cheap, dear = make_cfg(), make_cfg(id="dear", price_input=1000.0, price_output=1000.0)
    mock_llm.reply = good_chain()
    result = run_plan(SCENARIO, {"analyse": cheap, "draft": cheap, "check": dear}, resources, today="2026-12-08",
                      max_cost_usd=0.05)
    assert steps_seen(mock_llm) == ["analyse", "draft"]
    assert result.steps[2]["status"] == "skipped" and "BudgetExceeded" in result.steps[2]["note"]
    assert result.cost_usd <= 0.05 and result.plan


def test_budget_too_small_for_anything_calls_nothing(mock_llm, make_cfg, resources):
    with pytest.raises(BudgetExceeded):
        run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", max_cost_usd=0.000001)
    assert mock_llm.requests == []


@pytest.mark.parametrize("steps,seen", [("draft", ["draft"]), ("analyse,draft", ["analyse", "draft"]),
                                        ("draft,check", ["draft", "check"])])
def test_ablation_switch(mock_llm, make_cfg, resources, steps, seen):
    mock_llm.reply = good_chain()
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps=steps, mode="single")
    assert steps_seen(mock_llm) == seen
    assert [s["step"] for s in result.steps] == seen


def test_steps_from_environment(mock_llm, make_cfg, resources, monkeypatch):
    monkeypatch.setenv("PLAN_STEPS", "draft")
    mock_llm.reply = good_chain()
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert steps_seen(mock_llm) == ["draft"]


def test_pick_steps_keeps_pipeline_order(monkeypatch):
    monkeypatch.delenv("PLAN_STEPS", raising=False)
    assert pick_steps() == ("analyse", "draft", "check")
    assert pick_steps("check, draft") == ("draft", "check")
    assert pick_steps(("draft",)) == ("draft",)


@pytest.mark.parametrize("value", ["analyse,check", "draft,polish"])
def test_bad_steps_are_config_errors(value):
    with pytest.raises(ConfigError):
        pick_steps(value)


def test_read_analysis_trims_and_limits():
    raw = [{"topic": " a ", "queries": [" q1 ", "q2", "q3"]}, {"topic": "", "queries": ["x"]}, "junk",
           {"topic": "b", "queries": []}] + [{"topic": f"t{n}", "queries": [f"q{n}"]} for n in range(10)]
    topics = read_analysis(json.dumps({"topics": raw}))
    assert topics[0] == {"topic": "a", "queries": ["q1", "q2"]}
    assert len(topics) == 6 and topics[1]["topic"] == "t0"


def test_flat_queries_keeps_order_and_limit():
    topics = [{"topic": f"t{n}", "queries": [f"a{n}", f"b{n}"]} for n in range(8)]
    assert flat_queries(topics)[:3] == ["a0", "b0", "a1"] and len(flat_queries(topics)) == 12


def test_read_verdicts_ignores_broken_entries():
    text = '{"verdicts": [{"id": "Q1", "supports": false}, {"id": "Q2", "supports": "no"}, "junk"]}'
    assert read_verdicts(text) == {"Q1": False}


def test_quote_numbers_match_between_prompt_and_verdicts():
    items = [{"step": "a", "why": "b", "citations": [{"quote": "q1"}, {"quote": "q2"}]},
             {"step": "c", "why": "", "citations": [{"quote": "q3"}]}]
    prompt = build_check_prompt(items, "2026-12-08")
    assert 'Q1: "q1"' in prompt and 'Q3: "q3"' in prompt and "Claim C2: c" in prompt
    assert apply_verdicts(items, {"Q2": False, "Q3": False}) == 2
    assert items[0]["citations"] == [{"quote": "q1"}] and items[1]["unsupported"] is True


def test_missing_verdict_keeps_citation():
    items = [{"what": "c", "citations": [{"quote": "q1"}]}]
    assert apply_verdicts(items, {}) == 0 and items[0]["unsupported"] is False


def test_step_prompts_are_different():
    assert ANALYSE_PROMPT != CHECK_PROMPT and "You check citations" not in CHECK_PROMPT
