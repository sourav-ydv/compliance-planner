import csv
import json

import pytest

from app.evaluate import (Judge, ModelPacers, TokenPacer, answer_text, run_one, category_checks, check_claims, has_keyword, load_scenarios,
                          missed_points, normalize, percentile, quote_supports, run_eval, score_result,
                          select_scenarios, summarize, word_weights, write_csv)
from app.config import Limits
from app.pipeline import PlanResult, Resources
from tests.plan_replies import (DOC_03, DOC_12, GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, STATIC_IP_QUOTE, analysis_reply,
                                chain_replies, citation, reply_with, verdicts_reply)

DOC_09 = "09_NSE_2025-11-03_Retail-Algo-FAQ.pdf"
DOC_10 = "10_NSE_2025-04-29_Trading-Software-Circular.pdf"
DOC_11 = "11_NSE_2026-04-30_Trading-Software-Circular.pdf"
API_IS_ALGO_QUOTE = "all orders received via API from clients are considered Algo orders and require appropriate tagging"
BASKET_CLAIM = "Allowing clients to place basket orders for unregistered algos through client APIs"
STATIC_IP_CLAIM = "Collect a static IP from each client and map it to the API key"
PENALTY_QUOTE = "Rs. 5,000/- per client, subject to maximum penalty of Rs. 1 lakh"


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


@pytest.fixture(scope="module")
def weights(resources):
    return word_weights(resources.corpus)


def make_result(plan=(), not_allowed=(), open_questions=(), counts=None):
    return PlanResult(list(plan), list(not_allowed), list(open_questions), 100, 50, 0.002, 1500, "m1",
                      counts or {"verified": 0, "fixed": 0, "rejected": 0})


def scenario(**over):
    base = {"id": "s1", "scenario": SCENARIO, "category": "plan", "expect_not_allowed": False, "expect_open_questions": False,
            "in_force_documents": [], "key_points": [{"point": "static IP", "keywords": ["static ip", "api key"]},
                                                     {"point": "threshold", "keywords": ["10 ops|10 orders"]}]}
    base.update(over)
    return base


def test_keyword_ignores_case_and_hyphens():
    text = normalize("Only Tech‑savvy clients get a Static-IP")
    assert has_keyword(text, "tech savvy") and has_keyword(text, "static ip")


def test_keyword_matches_start_of_word_only():
    text = normalize("Registration stops at the limit")
    assert has_keyword(text, "regist")
    assert not has_keyword(text, "ops")


def test_keyword_alternatives():
    assert has_keyword(normalize("no more than 10 orders per second"), "10 ops|10 orders")


def test_missed_points_lists_only_missing():
    text = normalize("Map the static IP to the API key")
    assert missed_points(scenario(), text) == ["threshold"]


def test_answer_text_covers_all_sections():
    result = make_result([{"step": "alpha", "why": "beta"}], [{"what": "gamma", "alternative": "delta"}],
                         [{"question": "epsilon", "why_unclear": "zeta"}])
    text = answer_text(result)
    assert all(word in text for word in ("alpha", "beta", "gamma", "delta", "epsilon", "zeta"))


def test_category_checks_fail_when_lists_are_empty():
    s = scenario(expect_not_allowed=True, expect_open_questions=True)
    assert category_checks(s, make_result()) == {"not_allowed_present": False, "open_questions_present": False}


def test_amended_check_needs_in_force_document():
    s = scenario(in_force_documents=[DOC_11])
    old_only = make_result([{"step": "x", "citations": [citation(DOC_10, 33, "q")]}])
    new = make_result([{"step": "x", "citations": [citation(DOC_10, 33, "q"), citation(DOC_11, 40, "q")]}])
    assert category_checks(s, old_only) == {"cites_in_force_document": False}
    assert category_checks(s, new) == {"cites_in_force_document": True}


def test_score_counts_points_and_checks(weights):
    s = scenario(expect_open_questions=True)
    result = make_result([{"step": "Map each static IP to the API key", "why": "",
                           "citations": [citation(DOC_03, 2, STATIC_IP_QUOTE)]}],
                         counts={"verified": 1, "fixed": 0, "rejected": 2})
    row = score_result(s, result, weights)
    assert row["points_hit"] == 1 and row["failed_checks"] == ["open_questions_present"]
    assert row["accuracy"] == pytest.approx(1 / 3, abs=1e-3)
    assert row["rejected"] == 2 and row["cost_usd"] == 0.002


def test_matching_quote_supports_claim(weights):
    assert quote_supports(STATIC_IP_CLAIM, STATIC_IP_QUOTE, weights)


