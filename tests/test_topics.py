import json

import pytest

from app.config import ConfigError
from app.guard import Guard
from app.pipeline import (BadModelOutput, BudgetExceeded, Resources, dedupe, merge_drafts, pick_mode, run_plan,
                          topic_hits)
from tests.plan_replies import (GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, chain_replies, reply_with, step_of,
                                verdicts_reply)

TOPICS = [{"topic": "static IP for clients", "queries": ["tech savvy client static IP"]},
          {"topic": "orders per second threshold", "queries": ["orders per second threshold registration"]}]


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def analysis(topics=TOPICS):
    return json.dumps({"topics": topics})


def user_text(request):
    return request["body"]["messages"][1]["content"]


def draft_prompts(mock_llm):
    return [user_text(r) for r in mock_llm.requests if step_of(r) == "draft"]


def plan_reply(step):
    return json.dumps({"plan": [{"step": step, "why": "w", "citations": GOOD_PLAN}], "not_allowed": [],
                       "open_questions": []})


def by_topic(replies):
    def reply(request):
        text = user_text(request)
        for topic, value in replies.items():
            if f"Cover only this topic: {topic}" in text:
                return value
        return plan_reply("other")
    return reply


def test_topics_mode_drafts_each_topic(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies(analysis(), by_topic({"static IP for clients": plan_reply("Broker: map static IP"),
                                                         "orders per second threshold": plan_reply("Client: 10 OPS")}),
                                   verdicts_reply(True, True))
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="topics")
    assert result.mode == "topics"
    assert [s["step"] for s in result.steps] == ["analyse", "draft 1", "draft 2", "check"]
    assert [p["step"] for p in result.plan] == ["Broker: map static IP", "Client: 10 OPS"]
    assert result.topics == ["static IP for clients", "orders per second threshold"]


def test_topic_prompt_names_its_topic_and_leaves_out_the_others(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies(analysis(), reply_with(GOOD_PLAN), verdicts_reply(True))
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="topics", steps="analyse,draft")
    first, second = draft_prompts(mock_llm)
    assert "Cover only this topic: static IP for clients" in first
    assert "leave them out: orders per second threshold" in first
    assert "Cover only this topic: orders per second threshold" in second


def test_topics_never_share_an_excerpt(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies(analysis(), reply_with(GOOD_PLAN), verdicts_reply(True))
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="topics", steps="analyse,draft")
    first, second = draft_prompts(mock_llm)
    assert result.sources and first.count("| page ") == 5 and second.count("| page ") == 5


def test_topic_hits_skips_used_chunks(resources):
    used = set()
    first = topic_hits(resources.retriever, TOPICS[0], 5, used)
    again = topic_hits(resources.retriever, TOPICS[0], 5, used)
    assert len(first) == 5 and not {h.chunk_id for h in first} & {h.chunk_id for h in again}


def test_same_item_from_two_topics_is_kept_once(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies(analysis(), reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED), verdicts_reply(True, True))
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="topics", steps="analyse,draft")
    assert len(result.plan) == 1 and len(result.not_allowed) == 1 and len(result.open_questions) == 1
    assert result.citation_counts["verified"] == 2


def test_merge_drafts_keeps_order_and_drops_repeats():
    a = ([{"step": "Broker: do X"}], [{"what": "Y"}], [{"question": "Z?"}])
    b = ([{"step": "broker:  do x"}, {"step": "Client: do W"}], [{"what": "Y"}], [{"question": "Other?"}])
    plan, not_allowed, questions = merge_drafts([a, b])
    assert [p["step"] for p in plan] == ["Broker: do X", "Client: do W"]
    assert len(not_allowed) == 1 and [q["question"] for q in questions] == ["Z?", "Other?"]


def test_dedupe_keeps_items_without_text():
    assert len(dedupe([{"step": ""}, {"step": ""}], "step")) == 2


def test_failed_topic_is_marked_and_the_rest_is_returned(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies(analysis(), by_topic({"static IP for clients": "not json",
                                                         "orders per second threshold": plan_reply("Client: 10 OPS")}),
                                   verdicts_reply(True))
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="topics", steps="analyse,draft")
    assert result.steps[1]["step"] == "draft 1" and result.steps[1]["status"] == "failed"
    assert "BadModelOutput" in result.steps[1]["note"]
    assert [p["step"] for p in result.plan] == ["Client: 10 OPS"]


