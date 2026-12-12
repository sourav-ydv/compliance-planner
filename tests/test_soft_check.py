import pytest

from app.pipeline import CHECK_PROMPT, Resources, apply_verdicts, build_check_prompt, run_plan
from tests.plan_replies import (GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, analysis_reply, chain_replies, reply_with,
                                step_of, verdicts_reply)


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def chain(check):
    return chain_replies(analysis_reply(["static ip for api clients"]), reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED), check)


def check_prompt(mock_llm):
    return [r for r in mock_llm.requests if step_of(r) == "check"][0]["body"]["messages"][1]["content"]


def test_prompt_only_removes_clearly_wrong_quotes():
    assert "ONLY when the quote is about a clearly\ndifferent topic, or when it contradicts the claim" in CHECK_PROMPT
    assert "When unsure, keep it." in CHECK_PROMPT
    assert "restriction, condition or requirement behind the claim" in CHECK_PROMPT
    assert "X is only allowed through Y supports a claim that X through Z\nis not allowed" in CHECK_PROMPT


def test_prompt_keeps_the_reply_shape():
    assert CHECK_PROMPT.endswith('{"verdicts": [{"id": "Q1", "supports": true}]}')


def test_not_allowed_claims_are_marked_in_check_prompt():
    items = [{"step": "a", "why": "b", "citations": [{"quote": "q1"}]},
             {"what": "share one API key", "citations": [{"quote": "q2"}]}]
    prompt = build_check_prompt(items, "2026-12-12")
    assert "Claim C1: a b" in prompt and "Claim C2: Not allowed: share one API key" in prompt


def test_keep_verdict_leaves_the_quote():
    items = [{"what": "c", "citations": [{"quote": "q1"}, {"quote": "q2"}]}]
    assert apply_verdicts(items, {"Q1": True, "Q2": True}) == 0
    assert items[0]["citations"] == [{"quote": "q1"}, {"quote": "q2"}]


def test_unrelated_quote_is_still_removed():
    items = [{"what": "c", "citations": [{"quote": "q1"}, {"quote": "q2"}]}]
    dropped = []
    assert apply_verdicts(items, {"Q1": False}, dropped) == 1
    assert items[0]["citations"] == [{"quote": "q2"}]
    assert dropped[0]["claim"] == "c" and dropped[0]["status"] == "removed_by_check"


def test_last_quote_of_not_allowed_item_is_kept():
    items = [{"what": "c", "citations": [{"quote": "q1"}, {"quote": "q2"}]}]
    assert apply_verdicts(items, {"Q1": False, "Q2": False}) == 1
    assert items[0]["citations"] == [{"quote": "q2"}] and items[0]["unsupported"] is False


def test_last_quote_of_plan_step_can_still_go():
    items = [{"step": "a", "why": "b", "citations": [{"quote": "q1"}]}]
    assert apply_verdicts(items, {"Q1": False}) == 1
    assert items[0]["citations"] == [] and items[0]["unsupported"] is True


def test_numbering_continues_after_a_kept_last_quote():
    items = [{"what": "c", "citations": [{"quote": "q1"}]},
             {"step": "a", "why": "b", "citations": [{"quote": "q2"}]}]
    assert apply_verdicts(items, {"Q1": False, "Q2": False}) == 1
    assert items[0]["citations"] == [{"quote": "q1"}] and items[1]["citations"] == []


def test_not_allowed_item_without_quotes_does_not_crash():
    items = [{"what": "c", "citations": []}]
    assert apply_verdicts(items, {}) == 0 and items[0]["unsupported"] is True


def test_not_allowed_item_survives_check_on_mock(mock_llm, make_cfg, resources):
    mock_llm.reply = chain(verdicts_reply(True, False))
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-12", mode="single")
    assert result.not_allowed and result.not_allowed[0]["citations"]
    assert result.citation_counts["removed"] == 0 and result.citation_counts["moved"] == 0
    assert "Not allowed: Give a static IP" in check_prompt(mock_llm)


def test_all_keep_verdicts_change_nothing_on_mock(mock_llm, make_cfg, resources):
    mock_llm.reply = chain(verdicts_reply(True, True))
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-12", mode="single")
    assert result.plan[0]["citations"] and result.not_allowed[0]["citations"]
    assert result.citation_counts["removed"] == 0 and result.dropped == []