def test_basket_claim_with_api_quote_is_flagged(weights):
    assert not quote_supports(BASKET_CLAIM, API_IS_ALGO_QUOTE, weights)


def test_unrelated_quote_is_flagged(weights):
    assert not quote_supports(STATIC_IP_CLAIM, PENALTY_QUOTE, weights)


def test_claim_without_citations_is_unsupported(weights):
    result = make_result([{"step": "Do something", "why": "", "citations": []}],
                         [{"what": BASKET_CLAIM, "citations": [citation(DOC_09, 3, API_IS_ALGO_QUOTE)]}])
    claims, unsupported, flagged = check_claims(result, weights)
    assert (claims, unsupported) == (2, 2)
    assert len(flagged) == 1 and "basket" in flagged[0]


def test_one_good_citation_is_enough(weights):
    item = {"step": STATIC_IP_CLAIM, "why": "", "citations": [citation(DOC_12, 2, PENALTY_QUOTE),
                                                            citation(DOC_03, 2, STATIC_IP_QUOTE)]}
    claims, unsupported, flagged = check_claims(make_result([item]), weights)
    assert (claims, unsupported, len(flagged)) == (1, 0, 1)


def test_summary_rates_and_latency():
    rows = [{"error": "", "accuracy": 1.0, "verified": 3, "fixed": 1, "rejected": 1, "claims": 4,
             "unsupported_claims": 1, "cost_usd": 0.01, "judge_cost_usd": 0.0, "latency_ms": 1000},
            {"error": "", "accuracy": 0.5, "verified": 4, "fixed": 0, "rejected": 1, "claims": 4,
             "unsupported_claims": 0, "cost_usd": 0.03, "judge_cost_usd": 0.0, "latency_ms": 3000},
            {"error": "LLMTimeout: slow", "accuracy": 0.0, "verified": 0, "fixed": 0, "rejected": 0, "claims": 0,
             "unsupported_claims": 0, "cost_usd": 0.0, "judge_cost_usd": 0.0, "latency_ms": 0}]
    s = summarize(rows)
    assert s["errors"] == 1 and s["accuracy"] == 0.5
    assert s["hallucination_rate"] == 0.2 and s["unsupported_claim_rate"] == 0.125
    assert s["cost_per_answer_usd"] == 0.02 and s["latency_mean_ms"] == 2000 and s["latency_p95_ms"] == 3000


def test_percentile_nearest_rank():
    assert percentile(list(range(1, 21)), 95) == 19
    assert percentile([], 95) == 0


def test_pacer_without_limit_never_waits():
    clock = FakeClock()
    pacer = TokenPacer(None, clock=clock, sleep=clock.sleep)
    pacer.record(50000)
    assert pacer.wait_for(50000) == 0 and clock.sleeps == []


def test_pacer_first_call_does_not_wait():
    clock = FakeClock()
    pacer = TokenPacer(8000, clock=clock, sleep=clock.sleep)
    assert pacer.wait_for(6400) == 0


def test_pacer_waits_until_old_tokens_leave_window():
    clock = FakeClock()
    pacer = TokenPacer(8000, clock=clock, sleep=clock.sleep)
    pacer.record(6400)
    clock.now = 10
    assert pacer.wait_for(6400) == 50
    assert clock.now == 60 and pacer.in_window() == 0


def test_pacer_allows_calls_that_fit():
    clock = FakeClock()
    pacer = TokenPacer(8000, clock=clock, sleep=clock.sleep)
    pacer.record(3000)
    assert pacer.wait_for(4000) == 0


def test_pacer_waits_for_oldest_entries_one_by_one():
    clock = FakeClock()
    pacer = TokenPacer(8000, clock=clock, sleep=clock.sleep)
    pacer.record(4000)
    clock.now = 20
    pacer.record(4000)
    clock.now = 30
    assert pacer.wait_for(4000) == 30
    assert pacer.in_window() == 4000


def test_select_by_ids_and_limit():
    items = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    assert [s["id"] for s in select_scenarios(items, ids=["c", "a"])] == ["a", "c"]
    assert [s["id"] for s in select_scenarios(items, limit=2)] == ["a", "b"]


def test_select_unknown_id_raises():
    with pytest.raises(ValueError):
        select_scenarios([{"id": "a"}], ids=["zzz"])


def test_write_csv(tmp_path, weights):
    row = score_result(scenario(), make_result(), weights)
    path = write_csv([row], tmp_path / "out" / "eval.csv")
    with open(path, encoding="utf-8") as f:
        read = list(csv.DictReader(f))
    assert read[0]["id"] == "s1" and read[0]["missed_points"] == "static IP | threshold"


