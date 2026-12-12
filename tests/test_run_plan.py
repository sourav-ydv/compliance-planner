import json

import yaml

from scripts.run_plan import main
from tests.plan_replies import (GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, analysis_reply, chain_replies, reply_with,
                                verdicts_reply)


def write_config(tmp_path, mock_llm):
    model = {"id": "mock", "api": "openai", "base_url": mock_llm.url + "/v1", "api_key_env": "", "model": "fake",
             "price_per_million_tokens": {"input": 1, "output": 2},
             "limits": {"timeout_s": 2, "requests_per_minute": 600, "tokens_per_minute": 1_000_000}}
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump({"models": [model]}), encoding="utf-8")
    return str(path)


def test_prints_plan_json(tmp_path, mock_llm, capsys):
    mock_llm.reply = reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED)
    code = main([SCENARIO, "--model", "mock", "--top-k", "3", "--models-file", write_config(tmp_path, mock_llm)])
    out = capsys.readouterr()
    assert code == 0
    data = json.loads(out.out)
    assert data["citation_counts"]["verified"] == 2 and data["model_id"] == "mock"
    assert "top_k=3" in out.err


def test_failure_prints_raw_reply(tmp_path, mock_llm, capsys):
    mock_llm.reply = "Let me think about static IPs"
    mock_llm.finish_reason = "length"
    code = main([SCENARIO, "--model", "mock", "--models-file", write_config(tmp_path, mock_llm)])
    err = capsys.readouterr().err
    assert code == 1
    assert "BadModelOutput" in err and "Let me think about static IPs" in err and "max_output_tokens" in err


def test_unknown_model_is_reported(tmp_path, mock_llm, capsys):
    code = main([SCENARIO, "--model", "nope", "--models-file", write_config(tmp_path, mock_llm)])
    assert code == 1 and "ConfigError" in capsys.readouterr().err


def test_steps_option_limits_the_chain(tmp_path, mock_llm, capsys):
    mock_llm.reply = reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED)
    code = main([SCENARIO, "--model", "mock", "--steps", "draft", "--models-file", write_config(tmp_path, mock_llm)])
    out = capsys.readouterr()
    assert code == 0 and len(mock_llm.requests) == 1
    assert "steps: draft=mock" in out.err
    assert [s["step"] for s in json.loads(out.out)["steps"]] == ["draft"]


def test_full_chain_prints_step_usage(tmp_path, mock_llm, capsys):
    mock_llm.reply = chain_replies(analysis_reply(["static ip"]), reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED),
                                   verdicts_reply(True, True))
    code = main([SCENARIO, "--model", "mock", "--models-file", write_config(tmp_path, mock_llm)])
    data = json.loads(capsys.readouterr().out)
    assert code == 0 and [s["status"] for s in data["steps"]] == ["ok", "ok", "ok"]
    assert data["queries"] == ["static ip"]


def test_bad_steps_option_is_reported(tmp_path, mock_llm, capsys):
    code = main([SCENARIO, "--model", "mock", "--steps", "check", "--models-file", write_config(tmp_path, mock_llm)])
    assert code == 1 and "steps must include draft" in capsys.readouterr().err


def test_max_cost_option_stops_the_run(tmp_path, mock_llm, capsys):
    code = main([SCENARIO, "--model", "mock", "--max-cost-usd", "0.000001", "--models-file",
                 write_config(tmp_path, mock_llm)])
    assert code == 1 and "BudgetExceeded" in capsys.readouterr().err and mock_llm.requests == []
