import csv
import json

import pytest
import yaml

from app.pipeline import Resources
from scripts.run_eval import main, pick_ids, report_name, side_paths
from tests.plan_replies import GOOD_NOT_ALLOWED, GOOD_PLAN, reply_with


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def write_config(tmp_path, mock_llm, tokens_per_minute=None):
    limits = {"timeout_s": 2}
    if tokens_per_minute:
        limits["tokens_per_minute"] = tokens_per_minute
    model = {"id": "mock", "api": "openai", "base_url": mock_llm.url + "/v1", "api_key_env": "", "model": "fake",
             "price_per_million_tokens": {"input": 1, "output": 2}, "limits": limits}
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump({"models": [model]}), encoding="utf-8")
    return str(path)


def read_rows(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def run(tmp_path, mock_llm, resources, *extra):
    out = tmp_path / "eval.csv"
    args = ["--model", "mock", "--models-file", write_config(tmp_path, mock_llm), "--out", str(out),
            "--today", "2026-12-08", *extra]
    return main(args, resources=resources), out


def test_pick_ids():
    assert pick_ids("a, b,,c") == ["a", "b", "c"]
    assert pick_ids(None) is None


def test_limit_runs_first_scenarios(tmp_path, mock_llm, resources, capsys):
    mock_llm.reply = reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED)
    code, out = run(tmp_path, mock_llm, resources, "--limit", "2")
    assert code == 0
    assert [r["id"] for r in read_rows(out)] == ["ex1_broker_client_python", "ex2_ra_black_box_multi_broker"]
    printed = capsys.readouterr().out
    assert "accuracy=" in printed and "hallucination_rate=" in printed and "latency_p95=" in printed


def test_ids_pick_scenarios(tmp_path, mock_llm, resources):
    mock_llm.reply = reply_with(GOOD_PLAN)
    code, out = run(tmp_path, mock_llm, resources, "--ids", "am_market_orders_nnf,ex3_unregistered_fintech_shared_key")
    assert code == 0
    assert [r["id"] for r in read_rows(out)] == ["ex3_unregistered_fintech_shared_key", "am_market_orders_nnf"]


def test_unknown_id_is_reported(tmp_path, mock_llm, resources, capsys):
    code, _ = run(tmp_path, mock_llm, resources, "--ids", "nope")
    assert code == 1 and "unknown scenario ids" in capsys.readouterr().err


def test_unknown_model_is_reported(tmp_path, mock_llm, resources, capsys):
    code = main(["--model", "nope", "--models-file", write_config(tmp_path, mock_llm)], resources=resources)
    assert code == 1 and "ConfigError" in capsys.readouterr().err


def test_model_errors_become_rows(tmp_path, mock_llm, resources, capsys):
    mock_llm.reply = reply_with(GOOD_PLAN)
    mock_llm.faults = [{"status": 401}]
    code, out = run(tmp_path, mock_llm, resources, "--limit", "2", "--steps", "draft")
    rows = read_rows(out)
    assert code == 0
    assert rows[0]["error"].startswith("LLMAuthError") and rows[1]["error"] == ""
    assert "ERROR ex1_broker_client_python" in capsys.readouterr().out


def test_tokens_per_minute_comes_from_config(tmp_path, mock_llm, resources, capsys):
    mock_llm.reply = reply_with(GOOD_PLAN)
    out = tmp_path / "eval.csv"
    args = ["--model", "mock", "--models-file", write_config(tmp_path, mock_llm, 1000000), "--out", str(out),
            "--limit", "1"]
    assert main(args, resources=resources) == 0
    assert "tokens_per_minute=from config" in capsys.readouterr().out


def test_steps_option_runs_draft_only(tmp_path, mock_llm, resources, capsys):
    mock_llm.reply = reply_with(GOOD_PLAN)
    code, out = run(tmp_path, mock_llm, resources, "--limit", "1", "--steps", "draft")
    assert code == 0 and "steps: draft=mock" in capsys.readouterr().out
    assert len(mock_llm.requests) == 1 and read_rows(out)[0]["step_status"] == "draft=ok"


