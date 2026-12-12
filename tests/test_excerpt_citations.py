import json
import re

import pytest

from app.evaluate import answer_record
from app.pipeline import (UNCITED_NOTE, Resources, build_prompt, move_uncited, resolve_excerpts, run_plan,
                          verify_items)
from app.retrieve import Hit
from app.verify import check_quote
from tests.plan_replies import DOC_03, GOOD_NOT_ALLOWED, SCENARIO, STATIC_IP_QUOTE, reply_with

FILES = {"03": "03_a.pdf", "12": "12_b.pdf"}
HITS = [Hit("03-p2-0", "03", 2, "text", 1.0, "in_force"), Hit("12-p1-0", "12", 1, "text", 1.0, "in_force")]


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def user_text(request):
    return request["body"]["messages"][1]["content"]


def excerpt_of(prompt, document, page):
    found = re.search(rf"Excerpt (\d+) \[{re.escape(document)} \| page {page} \|", prompt)
    return int(found.group(1)) if found else None


def test_prompt_numbers_every_excerpt():
    prompt = build_prompt("x", HITS, FILES, "2026-12-12")
    assert "Excerpt 1 [03_a.pdf | page 2 |" in prompt and "Excerpt 2 [12_b.pdf | page 1 |" in prompt


def test_excerpt_number_sets_document_and_page():
    items = [{"step": "s", "citations": [{"excerpt": 2, "quote": "q"}, {"excerpt": "1", "quote": "r"}]}]
    resolve_excerpts(items, HITS, FILES)
    assert items[0]["citations"] == [{"quote": "q", "document": "12_b.pdf", "page": 1},
                                     {"quote": "r", "document": "03_a.pdf", "page": 2}]


def test_bad_excerpt_number_keeps_what_the_model_wrote():
    items = [{"step": "s", "citations": [{"excerpt": 9, "document": "03_a.pdf", "page": 5, "quote": "q"},
                                         {"excerpt": True, "quote": "r"}, "not a dict"]}]
    resolve_excerpts(items, HITS, FILES)
    assert items[0]["citations"] == [{"document": "03_a.pdf", "page": 5, "quote": "q"}, {"quote": "r"}, "not a dict"]


def test_cite_by_excerpt_number_end_to_end(mock_llm, make_cfg, resources):
    def reply(request):
        n = excerpt_of(user_text(request), DOC_03, 2)
        return reply_with([{"excerpt": n, "quote": STATIC_IP_QUOTE}], GOOD_NOT_ALLOWED)

    mock_llm.reply = reply
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft", mode="single")
    assert result.citation_counts["verified"] == 2 and result.citation_counts["rejected"] == 0
    assert result.plan[0]["citations"] == [{"document": DOC_03, "page": 2, "quote": STATIC_IP_QUOTE}]


def test_wrong_excerpt_number_is_fixed_from_the_sent_pages(mock_llm, make_cfg, resources):
    def reply(request):
        other = re.search(r"Excerpt (\d+) \[12_", user_text(request))
        return reply_with([{"excerpt": int(other.group(1)), "quote": STATIC_IP_QUOTE}], GOOD_NOT_ALLOWED)

    mock_llm.reply = reply
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft", mode="single")
    assert result.citation_counts["fixed"] == 1 and result.citation_counts["rejected"] == 0
    cited = result.plan[0]["citations"][0]
    assert f"{cited['document'][:2]}:{cited['page']}" in result.sources
    assert check_quote(resources.corpus, cited["document"], cited["page"], cited["quote"]).ok


def test_topic_excerpt_numbers_use_that_topics_excerpts(mock_llm, make_cfg, resources):
    topics = json.dumps({"topics": [{"topic": "static IP", "queries": ["tech savvy client static IP API key"]},
                                    {"topic": "undertaking", "queries": ["undertaking non-adherence escalation"]}]})

    def reply(request):
        if "You prepare the research" in request["body"]["messages"][0]["content"]:
            return topics
        n = excerpt_of(user_text(request), DOC_03, 2)
        return reply_with([{"excerpt": n, "quote": STATIC_IP_QUOTE}] if n else [])

    mock_llm.reply = reply
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="analyse,draft", mode="topics")
    assert result.plan[0]["citations"][0]["page"] == 2
    assert result.citation_counts["verified"] >= 1 and result.citation_counts["rejected"] == 0


def test_rejected_quotes_are_kept_for_diagnosis(resources):
    counts = {"verified": 0, "fixed": 0, "repaired": 0, "rejected": 0}
    dropped = []
    citations = [{"document": DOC_03, "page": 2, "quote": "made up text here"},
                 {"document": DOC_03, "quote": STATIC_IP_QUOTE[:10]}, "bad"]
    items = [{"step": "Broker: x", "why": "y", "citations": citations}]
    verify_items(resources.corpus, resources.files, items, counts, (), dropped)
    assert counts["rejected"] == 3
    assert [d["status"] for d in dropped] == ["too_short", "no_page", "not_an_object"]
    assert dropped[0]["claim"] == "Broker: x y" and dropped[0]["quote"] == "made up text here"


def test_move_uncited_turns_items_into_open_questions():
    counts = {}
    plan = [{"step": "A", "why": "b", "citations": [{"quote": "q"}]}, {"step": "C", "why": "d", "citations": []}]
    not_allowed = [{"what": "E", "alternative": "F", "citations": []}]
    plan, not_allowed, questions = move_uncited(plan, not_allowed, [{"question": "Q", "why_unclear": "W"}], counts)
    assert [p["step"] for p in plan] == ["A"] and not_allowed == []
    assert questions == [{"question": "Q", "why_unclear": "W"}, {"question": "C d", "why_unclear": UNCITED_NOTE},
                         {"question": "E (alternative: F)", "why_unclear": UNCITED_NOTE}]
    assert counts["moved"] == 2


def test_saved_answer_keeps_dropped_quotes(mock_llm, make_cfg, resources):
    invented = {"document": DOC_03, "page": 2, "quote": "brokers may give a static IP to anyone who asks for one"}
    mock_llm.reply = reply_with([invented], GOOD_NOT_ALLOWED)
    result = run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="draft", mode="single")
    record = answer_record(result)
    assert record["dropped"][0]["quote"] == invented["quote"] and record["dropped"][0]["status"] == "not_found"
