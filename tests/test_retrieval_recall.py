import csv
import json

from app.retrieve import Retriever
from scripts.retrieval_recall import main

QUOTE = "the broker shall reject any orders exceeding the limit"
SCENARIO = {"id": "s1", "scenario": "What must a broker do about order limits?",
            "key_points": [{"point": "Reject orders over the limit."}, {"point": "Keep five years of audit trail."}],
            "citations": [{"document": "03_x.pdf", "page": 3, "quote": QUOTE},
                          {"document": "05_y.pdf", "page": 11, "quote": "audit trail data for at least 5 years"}],
            "not_allowed": []}
CHUNKS = [{"chunk_id": "03-p3-0", "doc_id": "03", "page": 3, "text": "broker order limits: " + QUOTE},
          {"chunk_id": "05-p11-0", "doc_id": "05", "page": 11, "text": "audit trail data for at least 5 years"}]


def setup(tmp_path):
    scenarios = tmp_path / "scenarios.jsonl"
    scenarios.write_text(json.dumps(SCENARIO) + "\n", encoding="utf-8")
    pages = tmp_path / "pages.json"
    pages.write_text(json.dumps({"s1": [["03:3"], ["05:11"]]}), encoding="utf-8")
    return ["--scenarios", str(scenarios), "--point-pages", str(pages), "--out", str(tmp_path / "recall.csv"),
            "--top-k", "1"]


def read_rows(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_scenario_text_alone(tmp_path, capsys):
    code = main(setup(tmp_path), retriever=Retriever(CHUNKS))
    out = capsys.readouterr().out
    rows = read_rows(tmp_path / "recall.csv")
    assert code == 0 and "recall_full=0.50" in out and "queries=scenario only" in out
    assert [r["status"] for r in rows] == ["full", "none"]


def test_saved_queries_bring_in_more_pages(tmp_path, capsys):
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps([{"id": "s1", "answer": {"queries": ["audit trail five years"]}}]), encoding="utf-8")
    args = setup(tmp_path) + ["--answers", str(answers), "--top-k", "2"]
    assert main(args, retriever=Retriever(CHUNKS)) == 0
    assert "recall_full=1.00" in capsys.readouterr().out


def test_compare_file_labels_misses(tmp_path, capsys):
    compare = tmp_path / "compare.csv"
    compare.write_text("id,point,keyword_hit,judge_verdict\n"
                       "s1,Reject orders over the limit.,miss,no\n"
                       "s1,Keep five years of audit trail.,miss,no\n", encoding="utf-8")
    assert main(setup(tmp_path) + ["--compare", str(compare)], retriever=Retriever(CHUNKS)) == 0
    out = capsys.readouterr().out
    assert "draft miss=1" in out and "retrieval miss=1" in out
    assert [r["miss_type"] for r in read_rows(tmp_path / "recall.csv")] == ["draft miss", "retrieval miss"]


def test_missing_scenarios_file_is_reported(tmp_path, capsys):
    args = setup(tmp_path) + ["--scenarios", str(tmp_path / "nope.jsonl")]
    assert main(args, retriever=Retriever(CHUNKS)) == 1
    assert "error:" in capsys.readouterr().err


def test_real_retrieval_runs_on_all_scenarios(tmp_path, capsys):
    assert main(["--out", str(tmp_path / "r.csv")]) == 0
    assert "points=105" in capsys.readouterr().out


def write_queries(tmp_path, topics):
    path = tmp_path / "queries.json"
    path.write_text(json.dumps({"s1": {"topics": topics}}), encoding="utf-8")
    return str(path)


def test_query_file_in_single_mode(tmp_path, capsys):
    queries = write_queries(tmp_path, [{"topic": "records", "queries": ["audit trail five years"]}])
    args = setup(tmp_path) + ["--queries", queries, "--top-k", "2"]
    assert main(args, retriever=Retriever(CHUNKS)) == 0
    out = capsys.readouterr().out
    assert "mode=single queries=from queries.json" in out and "recall_full=1.00" in out


def test_query_file_in_topics_mode_searches_each_topic(tmp_path, capsys):
    queries = write_queries(tmp_path, [{"topic": "limits", "queries": ["reject orders exceeding limit"]},
                                       {"topic": "records", "queries": ["audit trail five years"]}])
    args = setup(tmp_path) + ["--queries", queries, "--mode", "topics"]
    assert main(args, retriever=Retriever(CHUNKS)) == 0
    out = capsys.readouterr().out
    assert "mode=topics" in out and "recall_full=1.00" in out
