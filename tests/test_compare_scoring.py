import csv
import json

import pytest
import yaml

from app.budget import BudgetLedger
from app.evaluate import Judge, load_answers, write_answers
from scripts.compare_scoring import compare, default_out, main, method_hit

SCENARIOS = [
    {"id": "s1", "scenario": "x", "key_points": [
        {"point": "Clients give a static IP mapped to the API key", "keywords": ["static ip", "api key"]},
        {"point": "Above 10 orders per second the algo must be registered", "keywords": ["10 ops|10 orders"]}]},
    {"id": "s2", "scenario": "y", "expect_not_allowed": True, "key_points": [
        {"point": "A shared API key is not allowed", "keywords": ["shared"]}]},
]


def answer(step, not_allowed=(), counts=None):
    return {"plan": [{"step": step, "why": "", "citations": []}], "not_allowed": list(not_allowed),
            "open_questions": [], "citation_counts": counts or {"verified": 4, "fixed": 0, "rejected": 0},
            "model_id": "m1", "cost_usd": 0.001}


def saved_rows():
    return [{"id": "s1", "error": "", "answer": answer("Map each client's static IP to its API key. Cap at ten OPS.")},
            {"id": "s2", "error": "", "answer": answer("Give each user a key", [{"what": "One key for everybody"}],
                                                       {"verified": 3, "fixed": 0, "rejected": 1})}]


def judge_reply(request):
    text = json.dumps(request["body"]["messages"])
    return "no" if "static IP mapped" in text else "yes"


@pytest.fixture
def answers_file(tmp_path):
    return write_answers(saved_rows(), tmp_path / "answers_mock_draft.json")


def test_method_hit_combines_keyword_and_judge():
    row = {"keyword_hit": False, "judge_verdict": True}
    assert [method_hit(row, m) for m in ("keyword", "judge", "either")] == [False, True, True]
    error = {"keyword_hit": True, "judge_verdict": None}
    assert method_hit(error, "judge") is True


def test_compare_counts_each_disagreement(mock_llm, make_cfg, answers_file):
    mock_llm.reply = judge_reply
    rows, cases, scores = compare(SCENARIOS, load_answers(answers_file), Judge(make_cfg()))
    assert [r["keyword_hit"] for r in rows] == [True, False, False]
    assert [r["judge_verdict"] for r in rows] == [False, True, True]
    assert cases == {"both_hit": 0, "keyword_miss_judge_hit": 2, "keyword_hit_judge_miss": 1, "both_miss": 0,
                     "judge_errors": 0}
    assert scores["keyword"]["accuracy"] == 0.5
    assert scores["judge"]["accuracy"] == 0.75
    assert scores["either"]["accuracy"] == 1.0
    assert scores["either"]["quality"] == 0.6364


def test_scenarios_without_answers_are_skipped(mock_llm, make_cfg):
    mock_llm.reply = "yes"
    rows, _, scores = compare(SCENARIOS, {}, Judge(make_cfg()))
    assert rows == [] and scores["keyword"]["accuracy"] == 0.0


def test_budget_cap_turns_calls_into_errors(mock_llm, make_cfg, answers_file):
    rows, cases, scores = compare(SCENARIOS, load_answers(answers_file), Judge(make_cfg(), ledger=BudgetLedger(1e-9)))
    assert cases["judge_errors"] == 3 and mock_llm.requests == []
    assert scores["judge"] == scores["keyword"]


def write_config(tmp_path, mock_llm):
    model = {"id": "mock", "api": "openai", "base_url": mock_llm.url + "/v1", "api_key_env": "", "model": "fake",
             "price_per_million_tokens": {"input": 1, "output": 2},
             "limits": {"timeout_s": 2, "requests_per_minute": 600, "tokens_per_minute": 1_000_000}}
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump({"models": [model]}), encoding="utf-8")
    return str(path)


def test_main_prints_table_and_writes_csv(tmp_path, mock_llm, answers_file, capsys):
    mock_llm.reply = judge_reply
    scenarios = tmp_path / "scenarios.jsonl"
    scenarios.write_text("\n".join(json.dumps(s) for s in SCENARIOS), encoding="utf-8")
    out = tmp_path / "compare.csv"
    code = main(["--answers", str(answers_file), "--judge", "mock", "--models-file", write_config(tmp_path, mock_llm),
                 "--scenarios", str(scenarios), "--out", str(out)])
    printed = capsys.readouterr().out
    assert code == 0
    assert "keyword_miss_judge_hit=2" in printed and "either: accuracy=1.00" in printed
    assert "judge calls=3" in printed
    with open(out, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert [(r["keyword_hit"], r["judge_verdict"]) for r in rows] == [("hit", "no"), ("miss", "yes"), ("miss", "yes")]


def test_main_reports_missing_answers_file(tmp_path, capsys):
    code = main(["--answers", str(tmp_path / "nope.json"), "--judge", "mock"])
    assert code == 1 and "error" in capsys.readouterr().err


def test_default_out_uses_the_answers_name():
    assert default_out("reports/answers_groq-gpt-oss-120b_draft.json").name == "compare_groq-gpt-oss-120b_draft.csv"
