import csv
import json

import pytest
import yaml

from app.budget import BudgetLedger
from app.config import Limits, ModelConfig, load_steps
from app.evaluate import ModelPacers, load_scenarios
from app.optimize import Candidate, Search, missing_key, mixes, optimize, screen_set, write_report, write_selected
from app.pipeline import Resources
from tests.plan_replies import GOOD_NOT_ALLOWED, GOOD_PLAN, analysis_reply, reply_with, step_of, verdicts_reply

SCENARIOS = load_scenarios("eval/scenarios.jsonl")
STEPS = ("analyse", "draft")


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def smart_draft(scenarios):
    words = [k.split("|")[0] for s in scenarios for p in s["key_points"] for k in p["keywords"]]
    return json.dumps({"plan": [{"step": " ".join(words), "why": "w", "citations": GOOD_PLAN}],
                       "not_allowed": [{"what": "x", "alternative": "y", "citations": GOOD_NOT_ALLOWED}],
                       "open_questions": [{"question": "q", "why_unclear": "u"}]})


def reply_for(smart_models, scenarios):
    def reply(request):
        step = step_of(request)
        if step == "analyse":
            return analysis_reply(["static ip api key"])
        if step == "check":
            return verdicts_reply(True, True)
        if request["body"]["model"] in smart_models:
            return smart_draft(scenarios)
        return reply_with(GOOD_PLAN)
    return reply


def model(mock_llm, model_id, price, key_env=""):
    return ModelConfig(id=model_id, api="openai", base_url=mock_llm.url + "/v1", api_key_env=key_env, model=model_id,
                       price_input=price, price_output=price, limits=Limits(timeout_s=5))


def make_search(resources, budget=5.0, out=None):
    options = {"today": "2026-12-10", "top_k": 12, "steps": STEPS, "mode": "topics", "points": "keyword",
               "attempts": 1}
    return Search(resources, BudgetLedger(budget), ModelPacers(0), options, out=out)


def by_outcome(search):
    return [(t["candidate"].split()[-1], t["stage"], t["outcome"]) for t in search.trials]


def test_screen_set_takes_turns_between_categories():
    picked = screen_set(SCENARIOS, 4)
    assert [s["category"] for s in picked] == ["plan", "unsettled", "not_allowed", "amended"]
    assert len(screen_set(SCENARIOS[:2], 5)) == 2


def test_missing_key(monkeypatch):
    cfg = ModelConfig("a", "openai", "http://x", "NO_SUCH_KEY_FOR_TEST", "m", 1, 1, Limits())
    monkeypatch.delenv("NO_SUCH_KEY_FOR_TEST", raising=False)
    assert missing_key(cfg) == "NO_SUCH_KEY_FOR_TEST is not set"
    monkeypatch.setenv("NO_SUCH_KEY_FOR_TEST", "k")
    assert missing_key(cfg) == ""
    assert missing_key(ModelConfig("b", "openai", "http://x", "", "m", 1, 1, Limits())) == ""


def fake(model_id, quality, cost):
    cfg = ModelConfig(model_id, "openai", "http://x", "", "m", 1, 1, Limits())
    cand = Candidate({step: cfg for step in STEPS})
    cand.trial = {"quality": quality, "cost_per_answer_usd": cost, "errors": 0}
    return cand


def test_mixes_give_the_cheap_steps_to_the_cheapest_kept_model():
    cheap, mid, big = fake("cheap", 0.7, 0.001), fake("mid", 0.7, 0.002), fake("big", 0.9, 0.005)
    found = mixes([cheap, mid, big], STEPS)
    assert [c.name for c in found] == ["analyse=cheap draft=big"]
    assert mixes([big], STEPS) == [] and mixes([cheap, big], ("draft",)) == []