def test_all_topics_failing_raises(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies(analysis(), "not json", verdicts_reply(True))
    with pytest.raises(BadModelOutput) as e:
        run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="topics", steps="analyse,draft")
    assert e.value.cost_usd > 0


def test_budget_cap_skips_the_remaining_topics(mock_llm, make_cfg, resources):
    free = make_cfg(price_input=0.0, price_output=0.0)
    dear = make_cfg(id="dear", price_input=0.0, price_output=1000.0)
    long_why = "word " * 1500
    reply = json.dumps({"plan": [{"step": "Broker: map static IP", "why": long_why, "citations": GOOD_PLAN}],
                        "not_allowed": [], "open_questions": []})
    three = TOPICS + [{"topic": "undertaking", "queries": ["undertaking tech savvy"]}]
    mock_llm.reply = chain_replies(analysis(three), reply, verdicts_reply(True))
    result = run_plan(SCENARIO, {"analyse": free, "draft": dear, "check": free}, resources, today="2026-12-08",
                      mode="topics", max_cost_usd=3.0)
    assert [(s["step"], s["status"]) for s in result.steps[1:4]] == [("draft 1", "ok"), ("draft 2", "skipped"),
                                                                     ("draft 3", "skipped")]
    assert "max_cost_usd" in result.steps[2]["note"] and result.cost_usd <= 3.0
    assert len(draft_prompts(mock_llm)) == 1 and result.plan


def test_budget_too_small_for_the_first_topic_is_a_budget_error(mock_llm, make_cfg, resources):
    free = make_cfg(price_input=0.0, price_output=0.0)
    dear = make_cfg(id="dear", price_input=0.0, price_output=1000.0)
    mock_llm.reply = chain_replies(analysis(), reply_with(GOOD_PLAN), verdicts_reply(True))
    with pytest.raises(BudgetExceeded):
        run_plan(SCENARIO, {"analyse": free, "draft": dear, "check": free}, resources, today="2026-12-08",
                 mode="topics", max_cost_usd=1.0)
    assert draft_prompts(mock_llm) == []


def test_each_topic_uses_the_fallback_model(mock_llm, make_cfg, resources):
    good = make_cfg(id="m2")
    dead = make_cfg(id="dead", base_url="http://127.0.0.1:9/v1", fallback="m2")
    guard = Guard(catalog={"m2": good})
    mock_llm.reply = chain_replies(analysis(), reply_with(GOOD_PLAN), verdicts_reply(True))
    result = run_plan(SCENARIO, {"analyse": good, "draft": dead, "check": good}, resources, today="2026-12-08",
                      mode="topics", steps="analyse,draft", guard=guard)
    drafts = [s for s in result.steps if s["step"].startswith("draft")]
    assert [(s["model"], s["fallback_from"]) for s in drafts] == [("m2", "dead"), ("m2", "dead")]
    assert result.plan


def test_topics_mode_without_analyse_uses_single_draft(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="topics", steps="draft")
    assert result.mode == "single" and [s["step"] for s in result.steps] == ["draft"]


def test_failed_analyse_falls_back_to_single_draft(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies("no json", reply_with(GOOD_PLAN), verdicts_reply(True))
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="topics", steps="analyse,draft")
    assert result.mode == "single" and result.steps[0]["status"] == "fallback"
    assert len(draft_prompts(mock_llm)) == 1


def test_single_mode_uses_every_topic_query(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies(analysis(), reply_with(GOOD_PLAN), verdicts_reply(True))
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="single", steps="analyse,draft")
    assert result.queries == ["tech savvy client static IP", "orders per second threshold registration"]
    assert "Topics to cover:\n- static IP for clients" in draft_prompts(mock_llm)[0]


def test_pick_mode(monkeypatch):
    monkeypatch.delenv("PLAN_MODE", raising=False)
    assert pick_mode() == "single" and pick_mode("topics") == "topics"
    monkeypatch.setenv("PLAN_MODE", "topics")
    assert pick_mode() == "topics"
    monkeypatch.setenv("PLAN_MODE", "both")
    with pytest.raises(ConfigError):
        pick_mode()
