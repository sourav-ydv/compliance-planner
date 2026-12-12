import csv

import pytest
import yaml

from app.pipeline import Resources
from scripts.optimize import main, pick_candidates

BASE = ["--today", "2026-12-10", "--steps", "analyse,draft", "--mode", "topics"]


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def write_models(tmp_path, key_env):
    model = {"id": "a", "api": "openai", "base_url": "http://127.0.0.1:9/v1", "api_key_env": key_env, "model": "m",
             "price_per_million_tokens": {"input": 1, "output": 2},
             "limits": {"requests_per_minute": 30, "tokens_per_minute": 8000}}
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump({"models": [model]}), encoding="utf-8")
    return str(path)


def test_dry_run_writes_report_and_selected(tmp_path, resources, capsys):
    out, selected = tmp_path / "optimize.csv", tmp_path / "selected.yaml"
    code = main(["--dry-run", "--models-file", "config/models.example.yaml", "--models",
                 "groq-gpt-oss-20b,groq-gpt-oss-120b", "--limit", "2", "--screen-size", "1", "--points", "keyword",
                 "--min-quality", "0.1", "--out", str(out), "--selected", str(selected), *BASE], resources=resources)
    assert code == 0
    rows = list(csv.DictReader(open(out, encoding="utf-8")))
    assert [r["stage"] for r in rows] == ["screen", "screen", "full"]
    assert rows[-1]["outcome"] == "chosen" and rows[-1]["draft"] == "groq-gpt-oss-20b"
    assert rows[-1]["repaired"].isdigit() and rows[-1]["rejected"].isdigit()
    steps = yaml.safe_load(selected.read_text(encoding="utf-8"))["steps"]
    assert steps == {"analyse": "groq-gpt-oss-20b", "draft": "groq-gpt-oss-20b"}
    assert "chosen: analyse=groq-gpt-oss-20b" in capsys.readouterr().out


def test_dry_run_with_judge_points(tmp_path, resources):
    code = main(["--dry-run", "--models-file", "config/models.example.yaml", "--models", "groq-gpt-oss-20b",
                 "--judge", "groq-gpt-oss-120b", "--limit", "1", "--screen-size", "1",
                 "--out", str(tmp_path / "o.csv"), "--selected", str(tmp_path / "s.yaml"), *BASE],
                resources=resources)
    assert code == 0


def test_bad_budget_is_an_error(tmp_path, resources, capsys):
    code = main(["--dry-run", "--models-file", "config/models.example.yaml", "--budget-usd", "0",
                 "--out", str(tmp_path / "o.csv"), *BASE], resources=resources)
    assert code == 1 and "--budget-usd must be above 0" in capsys.readouterr().err


def test_judge_without_key_is_an_error(tmp_path, resources, capsys, monkeypatch):
    monkeypatch.delenv("NO_SUCH_KEY_FOR_TEST", raising=False)
    code = main(["--models-file", write_models(tmp_path, "NO_SUCH_KEY_FOR_TEST"), "--judge", "a",
                 "--out", str(tmp_path / "o.csv"), "--selected", str(tmp_path / "s.yaml"), *BASE],
                resources=resources)
    assert code == 1 and "NO_SUCH_KEY_FOR_TEST is not set" in capsys.readouterr().err
    assert not (tmp_path / "s.yaml").exists()


def test_no_usable_model_writes_no_selected(tmp_path, resources, monkeypatch):
    monkeypatch.delenv("NO_SUCH_KEY_FOR_TEST", raising=False)
    code = main(["--models-file", write_models(tmp_path, "NO_SUCH_KEY_FOR_TEST"), "--points", "keyword",
                 "--out", str(tmp_path / "o.csv"), "--selected", str(tmp_path / "s.yaml"), *BASE],
                resources=resources)
    assert code == 1 and not (tmp_path / "s.yaml").exists()
    assert "is not set" in (tmp_path / "o.csv").read_text(encoding="utf-8")


def test_pick_candidates():
    catalog = {"a": 1, "b": 2}
    assert pick_candidates(catalog, None) == [1, 2]
    assert pick_candidates(catalog, "b, a") == [2, 1]
    with pytest.raises(ValueError):
        pick_candidates(catalog, "a,zzz")