def test_picks_cheapest_model_that_meets_the_bar(mock_llm, resources, tmp_path, monkeypatch):
    monkeypatch.delenv("NO_SUCH_KEY_FOR_TEST", raising=False)
    scenarios = SCENARIOS[:3]
    mock_llm.reply = reply_for({"mid", "big"}, scenarios)
    models = [model(mock_llm, "big", 3.0), model(mock_llm, "weak", 0.1), model(mock_llm, "mid", 1.0),
              model(mock_llm, "nokey", 0.01, "NO_SUCH_KEY_FOR_TEST")]
    search = make_search(resources, out=tmp_path / "optimize.csv")
    chosen, met = optimize(scenarios, models, STEPS, 0.8, search, screen_size=2)
    assert met and chosen.name == "analyse=mid draft=mid"
    assert by_outcome(search) == [("draft=nokey", "skipped", "not run"), ("draft=weak", "screen", "dropped"),
                                  ("draft=mid", "screen", "kept"), ("draft=big", "screen", "dropped"),
                                  ("draft=mid", "full", "chosen")]
    assert "already met min quality" in search.trials[3]["reason"]
    assert chosen.trial["scenarios"] == 3 and chosen.trial["quality"] >= 0.8
    rows = list(csv.DictReader(open(tmp_path / "optimize.csv", encoding="utf-8")))
    assert [r["stage"] for r in rows] == ["skipped", "screen", "screen", "screen", "full"]


def test_full_stage_reuses_screen_answers(mock_llm, resources):
    scenarios = SCENARIOS[:3]
    mock_llm.reply = reply_for({"mid"}, scenarios)
    search = make_search(resources)
    optimize(scenarios, [model(mock_llm, "mid", 1.0)], STEPS, 0.8, search, screen_size=2)
    analysed = [r for r in mock_llm.requests if step_of(r) == "analyse"]
    assert len(analysed) == 3


def test_best_quality_is_chosen_when_nothing_meets_the_bar(mock_llm, resources):
    scenarios = SCENARIOS[:2]
    mock_llm.reply = reply_for(set(), scenarios)
    search = make_search(resources)
    chosen, met = optimize(scenarios, [model(mock_llm, "a", 2.0), model(mock_llm, "b", 1.0)], STEPS, 0.8, search,
                           screen_size=1)
    assert not met and chosen.name == "analyse=b draft=b"
    assert "picked the best quality" in chosen.trial["reason"]


def test_budget_is_never_passed_and_search_stops(mock_llm, resources):
    scenarios = SCENARIOS[:2]
    mock_llm.reply = reply_for({"a", "b"}, scenarios)
    search = make_search(resources, budget=0.05)
    chosen, met = optimize(scenarios, [model(mock_llm, "a", 20.0), model(mock_llm, "b", 30.0)], STEPS, 0.8, search,
                           screen_size=2)
    assert search.ledger.spent_usd <= 0.05 and search.ledger.refused > 0
    assert search.stopped
    outcomes = [t["outcome"] for t in search.trials]
    assert "stopped" in outcomes
    assert chosen is None or chosen.trial["outcome"] == "chosen"


def test_nothing_to_run_returns_none(resources, monkeypatch):
    monkeypatch.delenv("NO_SUCH_KEY_FOR_TEST", raising=False)
    cfg = ModelConfig("a", "openai", "http://127.0.0.1:9", "NO_SUCH_KEY_FOR_TEST", "m", 1, 1, Limits())
    search = make_search(resources)
    assert optimize(SCENARIOS[:2], [cfg], STEPS, 0.8, search) == (None, False)
    assert search.trials[0]["reason"] == "NO_SUCH_KEY_FOR_TEST is not set"


def test_selected_file_loads_as_steps(tmp_path):
    cand = fake("mid", 0.85, 0.002)
    cand.trial.update({"stage": "full", "scenarios": 20, "accuracy": 0.9, "hallucination_rate": 0.05})
    path = write_selected(cand, True, 0.8, "topics", "2026-12-10", tmp_path / "selected.yaml")
    models = {"mid": cand.steps["draft"]}
    assert load_steps(path, models) == {"analyse": "mid", "draft": "mid"}
    info = yaml.safe_load(path.read_text(encoding="utf-8"))["optimize"]
    assert info["met_min_quality"] is True and info["quality"] == 0.85


def test_report_has_every_column(tmp_path):
    path = write_report([{"candidate": "x"}], tmp_path / "r.csv")
    header = path.read_text(encoding="utf-8").splitlines()[0]
    for name in ("quality", "hallucination_rate", "cost_per_answer_usd", "latency_p50_ms", "latency_p95_ms",
                 "stage", "reason", "repaired", "rejected"):
        assert name in header