def test_report_name_shows_models_and_steps(make_cfg):
    small, big = make_cfg(id="small"), make_cfg(id="big")
    models = {"analyse": small, "draft": big, "check": small}
    assert report_name(models, ("draft",)) == "eval_big_draft.csv"
    assert report_name(models, ("analyse", "draft", "check")) == "eval_big_analyse-draft-check.csv"


def test_full_chain_is_the_default(tmp_path, mock_llm, resources, capsys):
    mock_llm.reply = reply_with(GOOD_PLAN)
    code, out = run(tmp_path, mock_llm, resources, "--limit", "1")
    assert code == 0 and "steps: analyse=mock draft=mock check=mock" in capsys.readouterr().out
    assert read_rows(out)[0]["step_status"] == "analyse=fallback draft=ok check=skipped"


def test_bad_steps_option_is_reported(tmp_path, mock_llm, resources, capsys):
    code, _ = run(tmp_path, mock_llm, resources, "--steps", "analyse")
    assert code == 1 and "steps must include draft" in capsys.readouterr().err


def test_answers_and_summary_files_are_written(tmp_path, mock_llm, resources, capsys):
    mock_llm.reply = reply_with(GOOD_PLAN)
    code, out = run(tmp_path, mock_llm, resources, "--limit", "1", "--steps", "draft")
    answers = json.loads((tmp_path / "answers_eval.json").read_text(encoding="utf-8"))
    summary = read_rows(tmp_path / "eval_summary.csv")[0]
    assert code == 0 and answers[0]["id"] == "ex1_broker_client_python" and answers[0]["answer"]["plan"]
    assert float(summary["quality"]) <= float(summary["accuracy"])
    assert "quality=" in capsys.readouterr().out and "quality" in read_rows(out)[0]


def test_side_paths_follow_the_report_name(tmp_path):
    answers, summary = side_paths(tmp_path / "eval_big_draft.csv")
    assert answers.name == "answers_big_draft.json" and summary.name == "eval_big_draft_summary.csv"


def test_points_judge_mode_needs_a_judge_model(tmp_path, mock_llm, resources, capsys):
    code, _ = run(tmp_path, mock_llm, resources, "--points", "either")
    assert code == 1 and "--points-judge" in capsys.readouterr().err


def test_points_either_uses_the_judge_model(tmp_path, mock_llm, resources, capsys):
    def reply(request):
        return "yes" if "You grade an answer" in json.dumps(request["body"]["messages"]) else reply_with(GOOD_PLAN)

    mock_llm.reply = reply
    code, out = run(tmp_path, mock_llm, resources, "--limit", "1", "--steps", "draft", "--points", "either",
                    "--points-judge", "mock")
    row = read_rows(out)[0]
    assert code == 0 and "points=either" in capsys.readouterr().out
    assert float(row["accuracy"]) == 1.0 and float(row["judge_cost_usd"]) > 0


def test_bad_today_is_reported(tmp_path, mock_llm, resources, capsys):
    code, _ = run(tmp_path, mock_llm, resources, "--today", "tomorrow")
    assert code == 1 and "AS_OF_DATE" in capsys.readouterr().err


def test_today_is_printed(tmp_path, mock_llm, resources, capsys):
    mock_llm.reply = reply_with(GOOD_PLAN)
    run(tmp_path, mock_llm, resources, "--limit", "1", "--steps", "draft")
    assert "today=2026-12-08" in capsys.readouterr().out


def test_report_name_marks_topics_mode(make_cfg):
    models = {"draft": make_cfg(id="big")}
    assert report_name(models, ("analyse", "draft"), "topics") == "eval_big_analyse-draft_topics.csv"
    assert report_name(models, ("draft",), "single") == "eval_big_draft.csv"
