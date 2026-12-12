import csv
import json

import pytest
import yaml

from app.evaluate import write_answers
from scripts.rescore import combine, main

SCENARIOS = [
    {"id": "s1", "scenario": "x", "key_points": [{"point": "static IP", "keywords": ["static ip"]}]},
    {"id": "s2", "scenario": "y", "expect_not_allowed": True, "key_points": [{"point": "shared", "keywords": ["shared"]}]},
    {"id": "s3", "scenario": "z", "key_points": [{"point": "ops", "keywords": ["10 ops"]}]},
]
CITED = [{"document": "d.pdf", "page": 1, "quote": "a real looking quote"}]


def answer(step, counts, not_allowed=()):
    return {"plan": [{"step": step, "why": "", "citations": CITED}], "not_allowed": list(not_allowed),
            "open_questions": [], "citation_counts": counts}


def write_scenarios(tmp_path):
    path = tmp_path / "scenarios.jsonl"
    path.write_text("\n".join(json.dumps(s) for s in SCENARIOS), encoding="utf-8")
    return str(path)


def write_file(tmp_path, name, rows):
    return str(write_answers(rows, tmp_path / name))


def first_run(tmp_path):
    return write_file(tmp_path, "answers_day1.json", [
        {"id": "s1", "error": "", "answer": answer("Collect a static IP", {"verified": 1, "fixed": 0, "rejected": 1,
                                                                           "moved": 1})},
        {"id": "s2", "error": "", "answer": answer("old answer", {"verified": 1, "fixed": 0, "rejected": 0})},
        {"id": "ghost", "error": "", "answer": answer("x", {"verified": 1, "fixed": 0, "rejected": 0})}])


def second_run(tmp_path):
    return write_file(tmp_path, "answers_day2.json", [
        {"id": "s2", "error": "", "answer": answer("No shared keys", {"verified": 2, "fixed": 0, "rejected": 0},
                                                   [{"what": "shared key", "citations": CITED}])},
        {"id": "s3", "error": "LLMTimeout: slow", "answer": None}])


def read_rows(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_combines_files_and_later_file_wins(tmp_path, capsys):
    out = tmp_path / "rescore.csv"
    code = main([first_run(tmp_path), second_run(tmp_path), "--scenarios", write_scenarios(tmp_path),
                 "--out", str(out)])
    printed = capsys.readouterr().out
    assert code == 0
    rows = read_rows(out)
    assert [(r["id"], r["file"]) for r in rows] == [("s1", "answers_day1.json"), ("s2", "answers_day2.json")]
    assert rows[0]["claims"] == "2" and rows[0]["unbacked"] == "1" and rows[0]["hallucination_rate"] == "0.5"
    assert "scored 2 of 3 scenarios" in printed and "missing (no saved answer): s3" in printed
    assert "skipped answers with no scenario: ghost" in printed
    assert "accuracy=1.00 hallucination_rate=0.25 quote_rejection_rate=0.25" in printed


def test_combine_counts_over_all_rows():
    rows = [{"id": "s1", "accuracy": 1.0, "quotes": 2, "rejected": 1, "claims": 2, "unbacked": 1, "incomplete": 1},
            {"id": "s2", "accuracy": 0.5, "quotes": 2, "rejected": 0, "claims": 1, "unbacked": 0, "incomplete": 0}]
    total = combine(rows, SCENARIOS)
    assert total["missing"] == ["s3"] and total["scored"] == 2 and total["incomplete"] == 1
    assert total["accuracy"] == 0.75 and total["hallucination_rate"] == round(2 / 7, 4)


def write_judge_models(tmp_path, mock_llm):
    model = {"id": "judge", "api": "openai", "base_url": mock_llm.url + "/v1", "api_key_env": "", "model": "fake",
             "price_per_million_tokens": {"input": 1, "output": 2},
             "limits": {"timeout_s": 2, "requests_per_minute": 600, "tokens_per_minute": 1_000_000}}
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump({"models": [model]}), encoding="utf-8")
    return str(path)


def test_judge_flags_claims_its_quotes_do_not_back(tmp_path, mock_llm, capsys):
    mock_llm.reply = "no"
    out = tmp_path / "rescore.csv"
    main([second_run(tmp_path), "--scenarios", write_scenarios(tmp_path), "--judge", "judge",
          "--models-file", write_judge_models(tmp_path, mock_llm), "--out", str(out)])
    assert read_rows(out)[0]["unbacked"] == "2"
    assert "judge=judge calls=2" in capsys.readouterr().out


def test_judge_budget_stops_calls(tmp_path, mock_llm, capsys):
    out = tmp_path / "rescore.csv"
    main([second_run(tmp_path), "--scenarios", write_scenarios(tmp_path), "--judge", "judge",
          "--models-file", write_judge_models(tmp_path, mock_llm), "--max-judge-usd", "0.000000001", "--out", str(out)])
    assert mock_llm.requests == [] and read_rows(out)[0]["unbacked"] == "0"
    assert "skipped_by_budget=2" in capsys.readouterr().out


def test_bad_file_is_an_error(tmp_path, capsys):
    assert main([str(tmp_path / "nope.json")]) == 1
    assert "error:" in capsys.readouterr().err
