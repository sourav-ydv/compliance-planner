import pytest

from app.evaluate import (Judge, SavedAnswer, claim_support, hallucination_counts, quality, rates, run_eval,
                          summarize)
from app.pipeline import Resources
from tests.plan_replies import (DOC_12, GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, chain_replies, citation, reply_with,
                                verdicts_reply)

SCENARIO_ROW = {"id": "s1", "scenario": SCENARIO, "key_points": [{"point": "static IP", "keywords": ["static ip"]}]}
MADE_UP = citation(DOC_12, 2, "the moon is made of green cheese according to every circular")
CITED = [{"document": "d", "page": 1, "quote": "q1"}]


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


class FakeJudge:
    def __init__(self, verdict):
        self.verdict = verdict
        self.calls = 0

    def supports(self, claim, quote):
        self.calls += 1
        return self.verdict


def answer(plan, not_allowed=(), counts=None):
    return SavedAnswer(plan, list(not_allowed), [], counts or {"verified": 2, "fixed": 0, "rejected": 0, "moved": 0})


def test_moved_and_uncited_claims_are_unbacked():
    plan = [{"step": "a", "citations": CITED}, {"step": "b", "citations": []}]
    counts = {"verified": 1, "fixed": 0, "rejected": 1, "moved": 2}
    assert claim_support(answer(plan, counts=counts)) == (4, 3)


def test_judge_flags_a_claim_only_when_no_quote_backs_it():
    plan = [{"step": "a", "citations": CITED}]
    assert claim_support(answer(plan), FakeJudge(False)) == (1, 1)
    assert claim_support(answer(plan), FakeJudge(True)) == (1, 0)
    assert claim_support(answer(plan), FakeJudge(None)) == (1, 0)


def test_rates_add_rejected_quotes_and_unbacked_claims():
    parts = [{"quotes": 3, "rejected": 1, "claims": 2, "unbacked": 1}]
    assert rates(parts) == {"quote_rejection_rate": 0.3333, "unbacked_claim_rate": 0.5, "hallucination_rate": 0.4}


def test_hallucination_counts_from_saved_answer():
    plan = [{"step": "a", "citations": CITED}]
    counts = {"verified": 2, "fixed": 0, "repaired": 1, "rejected": 1, "moved": 1}
    assert hallucination_counts(answer(plan, counts=counts)) == {"quotes": 4, "rejected": 1, "claims": 2,
                                                                 "unbacked": 1}


def test_rejected_quote_counts_as_quote_and_as_claim(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN + GOOD_NOT_ALLOWED, [MADE_UP])
    row = run_eval([SCENARIO_ROW], make_cfg(), resources, today="2026-12-09", steps="draft")[0]
    assert row["rejected"] == 1 and row["moved"] == 1
    assert row["answer_claims"] == 2 and row["unbacked_claims"] == 1
    assert row["quote_rejection_rate"] == 0.3333 and row["hallucination_rate"] == 0.4


def test_claim_emptied_by_check_is_now_counted(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_replies("{}", reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED), verdicts_reply(False, True))
    row = run_eval([SCENARIO_ROW], make_cfg(), resources, today="2026-12-09", steps="draft,check")[0]
    assert row["removed"] == 1 and row["moved"] == 1 and row["rejected"] == 0
    assert row["quote_rejection_rate"] == 0.0 and row["hallucination_rate"] == 0.25
    assert row["quality"] == quality(row["accuracy"], 0.25)


def test_judge_answers_are_reused(mock_llm, make_cfg):
    mock_llm.reply = "no"
    judge = Judge(make_cfg(id="judge"))
    assert judge.supports("claim", "quote") is False
    assert judge.supports("claim", "quote") is False
    assert len(mock_llm.requests) == 1


def test_summary_reports_both_rates():
    rows = [{"error": "", "accuracy": 1.0, "verified": 2, "fixed": 0, "rejected": 1, "answer_claims": 2,
             "unbacked_claims": 1, "claims": 1, "unsupported_claims": 0, "cost_usd": 0.0, "judge_cost_usd": 0.0,
             "latency_ms": 1, "incomplete": 0}]
    s = summarize(rows)
    assert s["quote_rejection_rate"] == 0.3333 and s["hallucination_rate"] == 0.4
    assert s["unbacked_claim_rate"] == 0.5 and s["quality"] == 0.6
