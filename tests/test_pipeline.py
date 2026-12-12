import json

import pytest

from app.config import ConfigError
from app.llm import LLMRateLimited, estimate_tokens
from app.pipeline import (DEFAULT_TOP_K, SYSTEM_PROMPT, UNCITED_NOTE, BadModelOutput, BudgetExceeded, Resources,
                          build_prompt, parse_json, pick_today, pick_top_k, run_plan)
from app.verify import check_quote
from tests.plan_replies import (DOC_03, GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, STATIC_IP_QUOTE,
                                citation, reply_with)


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def test_parse_json_plain():
    assert parse_json('{"a": 1}') == {"a": 1}


def test_parse_json_strips_code_fence():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_parse_json_ignores_text_around_object():
    assert parse_json('Here you go: {"a": 1} Hope it helps') == {"a": 1}


def test_parse_json_rejects_text_without_object():
    with pytest.raises(BadModelOutput):
        parse_json("I cannot answer that")


def test_parse_json_rejects_broken_object():
    with pytest.raises(BadModelOutput):
        parse_json('{"a": ')


def test_prompt_has_date_and_status(resources):
    hits = resources.retriever.search("Non-Neat Frontend trading software circular", k=10)
    prompt = build_prompt("scenario text", hits, resources.files, "2026-12-08")
    assert "Today's date: 2026-12-08" in prompt
    assert "SUPERSEDED" in prompt or "IN FORCE" in prompt


def test_prompt_marks_superseded_document_with_changed_by(resources):
    hits = [h for h in resources.retriever.search("Non-Neat Frontend consolidated circular", k=30) if h.doc_id == "10"]
    assert hits
    prompt = build_prompt("x", hits[:1], resources.files, "2026-12-08")
    assert "status: SUPERSEDED" in prompt
    assert "changed by: 11_NSE_2026-04-30_Trading-Software-Circular.pdf" in prompt


def test_happy_path_keeps_verified_citations(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED)
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.citation_counts == {"verified": 2, "fixed": 0, "repaired": 0, "rejected": 0, "removed": 0,
                                      "moved": 0}
    cited = result.plan[0]["citations"][0]
    assert check_quote(resources.corpus, cited["document"], cited["page"], cited["quote"]).ok
    assert result.plan[0]["unsupported"] is False
    assert result.open_questions[0]["question"]
    assert result.input_tokens > 0 and result.cost_usd > 0