def test_run_eval_scores_each_scenario(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED)
    scenarios = load_scenarios("eval/scenarios.jsonl")[:2]
    rows = run_eval(scenarios, make_cfg(), resources, today="2026-12-08")
    assert [r["id"] for r in rows] == [s["id"] for s in scenarios]
    assert all(r["error"] == "" and r["verified"] == 2 for r in rows)


def test_run_eval_records_errors_and_continues(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    mock_llm.faults = [{"status": 500}] * 3
    rows = run_eval(load_scenarios("eval/scenarios.jsonl")[:2], make_cfg(), resources, today="2026-12-08",
                    steps="draft", sleep=lambda s: None)
    assert rows[0]["error"].startswith("LLMServerError") and rows[0]["accuracy"] == 0.0
    assert rows[1]["error"] == ""


def test_run_eval_retries_server_errors(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    mock_llm.faults = [{"status": 500}, {"status": 503}]
    waits = []
    rows = run_eval(load_scenarios("eval/scenarios.jsonl")[:1], make_cfg(), resources, today="2026-12-08",
                    steps="draft", sleep=waits.append)
    assert rows[0]["error"] == "" and len(mock_llm.requests) == 3 and len(waits) == 2


def test_run_eval_retries_connection_errors(mock_llm, make_cfg, resources):
    mock_llm.stop()
    waits = []
    rows = run_eval(load_scenarios("eval/scenarios.jsonl")[:1], make_cfg(), resources, today="2026-12-08",
                    steps="draft", sleep=waits.append)
    assert rows[0]["error"].startswith("LLMConnectionError") and len(waits) == 2


def test_run_eval_can_turn_retries_off(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    mock_llm.faults = [{"status": 500}]
    rows = run_eval(load_scenarios("eval/scenarios.jsonl")[:1], make_cfg(), resources, today="2026-12-08",
                    steps="draft", attempts=1)
    assert rows[0]["error"].startswith("LLMServerError") and len(mock_llm.requests) == 1


def test_run_eval_records_bad_json_as_error(mock_llm, make_cfg, resources):
    mock_llm.reply = "not json"
    rows = run_eval(load_scenarios("eval/scenarios.jsonl")[:1], make_cfg(), resources, today="2026-12-08")
    assert rows[0]["error"].startswith("BadModelOutput")


def test_run_eval_paces_by_tokens(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    clock = FakeClock()
    pacer = ModelPacers(8000, clock=clock, sleep=clock.sleep)
    rows = run_eval(load_scenarios("eval/scenarios.jsonl")[:3], make_cfg(), resources, pacer=pacer, today="2026-12-08",
                    steps="draft")
    assert len(clock.sleeps) == 1
    assert pacer.tokens["m1"] == sum(r["input_tokens"] + r["output_tokens"] for r in rows)


def test_run_eval_delay_between_calls(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    clock = FakeClock()
    run_eval(load_scenarios("eval/scenarios.jsonl")[:3], make_cfg(), resources, today="2026-12-08", delay_s=2,
             sleep=clock.sleep)
    assert clock.sleeps == [2, 2]


def test_judge_verdict_replaces_word_overlap(mock_llm, make_cfg, resources, weights):
    def reply(request):
        system = json.dumps(request["body"]["messages"])
        return "no" if "You check citations" in system else reply_with(GOOD_PLAN)

    mock_llm.reply = reply
    judge = Judge(make_cfg())
    rows = run_eval([scenario(key_points=[{"point": "p", "keywords": ["static ip"]}])], make_cfg(), resources,
                    today="2026-12-08", judge=judge)
    assert rows[0]["unsupported_claims"] == 1 and rows[0]["moved"] == 1 and rows[0]["judge_cost_usd"] > 0
    assert judge.cfg.limits.max_output_tokens == 512


def test_expected_answers_score_full_marks(weights):
    for s in load_scenarios("eval/scenarios.jsonl"):
        plan = [{"step": p["point"], "why": "", "citations": s["citations"]} for p in s["key_points"]]
        result = make_result(plan, s["not_allowed"], s["open_questions"])
        row = score_result(s, result, weights)
        assert row["accuracy"] == 1.0, (s["id"], row["missed_points"], row["failed_checks"])


def test_full_eval_against_mock_does_not_crash(mock_llm, make_cfg, resources):
    mock_llm.reply = reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED)
    scenarios = load_scenarios("eval/scenarios.jsonl")
    rows = run_eval(scenarios, make_cfg(), resources, today="2026-12-08")
    summary = summarize(rows)
    assert summary["scenarios"] == len(scenarios) >= 20 and summary["errors"] == 0
    assert 0 < summary["accuracy"] < 1


def chain_reply():
    return chain_replies(analysis_reply(["static ip api key"]), reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED),
                         verdicts_reply(False, True))


def test_model_pacers_keep_separate_budgets(make_cfg):
    clock = FakeClock()
    pacers = ModelPacers(None, clock=clock, sleep=clock.sleep)
    small = make_cfg(id="small", limits=Limits(tokens_per_minute=8000))
    big = make_cfg(id="big", limits=Limits(tokens_per_minute=8000))
    pacers.record(big, 7000)
    assert pacers.wait_for(small, 7000) == 0
    assert pacers.wait_for(big, 7000) == 60


def test_model_pacers_override_and_off(make_cfg):
    clock = FakeClock()
    cfg = make_cfg(limits=Limits(tokens_per_minute=8000))
    off = ModelPacers(0, clock=clock, sleep=clock.sleep)
    off.record(cfg, 50000)
    assert off.wait_for(cfg, 50000) == 0
    tight = ModelPacers(1000, clock=clock, sleep=clock.sleep)
    tight.record(cfg, 900)
    assert tight.wait_for(cfg, 900) == 60


def test_full_chain_row_has_step_status_and_removed(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_reply()
    rows = run_eval(load_scenarios("eval/scenarios.jsonl")[:1], make_cfg(), resources, today="2026-12-08")
    assert rows[0]["step_status"] == "analyse=ok draft 1=ok check=ok"
    assert rows[0]["removed"] == 1 and rows[0]["error"] == ""


def test_full_chain_on_one_model_paces_every_call(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_reply()
    clock = FakeClock()
    cfg = make_cfg(limits=Limits(timeout_s=2, tokens_per_minute=4000))
    pacer = ModelPacers(None, clock=clock, sleep=clock.sleep)
    run_eval(load_scenarios("eval/scenarios.jsonl")[:2], cfg, resources, pacer=pacer, today="2026-12-08")
    assert len(mock_llm.requests) == 6 and len(clock.sleeps) >= 2


def test_small_steps_on_another_model_wait_less(mock_llm, make_cfg, resources):
    mock_llm.reply = chain_reply()
    limits = Limits(timeout_s=2, tokens_per_minute=8000)
    one = make_cfg(limits=limits)
    split = {"analyse": make_cfg(id="small", limits=limits), "draft": one, "check": make_cfg(id="small", limits=limits)}
    waits = []
    for models in (one, split):
        clock = FakeClock()
        run_eval(load_scenarios("eval/scenarios.jsonl")[:3], models, resources,
                 pacer=ModelPacers(None, clock=clock, sleep=clock.sleep), today="2026-12-08")
        waits.append(clock.now)
    assert waits[1] < waits[0]


def test_judge_shares_the_model_pacers(mock_llm, make_cfg, resources):
    def reply(request):
        system = json.dumps(request["body"]["messages"])
        return "yes" if "You check citations" in system else reply_with(GOOD_PLAN)

    mock_llm.reply = reply
    clock = FakeClock()
    pacer = ModelPacers(100000, clock=clock, sleep=clock.sleep)
    judge = Judge(make_cfg(id="judge"), pacer)
    run_eval([scenario()], make_cfg(), resources, pacer=pacer, today="2026-12-08", judge=judge, steps="draft")
    assert set(pacer.pacers) == {"m1", "judge"}


def test_model_pacers_add_up_waiting_time(make_cfg):
    clock = FakeClock()
    pacers = ModelPacers(1000, clock=clock, sleep=clock.sleep)
    cfg = make_cfg()
    pacers.record(cfg, 900)
    pacers.wait_for(cfg, 900)
    assert pacers.waited_s == 60


def test_latency_leaves_out_pacing_waits(monkeypatch, resources):
    class WaitingPacer:
        waited_s = 0.0

    pacer = WaitingPacer()

    def slow_plan(*args, **kwargs):
        pacer.waited_s += 40.0
        return PlanResult([], [], [], 10, 10, 0.001, 48000, "m1",
                          {"verified": 0, "fixed": 0, "rejected": 0, "removed": 0})

    monkeypatch.setattr("app.evaluate.run_plan", slow_plan)
    scenario = {"id": "s1", "scenario": SCENARIO, "key_points": [{"point": "static ip", "keywords": ["static ip"]}]}
    row = run_one(scenario, {}, resources, word_weights(resources.corpus), pacer, "2026-12-09", 8, ("draft",), None)
    assert row["latency_ms"] == 8000
