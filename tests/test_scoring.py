import json

import pytest

from app.budget import BudgetLedger
from app.evaluate import (POINT_PROMPT, Judge, answer_text, load_answers, missed_points, point_hit, quality, readable_answer,
                          run_eval, score_result, summarize, write_answers)
from app.pipeline import PlanResult, Resources
from tests.plan_replies import GOOD_PLAN, SCENARIO, reply_with

STATIC_POINT = {"point": "Clients give a static IP that is mapped to the API key", "keywords": ["static ip", "api key"]}
OPS_POINT = {"point": "Algos above 10 orders per second must be registered", "keywords": ["10 ops|10 orders"]}


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


class FakeJudge:
    def __init__(self, verdict):
        self.verdict = verdict
        self.asked = []
        self.cost_usd = 0.0

    def covers(self, point, answer):
        self.asked.append(point)
        self.cost_usd += 0.001
        return self.verdict


def make_result(counts=None):
    plan = [{"step": "Collect a static IP from each client", "why": "The API key is mapped to it", "citations": []}]
    not_allowed = [{"what": "Shared keys", "alternative": "One key per client", "citations": []}]
    questions = [{"question": "Is a bought strategy tech-savvy?", "why_unclear": "The circulars differ"}]
    return PlanResult(plan, not_allowed, questions, 100, 50, 0.002, 1500, "m1",
                      counts or {"verified": 2, "fixed": 0, "rejected": 0})


def scenario(points=(STATIC_POINT, OPS_POINT)):
    return {"id": "s1", "scenario": SCENARIO, "category": "plan", "key_points": list(points)}


def point_judge_reply(verdict):
    def reply(request):
        system = json.dumps(request["body"]["messages"])
        return verdict if "You grade an answer" in system else reply_with(GOOD_PLAN)
    return reply


def judge_requests(mock_llm):
    return [r for r in mock_llm.requests if "You grade an answer" in json.dumps(r["body"]["messages"])]


def test_readable_answer_has_one_line_per_item():
    lines = readable_answer(make_result()).splitlines()
    assert lines[0] == "- Collect a static IP from each client The API key is mapped to it"
    assert len(lines) == 3


def test_keyword_mode_never_asks_the_judge():
    judge = FakeJudge(True)
    result = make_result()
    assert not point_hit(OPS_POINT, answer_text(result), readable_answer(result), "keyword", judge)
    assert judge.asked == []


def test_either_mode_asks_only_on_keyword_miss():
    judge = FakeJudge(True)
    result = make_result()
    missed = missed_points(scenario(), answer_text(result), readable_answer(result), "either", judge)
    assert missed == [] and judge.asked == [OPS_POINT["point"]]


def test_judge_mode_can_overrule_a_keyword_hit():
    judge = FakeJudge(False)
    result = make_result()
    missed = missed_points(scenario(), answer_text(result), readable_answer(result), "judge", judge)
    assert len(missed) == 2 and len(judge.asked) == 2


def test_judge_error_falls_back_to_keyword():
    judge = FakeJudge(None)
    result = make_result()
    missed = missed_points(scenario(), answer_text(result), readable_answer(result), "judge", judge)
    assert missed == [OPS_POINT["point"]]


def test_quality_is_accuracy_times_clean_citations():
    assert quality(0.5, 0.1) == 0.45
    assert quality(0.8, 0.0) == 0.8


def test_row_quality_uses_the_row_hallucination_rate():
    result = make_result({"verified": 3, "fixed": 0, "rejected": 1})
    row = score_result(scenario([STATIC_POINT]), result, ({}, 1.0))
    assert row["quote_rejection_rate"] == 0.25 and row["unbacked_claims"] == 2
    assert row["hallucination_rate"] == 0.5 and row["accuracy"] == 1.0 and row["quality"] == 0.5


