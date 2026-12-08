import csv

import pytest
import yaml

from app.pipeline import Resources
from scripts.run_eval import main, pick_ids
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
    mock_llm.faults = [{"status": 429, "retry_after": 1}]
    code, out = run(tmp_path, mock_llm, resources, "--limit", "2")
    rows = read_rows(out)
    assert code == 0
    assert rows[0]["error"].startswith("LLMRateLimited") and rows[1]["error"] == ""
    assert "ERROR ex1_broker_client_python" in capsys.readouterr().out


def test_tokens_per_minute_comes_from_config(tmp_path, mock_llm, resources, capsys):
    mock_llm.reply = reply_with(GOOD_PLAN)
    out = tmp_path / "eval.csv"
    args = ["--model", "mock", "--models-file", write_config(tmp_path, mock_llm, 1000000), "--out", str(out),
            "--limit", "1"]
    assert main(args, resources=resources) == 0
    assert "tokens_per_minute=1000000" in capsys.readouterr().out
