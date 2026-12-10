import csv
import json

import pytest
import yaml

from app.budget import BudgetLedger
from app.config import Limits, ModelConfig
from app.evaluate import ModelPacers, load_scenarios, run_eval
from app.guard import Guard
from app.llm import LLMRateLimited
from app.optimize import Candidate, Search, choose, optimize, selected_is_valid, write_selected
from app.pipeline import Resources, run_plan
from scripts.optimize import save_selected
from tests.plan_replies import GOOD_PLAN, SCENARIO, chain_replies, reply_with, step_of, verdicts_reply

SCENARIOS = load_scenarios("eval/scenarios.jsonl")
DAY_TEXT = ("Rate limit reached for model `openai/gpt-oss-120b` in organization `org_abc123` on tokens per day "
            "(TPD): Limit 200000, Used 199500, Requested 3687. Please try again in 26m32.4s.")
DAY_LIMIT = {"status": 429, "retry_after": 1592, "message": DAY_TEXT}
TOPICS = json.dumps({"topics": [{"topic": f"topic {n}", "queries": [f"static ip query {n}"]} for n in range(1, 5)]})


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def cfg(mock_llm, model_id="m1", price=1.0):
    return ModelConfig(id=model_id, api="openai", base_url=mock_llm.url + "/v1", api_key_env="", model=model_id,
                       price_input=price, price_output=price, limits=Limits(timeout_s=2))


def chain():
    return chain_replies(TOPICS, reply_with(GOOD_PLAN), verdicts_reply(True))


def test_daily_limit_stops_the_topic_loop_and_keeps_the_steps(mock_llm, resources):
    mock_llm.reply = chain()
    mock_llm.faults = [None, DAY_LIMIT]
    with pytest.raises(LLMRateLimited) as info:
        run_plan(SCENARIO, cfg(mock_llm), resources, today="2026-12-10", steps="analyse,draft", mode="topics",
                 guard=Guard(attempts=3, sleep=lambda s: None))
    assert len(mock_llm.requests) == 2
    status = {s["step"]: s["status"] for s in info.value.steps}
    assert status == {"analyse": "ok", "draft 1": "failed", "draft 2": "skipped", "draft 3": "skipped",
                      "draft 4": "skipped"}


def test_minute_limit_is_retried_and_the_answer_survives(mock_llm, resources):
    mock_llm.reply = chain()
    mock_llm.faults = [None, {"status": 429, "retry_after": 2, "message": "tokens per minute (TPM)"}]
    sleeps = []
    result = run_plan(SCENARIO, cfg(mock_llm), resources, today="2026-12-10", steps="analyse,draft", mode="topics",
                      guard=Guard(attempts=3, sleep=sleeps.append))
    assert result.plan and len(sleeps) == 1 and 2 <= sleeps[0] <= 3
    assert result.steps[1]["retries"] == 1


def test_rate_limited_call_books_no_tokens(mock_llm, resources):
    mock_llm.reply = chain()
    mock_llm.faults = [{"status": 429, "retry_after": 1, "message": "tokens per minute (TPM)"}]
    pacer = ModelPacers(8000)
    result = run_plan(SCENARIO, cfg(mock_llm), resources, today="2026-12-10", steps="draft", mode="single",
                      pacer=pacer, guard=Guard(attempts=2, sleep=lambda s: None))
    assert pacer.tokens["m1"] == result.input_tokens + result.output_tokens


def test_eval_row_shows_type_steps_and_hides_the_org_id(mock_llm, resources):
    mock_llm.reply = chain()
    mock_llm.faults = [None, DAY_LIMIT]
    rows = run_eval(SCENARIOS[:1], cfg(mock_llm), resources, today="2026-12-10", steps=("analyse", "draft"),
                    mode="topics", sleep=lambda s: None)
    row = rows[0]
    assert row["error_type"] == "LLMRateLimited" and row["daily_limit"]
    assert "tokens per day" in row["error"] and "org_abc123" not in row["error"]
    assert row["error_steps"][0].startswith("draft 1 failed: LLMRateLimited: 429")
    assert "draft 2 skipped" in row["error_steps"][1]


def test_timeout_shows_up_as_the_error(mock_llm, resources):
    mock_llm.reply = chain()
    mock_llm.faults = [{"sleep": 3}] * 4
    rows = run_eval(SCENARIOS[:1], cfg(mock_llm), resources, today="2026-12-10", steps=("draft",), mode="single",
                    attempts=2, sleep=lambda s: None)
    assert rows[0]["error_type"] == "LLMTimeout" and "timed out after 2" in rows[0]["error"]