def test_point_judge_cost_is_kept_apart_from_answer_cost():
    judge = FakeJudge(True)
    row = score_result(scenario(), make_result(), ({}, 1.0), points="either", point_judge=judge)
    assert row["accuracy"] == 1.0 and row["judge_cost_usd"] == pytest.approx(0.001) and row["cost_usd"] == 0.002


def test_summary_has_quality():
    rows = [{"error": "", "accuracy": 0.5, "verified": 9, "fixed": 0, "rejected": 1, "claims": 1,
             "unsupported_claims": 0, "cost_usd": 0.01, "judge_cost_usd": 0.0, "latency_ms": 10}]
    assert summarize(rows)["quality"] == 0.45


def test_judge_covers_sends_point_and_answer(mock_llm, make_cfg):
    mock_llm.reply = "Yes."
    judge = Judge(make_cfg(id="judge"))
    assert judge.covers("static IP", "- Collect a static IP") is True
    messages = mock_llm.requests[0]["body"]["messages"]
    assert messages[0]["content"] == POINT_PROMPT and "Point: static IP" in messages[1]["content"]
    assert judge.calls == 1 and judge.cost_usd > 0


def test_judge_retries_a_rate_limit(mock_llm, make_cfg):
    mock_llm.reply = "no"
    mock_llm.faults = [{"status": 429, "retry_after": 1}]
    sleeps = []
    judge = Judge(make_cfg(), attempts=3, sleep=sleeps.append)
    assert judge.covers("p", "a") is False
    assert len(mock_llm.requests) == 2 and len(sleeps) == 1 and judge.errors == 0


def test_judge_stops_when_its_budget_is_used(mock_llm, make_cfg):
    mock_llm.reply = "yes"
    judge = Judge(make_cfg(), ledger=BudgetLedger(0.000001))
    assert judge.covers("p", "a") is None
    assert judge.skipped == 1 and mock_llm.requests == []


def test_run_eval_either_judges_only_missed_points(mock_llm, make_cfg, resources):
    mock_llm.reply = point_judge_reply("yes")
    judge = Judge(make_cfg(id="judge"))
    rows = run_eval([scenario()], make_cfg(), resources, today="2026-12-09", steps="draft", points="either",
                    point_judge=judge)
    assert rows[0]["accuracy"] == 1.0 and rows[0]["judge_cost_usd"] > 0
    assert len(judge_requests(mock_llm)) == 1


def test_run_eval_keyword_default_is_unchanged(mock_llm, make_cfg, resources):
    mock_llm.reply = point_judge_reply("yes")
    rows = run_eval([scenario()], make_cfg(), resources, today="2026-12-09", steps="draft")
    assert rows[0]["accuracy"] == 0.5 and judge_requests(mock_llm) == []


def test_run_eval_judge_mode_needs_a_judge(make_cfg, resources):
    with pytest.raises(ValueError, match="needs a judge"):
        run_eval([scenario()], make_cfg(), resources, points="judge")


def test_answers_file_round_trip(mock_llm, make_cfg, resources, tmp_path):
    mock_llm.reply = reply_with(GOOD_PLAN)
    rows = run_eval([scenario()], make_cfg(), resources, today="2026-12-09", steps="draft")
    rows.append({"id": "broken", "error": "LLMTimeout: slow", "answer": None})
    answers = load_answers(write_answers(rows, tmp_path / "answers.json"))
    assert list(answers) == ["s1"]
    assert answers["s1"].plan[0]["step"] == "Collect a static IP from each client"
    assert answers["s1"].citation_counts["verified"] == 1


def test_answers_file_keeps_queries_and_sources(mock_llm, make_cfg, resources, tmp_path):
    mock_llm.reply = reply_with(GOOD_PLAN)
    rows = run_eval([scenario()], make_cfg(), resources, today="2026-12-09", top_k=3, steps="draft")
    saved = json.loads(write_answers(rows, tmp_path / "answers.json").read_text(encoding="utf-8"))
    answer = saved[0]["answer"]
    assert answer["queries"] == [] and answer["topics"] == [] and len(answer["sources"]) == 3
