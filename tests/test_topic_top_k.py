import json

import pytest

from app.config import ConfigError
from app.pipeline import Resources, pick_topic_top_k, run_plan
from app.retrieve import Retriever
from scripts.retrieval_recall import main as recall_main
from tests.plan_replies import GOOD_PLAN, SCENARIO, chain_replies, reply_with, step_of, verdicts_reply
from tests.test_run_eval import run

TOPICS = [{"topic": "static IP for clients", "queries": ["tech savvy client static IP"]},
          {"topic": "orders per second threshold", "queries": ["orders per second threshold registration"]}]


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def topic_replies():
    return chain_replies(json.dumps({"topics": TOPICS}), reply_with(GOOD_PLAN), verdicts_reply(True))


def excerpts_per_draft(mock_llm):
    return [r["body"]["messages"][1]["content"].count("| page ") for r in mock_llm.requests if step_of(r) == "draft"]


def plan_topics(mock_llm, make_cfg, resources, **options):
    mock_llm.reply = topic_replies()
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", mode="topics", steps="analyse,draft", **options)
    return excerpts_per_draft(mock_llm)


def test_default_is_five(monkeypatch):
    monkeypatch.delenv("PLAN_TOPIC_TOP_K", raising=False)
    assert pick_topic_top_k() == 5


def test_environment_sets_it(monkeypatch):
    monkeypatch.setenv("PLAN_TOPIC_TOP_K", "8")
    assert pick_topic_top_k() == 8


def test_argument_wins_over_environment(monkeypatch):
    monkeypatch.setenv("PLAN_TOPIC_TOP_K", "8")
    assert pick_topic_top_k(10) == 10


@pytest.mark.parametrize("value", ["abc", "0", "-2"])
def test_bad_value_is_config_error(monkeypatch, value):
    monkeypatch.setenv("PLAN_TOPIC_TOP_K", value)
    with pytest.raises(ConfigError):
        pick_topic_top_k()


def test_default_sends_five_excerpts_per_topic(mock_llm, make_cfg, resources, monkeypatch):
    monkeypatch.delenv("PLAN_TOPIC_TOP_K", raising=False)
    assert plan_topics(mock_llm, make_cfg, resources) == [5, 5]


def test_argument_sends_more_excerpts_per_topic(mock_llm, make_cfg, resources, monkeypatch):
    monkeypatch.delenv("PLAN_TOPIC_TOP_K", raising=False)
    assert plan_topics(mock_llm, make_cfg, resources, topic_top_k=8) == [8, 8]


def test_environment_sends_fewer_excerpts_per_topic(mock_llm, make_cfg, resources, monkeypatch):
    monkeypatch.setenv("PLAN_TOPIC_TOP_K", "3")
    assert plan_topics(mock_llm, make_cfg, resources) == [3, 3]


def test_top_k_still_caps_each_topic(mock_llm, make_cfg, resources):
    assert plan_topics(mock_llm, make_cfg, resources, top_k=4, topic_top_k=8) == [4, 4]


def test_run_eval_flag_reaches_the_draft(tmp_path, mock_llm, resources, capsys, monkeypatch):
    monkeypatch.delenv("PLAN_TOPIC_TOP_K", raising=False)
    mock_llm.reply = topic_replies()
    code, _ = run(tmp_path, mock_llm, resources, "--limit", "1", "--steps", "analyse,draft", "--mode", "topics",
                  "--topic-top-k", "7")
    assert code == 0 and "topic_top_k=7" in capsys.readouterr().out
    assert excerpts_per_draft(mock_llm) == [7, 7]


def test_run_eval_rejects_a_bad_value(tmp_path, mock_llm, resources, capsys):
    code, _ = run(tmp_path, mock_llm, resources, "--limit", "1", "--topic-top-k", "0")
    assert code == 1 and "topic_top_k" in capsys.readouterr().err


def test_recall_counts_more_excerpts_per_topic(tmp_path, capsys):
    quote = "the broker shall reject any orders exceeding the limit"
    scenario = {"id": "s1", "scenario": "order limits", "key_points": [{"point": "Reject orders over the limit."}],
                "citations": [{"document": "03_x.pdf", "page": 3, "quote": quote}], "not_allowed": []}
    chunks = [{"chunk_id": "01-p1-0", "doc_id": "01", "page": 1, "text": "order limits order limits"},
              {"chunk_id": "03-p3-0", "doc_id": "03", "page": 3, "text": "order limits: " + quote}]
    (tmp_path / "s.jsonl").write_text(json.dumps(scenario) + "\n", encoding="utf-8")
    (tmp_path / "p.json").write_text(json.dumps({"s1": [["03:3"]]}), encoding="utf-8")
    (tmp_path / "q.json").write_text(json.dumps({"s1": {"topics": [{"topic": "t", "queries": ["order limits"]}]}}),
                                     encoding="utf-8")
    args = ["--scenarios", str(tmp_path / "s.jsonl"), "--point-pages", str(tmp_path / "p.json"), "--mode", "topics",
            "--queries", str(tmp_path / "q.json"), "--out", str(tmp_path / "r.csv")]
    recall_main(args + ["--topic-top-k", "1"], retriever=Retriever(chunks))
    first = capsys.readouterr().out
    recall_main(args + ["--topic-top-k", "2"], retriever=Retriever(chunks))
    second = capsys.readouterr().out
    assert "topic_top_k=1" in first and "recall_full=0.00" in first
    assert "topic_top_k=2" in second and "recall_full=1.00" in second