def test_prompt_sent_to_model_has_date_and_excerpts(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft")
    sent = json.dumps(mock_llm.requests[0]["body"]["messages"])
    assert "2026-12-08" in sent and "static IP" in sent


def test_invented_quote_is_rejected(mock_llm, make_cfg, resources):
    invented = citation(DOC_03, 2, "brokers may give a static IP to any retail client without an undertaking")
    mock_llm.reply = reply_with([invented], GOOD_NOT_ALLOWED)
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.citation_counts == {"verified": 1, "fixed": 0, "repaired": 0, "rejected": 1, "removed": 0,
                                      "moved": 1}
    assert result.plan == []
    assert result.open_questions[-1] == {"question": "Collect a static IP from each client The API key is mapped to it",
                                         "why_unclear": UNCITED_NOTE}
    assert result.dropped[0]["status"] == "not_found" and "without an undertaking" in result.dropped[0]["quote"]


def test_unknown_document_with_invented_quote_is_rejected(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with([citation("99_Fake.pdf", 1, "every client gets a free static IP from the exchange")])
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.citation_counts["rejected"] == 1


def test_unknown_document_with_real_excerpt_quote_is_fixed(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with([citation("99_Fake.pdf", 1, STATIC_IP_QUOTE)])
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.citation_counts["fixed"] == 1
    assert result.citation_counts["rejected"] == 0
    cited = result.plan[0]["citations"][0]
    assert check_quote(resources.corpus, cited["document"], cited["page"], cited["quote"]).ok


def test_wrong_page_is_fixed(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with([citation(DOC_03, 5, STATIC_IP_QUOTE)])
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    assert result.citation_counts == {"verified": 0, "fixed": 1, "repaired": 0, "rejected": 0, "removed": 0,
                                      "moved": 1}
    assert result.plan[0]["citations"][0]["page"] == 2


def test_bad_json_then_good_json_retries_once(mock_llm, make_cfg, resources):
    replies = ["not json at all", reply_with(GOOD_PLAN)]
    mock_llm.reply = lambda request: replies.pop(0)
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft")
    assert len(mock_llm.requests) == 2
    assert result.citation_counts["verified"] == 1
    assert result.input_tokens > 0


def test_bad_json_twice_raises(mock_llm, make_cfg, resources):
    mock_llm.reply = "still not json"
    with pytest.raises(BadModelOutput):
        run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft")
    assert len(mock_llm.requests) == 2


def test_wrong_shape_raises(mock_llm, make_cfg, resources):
    mock_llm.reply = json.dumps({"plan": "do things"})
    with pytest.raises(BadModelOutput):
        run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")


def test_rate_limit_error_passes_through(mock_llm, make_cfg, resources):
    mock_llm.faults = [{"status": 429, "retry_after": 2}]
    with pytest.raises(LLMRateLimited):
        run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft")


def test_budget_too_small_stops_before_calling_model(mock_llm, make_cfg, resources):
    with pytest.raises(BudgetExceeded):
        run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", max_cost_usd=0.000001)
    assert mock_llm.requests == []


def test_anthropic_adapter_works_too(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    result = run_plan(SCENARIO, make_cfg(api="anthropic"), resources, today="2026-12-08")
    assert result.citation_counts["verified"] == 1


def test_example_scenarios_run_without_crashing(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED)
    with open("eval/scenarios.jsonl", encoding="utf-8") as f:
        scenarios = [json.loads(line) for line in f]
    assert len(scenarios) >= 3
    for s in scenarios:
        result = run_plan(s["scenario"], make_cfg(), resources, today="2026-12-08")
        assert result.plan and result.not_allowed


def excerpts_sent(mock_llm):
    return mock_llm.requests[0]["body"]["messages"][1]["content"].count(" | page ")


def test_default_top_k_is_twelve(mock_llm, make_cfg, resources, monkeypatch):
    monkeypatch.delenv("PLAN_TOP_K", raising=False)
    mock_llm.reply = reply_with(GOOD_PLAN)
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft")
    assert excerpts_sent(mock_llm) == 12


def test_top_k_argument_wins(mock_llm, make_cfg, resources, monkeypatch):
    monkeypatch.setenv("PLAN_TOP_K", "8")
    mock_llm.reply = reply_with(GOOD_PLAN)
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", top_k=3, steps="draft")
    assert excerpts_sent(mock_llm) == 3


def test_top_k_from_environment(mock_llm, make_cfg, resources, monkeypatch):
    monkeypatch.setenv("PLAN_TOP_K", "4")
    mock_llm.reply = reply_with(GOOD_PLAN)
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft")
    assert excerpts_sent(mock_llm) == 4


@pytest.mark.parametrize("value", ["abc", "0"])
def test_bad_top_k_is_config_error(monkeypatch, value):
    monkeypatch.setenv("PLAN_TOP_K", value)
    with pytest.raises(ConfigError):
        pick_top_k()


def test_cut_off_reply_is_not_retried(mock_llm, make_cfg, resources):
    mock_llm.reply = '{"plan": [{"step": "Collect a static'
    mock_llm.finish_reason = "length"
    with pytest.raises(BadModelOutput) as e:
        run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft")
    assert len(mock_llm.requests) == 1
    message = str(e.value)
    assert "max_output_tokens=2048" in message and "finish_reason=length" in message
    assert "Collect a static" in message


def test_bad_json_error_shows_reply_start_and_finish_reason(mock_llm, make_cfg, resources):
    mock_llm.reply = "Sorry, " + "x" * 400
    with pytest.raises(BadModelOutput) as e:
        run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08")
    message = str(e.value)
    assert "finish_reason=stop" in message and "Sorry, xxx" in message
    assert "x" * 301 not in message


def test_typical_prompt_fits_groq_free_minute(resources):
    with open("eval/scenarios.jsonl", encoding="utf-8") as f:
        scenarios = [json.loads(line) for line in f]
    for s in scenarios:
        queries = [s["scenario"]] + [p["point"] for p in s["key_points"]][:8]
        hits = resources.retriever.search_many(queries, k=DEFAULT_TOP_K)
        prompt = build_prompt(s["scenario"], hits, resources.files, "2026-12-08", ["x" * 200] * 8)
        assert estimate_tokens(SYSTEM_PROMPT + prompt) + 4096 <= 8000


def user_prompt(mock_llm):
    return mock_llm.requests[0]["body"]["messages"][1]["content"]


def test_as_of_date_from_environment_goes_into_prompt(mock_llm, make_cfg, resources, monkeypatch):
    monkeypatch.setenv("AS_OF_DATE", "2026-06-30")
    mock_llm.reply = reply_with(GOOD_PLAN)
    run_plan(SCENARIO, make_cfg(), resources, steps="draft")
    assert "Today's date: 2026-06-30" in user_prompt(mock_llm)


def test_today_argument_wins_over_as_of_date(monkeypatch):
    monkeypatch.setenv("AS_OF_DATE", "2026-06-30")
    assert pick_today("2026-12-09") == "2026-12-09"


def test_bad_as_of_date_is_config_error(monkeypatch):
    monkeypatch.setenv("AS_OF_DATE", "9 Dec 2026")
    with pytest.raises(ConfigError, match="AS_OF_DATE"):
        pick_today()


def test_no_as_of_date_means_today(monkeypatch):
    monkeypatch.delenv("AS_OF_DATE", raising=False)
    assert len(pick_today()) == 10


def test_result_lists_the_pages_sent_to_the_model(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", top_k=4, steps="draft")
    assert len(result.sources) == 4
    assert all(f"{s.split(':')[0]}_" in user_prompt(mock_llm) for s in result.sources)


def test_draft_prompt_asks_for_full_coverage_by_actor():
    assert "one rule per item" in SYSTEM_PROMPT
    assert "who must act" in SYSTEM_PROMPT
    assert "Today's date" in build_prompt("s", [], {}, "2026-12-09")