def make_search(resources, out=None):
    options = {"today": "2026-12-10", "top_k": 12, "steps": ("analyse", "draft"), "mode": "topics",
               "points": "keyword", "attempts": 2}
    return Search(resources, BudgetLedger(5.0), ModelPacers(0), options, progress=None, out=out)


def test_errors_are_written_and_errored_scenarios_rerun_in_full(mock_llm, resources, tmp_path):
    mock_llm.reply = chain()
    mock_llm.faults = [None] + [{"status": 400, "message": "bad request"}] * 4
    lines = []
    search = make_search(resources, tmp_path / "optimize.csv")
    search.progress = lines.append
    chosen, _ = optimize(SCENARIOS[:2], [cfg(mock_llm)], ("analyse", "draft"), 0.99, search, screen_size=1)
    screen, full = search.trials
    assert screen["outcome"] == "errors" and screen["failed_scenarios"] == SCENARIOS[0]["id"]
    assert full["errors"] == 0 and full["scenarios"] == 2
    assert chosen.trial is full and full["outcome"] == "chosen"
    errors = list(csv.DictReader(open(tmp_path / "optimize_errors.csv", encoding="utf-8")))
    assert errors[0]["scenario"] == SCENARIOS[0]["id"] and errors[0]["error_type"] == "LLMBadResponse"
    assert "draft 1 failed" in errors[0]["steps"]
    assert any("ERROR LLMBadResponse" in line for line in lines)
    report = list(csv.DictReader(open(tmp_path / "optimize.csv", encoding="utf-8")))
    assert report[0]["failed_scenarios"] == SCENARIOS[0]["id"] and int(report[1]["tokens"]) > 0


def test_daily_limit_stops_the_search(mock_llm, resources, tmp_path):
    mock_llm.reply = chain()
    mock_llm.faults = [None, DAY_LIMIT, DAY_LIMIT, DAY_LIMIT]
    search = make_search(resources, tmp_path / "optimize.csv")
    chosen, met = optimize(SCENARIOS[:2], [cfg(mock_llm, "a"), cfg(mock_llm, "b", 2.0)], ("analyse", "draft"), 0.8,
                           search, screen_size=1)
    assert chosen is None and not met
    assert search.stop_reason == "the provider's daily limit was reached"
    assert [t["outcome"] for t in search.trials] == ["stopped", "not run"]


def fake(model_id, quality, errors, stage="full"):
    model = ModelConfig(model_id, "openai", "http://x", "", "m", 1, 1, Limits())
    cand = Candidate({"draft": model})
    cand.trial = {"quality": quality, "cost_per_answer_usd": 0.01, "errors": errors, "stage": stage,
                  "scenarios": 6, "failed_scenarios": "ex1" if errors else "", "outcome": "kept",
                  "accuracy": quality, "hallucination_rate": 0.0}
    return cand


def test_a_clean_run_beats_a_better_run_with_errors():
    broken, ok = fake("broken", 0.9, 1), fake("ok", 0.5, 0)
    pick, met = choose([broken, ok], [broken, ok], 0.8, None)
    assert pick is ok and not met
    assert broken.trial["outcome"] == "errors" and "1 of 6 scenarios failed" in broken.trial["reason"]


def test_only_errored_runs_give_outcome_errors():
    broken = fake("broken", 0.4, 3)
    pick, _ = choose([broken], [broken], 0.8, None)
    assert pick is broken and pick.trial["outcome"] == "errors"
    assert "least bad" in pick.trial["reason"]


class Args:
    min_quality = 0.8


def test_errored_pick_keeps_a_valid_selected_file(tmp_path, capsys):
    path = tmp_path / "selected.yaml"
    write_selected(fake("good", 0.74, 0), False, 0.8, "topics", "2026-12-10", path)
    before = path.read_text(encoding="utf-8")
    save_selected(fake("broken", 0.27, 3), False, Args, {"mode": "topics", "today": "2026-12-10"}, path)
    assert path.read_text(encoding="utf-8") == before
    assert "NOT writing" in capsys.readouterr().out


def test_errored_pick_is_written_with_a_warning_when_nothing_valid_exists(tmp_path, capsys):
    path = tmp_path / "selected.yaml"
    save_selected(fake("broken", 0.27, 3), False, Args, {"mode": "topics", "today": "2026-12-10"}, path)
    info = yaml.safe_load(path.read_text(encoding="utf-8"))["optimize"]
    assert info["errors"] == 3 and not selected_is_valid(path)
    assert "WARNING" in capsys.readouterr().out
