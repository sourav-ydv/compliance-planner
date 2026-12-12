import pytest

from app.evaluate import quote_rejection_rate
from app.pipeline import SYSTEM_PROMPT, UNCITED_NOTE, Resources, run_plan
from app.verify import check_quote
from tests.plan_replies import DOC_03, GOOD_NOT_ALLOWED, SCENARIO, STATIC_IP_QUOTE, citation, reply_with

CHANGED_WORD = STATIC_IP_QUOTE.replace("must", "shall")
NEGATED = STATIC_IP_QUOTE.replace("must", "must not")


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def plan_for(mock_llm, make_cfg, resources, citations):
    mock_llm.reply = reply_with(citations, GOOD_NOT_ALLOWED)
    return run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="analyse,draft")


def test_changed_word_is_repaired_to_document_text(mock_llm, make_cfg, resources):
    result = plan_for(mock_llm, make_cfg, resources, [citation(DOC_03, 2, CHANGED_WORD)])
    assert result.citation_counts["repaired"] == 1 and result.citation_counts["rejected"] == 0
    cited = result.plan[0]["citations"][0]
    assert "must mandatorily provide" in cited["quote"]
    assert check_quote(resources.corpus, cited["document"], cited["page"], cited["quote"]).ok


def test_negated_quote_stays_rejected(mock_llm, make_cfg, resources):
    result = plan_for(mock_llm, make_cfg, resources, [citation(DOC_03, 2, NEGATED)])
    assert result.citation_counts["rejected"] == 1
    assert result.plan == [] and result.open_questions[-1]["why_unclear"] == UNCITED_NOTE


def test_page_given_as_text_is_read_as_number(mock_llm, make_cfg, resources):
    result = plan_for(mock_llm, make_cfg, resources, [citation(DOC_03, "2", STATIC_IP_QUOTE)])
    assert result.citation_counts["verified"] == 2
    assert result.plan[0]["citations"][0]["page"] == 2


def test_missing_page_with_real_quote_is_fixed_from_the_excerpts(mock_llm, make_cfg, resources):
    result = plan_for(mock_llm, make_cfg, resources, [{"document": DOC_03, "quote": STATIC_IP_QUOTE}])
    assert result.citation_counts["fixed"] == 1
    assert result.plan[0]["citations"][0]["page"] == 2


def test_same_quote_twice_is_kept_once(mock_llm, make_cfg, resources):
    result = plan_for(mock_llm, make_cfg, resources, [citation(DOC_03, 2, STATIC_IP_QUOTE)] * 2)
    assert len(result.plan[0]["citations"]) == 1
    assert result.citation_counts["verified"] == 2


def test_quote_not_in_any_excerpt_is_rejected_even_if_close_to_corpus(mock_llm, make_cfg, resources):
    quote = "the broker must keep the audit trail of every algo order for five years in a safe place"
    result = plan_for(mock_llm, make_cfg, resources, [citation(DOC_03, 2, quote)])
    assert result.citation_counts["rejected"] == 1


def test_repaired_quotes_count_as_produced_not_rejected():
    counts = {"verified": 6, "fixed": 1, "repaired": 2, "rejected": 1}
    assert quote_rejection_rate(counts) == pytest.approx(0.1)


def test_old_counts_without_repaired_still_work():
    assert quote_rejection_rate({"verified": 3, "fixed": 0, "rejected": 1}) == pytest.approx(0.25)


def test_draft_prompt_asks_for_quote_from_one_excerpt():
    assert '"Excerpt 3"' in SYSTEM_PROMPT and "one excerpt" in SYSTEM_PROMPT
    assert '{"excerpt": 1, "quote": ""}' in SYSTEM_PROMPT
    assert 'no "..."' in SYSTEM_PROMPT
