import csv
import json

from app.corpus import Corpus
from app.diagnose import (NO_CITATION, NOT_SENT, WEAK, AnswerView, citation_reasons, diagnose, doc_statuses,
                          missed_rows, seen_pages, total_counts)
from app.evaluate import word_weights
from scripts.diagnose import default_out, main

RULE = "the broker shall reject any orders exceeding the order per second limit"
AUDIT = "the broker shall keep audit trail data for at least five years"
OLD = "the trading software must be approved before use by the member"
DRAFT = "two factor authentication may be implemented for internet trading"
REGISTRY = {"documents": [{"id": "03", "file": "03_x.pdf", "status": "in_force"},
                          {"id": "05", "file": "05_y.pdf", "status": "in_force"},
                          {"id": "10", "file": "10_old.pdf", "status": "superseded"},
                          {"id": "11", "file": "11_new.pdf", "status": "in_force"},
                          {"id": "16", "file": "16_draft.pdf", "status": "uncertain"}],
            "edges": []}
PAGES = [{"doc_id": "03", "page": 3, "text": "Limits. " + RULE + "."},
         {"doc_id": "05", "page": 11, "text": "Records. " + AUDIT + "."},
         {"doc_id": "10", "page": 2, "text": OLD},
         {"doc_id": "11", "page": 42, "text": "Repeated. " + RULE + "."},
         {"doc_id": "16", "page": 1, "text": DRAFT}]
SCENARIO = {"id": "s1", "scenario": "What must a broker do?",
            "key_points": [{"point": "Reject orders over the OPS limit.", "keywords": ["reject"]},
                           {"point": "Keep a five year audit trail.", "keywords": ["audit trail"]},
                           {"point": "Use two factor login.", "keywords": ["two factor"]}],
            "citations": [{"document": "03_x.pdf", "page": 3, "quote": RULE},
                          {"document": "05_y.pdf", "page": 11, "quote": AUDIT}],
            "not_allowed": []}
POINT_PAGES = {"s1": [["03:3"], ["05:11"], ["16:1"]]}


def corpus():
    return Corpus(PAGES, REGISTRY)


def cite(document, page, quote):
    return {"document": document, "page": page, "quote": quote}


def answer(plan, sources, not_allowed=(), counts=None):
    return {"plan": plan, "not_allowed": list(not_allowed), "open_questions": [],
            "citation_counts": counts or {"verified": 1, "fixed": 0, "repaired": 0, "rejected": 1, "removed": 0},
            "model_id": "m", "cost_usd": 0.0, "topics": [], "queries": [], "sources": sources, "mode": "topics",
            "steps": []}


def reasons(c, claim, citation, sources=("03:3",)):
    return citation_reasons(c, doc_statuses(c), set(sources), claim, citation, word_weights(c))


def test_good_citation_has_no_reason():
    c = corpus()
    assert reasons(c, "Broker: reject orders exceeding the order per second limit", cite("03_x.pdf", 3, RULE)) == []


def test_bad_quote_is_flagged():
    c = corpus()
    found = reasons(c, "Broker: reject orders", cite("03_x.pdf", 3, "the broker may accept every order without limit"))
    assert "quote fails check_quote now (not_found)" in found


def test_page_not_sent_is_flagged():
    c = corpus()
    found = reasons(c, "Broker: keep audit trail data five years", cite("05_y.pdf", 11, AUDIT))
    assert found == [NOT_SENT]


def test_superseded_and_uncertain_documents():
    c = corpus()
    old = reasons(c, "Member: software approved before use", cite("10_old.pdf", 2, OLD), ["10:2"])
    assert old == ["cites a superseded document"]
    quiet = reasons(c, "Broker: two factor authentication internet trading", cite("16_draft.pdf", 1, DRAFT), ["16:1"])
    assert quiet == ["cites an uncertain document without saying its status is uncertain"]
    said = reasons(c, "Broker: two factor authentication internet trading, status uncertain",
                   cite("16_draft.pdf", 1, DRAFT), ["16:1"])
    assert not any("uncertain" in r for r in said)


def test_weak_support_is_flagged():
    c = corpus()
    assert reasons(c, "Client: pay the annual fee to the exchange", cite("03_x.pdf", 3, RULE)) == [WEAK]


def test_seen_pages_counts_a_repeat_in_another_document():
    assert seen_pages(corpus(), SCENARIO, ["11:42"]) == {"11:42", "03:3"}


def test_missed_rows_split_retrieval_and_draft():
    view = AnswerView(answer([{"step": "Broker: reject orders", "why": "", "citations": []}], ["05:11"]))
    rows = missed_rows(corpus(), SCENARIO, view, POINT_PAGES["s1"], {})
    assert [(r["item"], r["reason"]) for r in rows] == [("P2", "draft miss"), ("P3", "retrieval miss")]


def test_judge_verdicts_override_keywords():
    view = AnswerView(answer([{"step": "Broker: reject orders", "why": "", "citations": []}], ["05:11"]))
    verdicts = {("s1", "Reject orders over the OPS limit."): False, ("s1", "Keep a five year audit trail."): True}
    rows = missed_rows(corpus(), SCENARIO, view, POINT_PAGES["s1"], verdicts)
    assert [r["item"] for r in rows] == ["P1", "P3"]


def test_no_sources_means_unknown_miss_type():
    view = AnswerView(answer([], []))
    rows = missed_rows(corpus(), SCENARIO, view, POINT_PAGES["s1"], {})
    assert {r["reason"] for r in rows} == {"unknown: answers file has no sources"}


def test_diagnose_lists_rejected_errors_and_uncited_items():
    c = corpus()
    saved = [{"id": "s1", "error": "", "answer": answer([{"step": "Broker: register the API", "why": "",
                                                           "citations": [], "unsupported": True}], ["03:3"])},
             {"id": "s1", "error": "LLMRateLimited: tokens per day", "answer": None},
             {"id": "other", "error": "", "answer": answer([], [])}]
    rows = diagnose(c, word_weights(c), [SCENARIO], saved, POINT_PAGES)
    kinds = [(r["kind"], r["reason"]) for r in rows]
    assert ("rejected", "quotes rejected by check_quote") in kinds
    assert ("flag", NO_CITATION) in kinds
    assert ("error", "no answer") in kinds
    assert all(r["id"] == "s1" for r in rows)


def test_total_counts_skips_errors():
    saved = [{"id": "a", "answer": answer([], [])}, {"id": "b", "answer": None}]
    assert total_counts(saved) == {"verified": 1, "fixed": 0, "repaired": 0, "rejected": 1, "removed": 0, "moved": 0}


def write_inputs(tmp_path, saved):
    answers = tmp_path / "answers_m_topics.json"
    answers.write_text(json.dumps(saved), encoding="utf-8")
    scenarios = tmp_path / "scenarios.jsonl"
    scenarios.write_text(json.dumps(SCENARIO) + "\n", encoding="utf-8")
    pages = tmp_path / "pages.json"
    pages.write_text(json.dumps(POINT_PAGES), encoding="utf-8")
    return [str(answers), "--scenarios", str(scenarios), "--point-pages", str(pages)]


def test_main_prints_and_writes_csv(tmp_path, capsys):
    plan = [{"step": "Broker: reject orders exceeding the order per second limit", "why": "",
             "citations": [cite("03_x.pdf", 3, RULE)]}]
    args = write_inputs(tmp_path, [{"id": "s1", "error": "", "answer": answer(plan, ["03:3"])}])
    out = tmp_path / "diag.csv"
    assert main(args + ["--out", str(out)], corpus=corpus()) == 0
    printed = capsys.readouterr().out
    assert "== s1  verified=1 fixed=0 repaired=0 rejected=1 removed=0 moved=0 quote_rejection=0.50" in printed
    assert "retrieval miss" in printed and "points scored by keywords" in printed
    with open(out, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert [(r["kind"], r["item"]) for r in rows] == [("rejected", ""), ("miss", "P2"), ("miss", "P3")]


def test_main_uses_compare_csv(tmp_path, capsys):
    args = write_inputs(tmp_path, [{"id": "s1", "error": "", "answer": answer([], ["03:3"])}])
    compare = tmp_path / "compare.csv"
    with open(compare, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["id", "point", "keyword_hit", "judge_verdict"])
        writer.writeheader()
        writer.writerow({"id": "s1", "point": "Reject orders over the OPS limit.", "keyword_hit": "miss",
                         "judge_verdict": "yes"})
    assert main(args + ["--compare", str(compare), "--out", str(tmp_path / "d.csv")], corpus=corpus()) == 0
    printed = capsys.readouterr().out
    assert "P1" not in printed and "judge verdicts from compare.csv" in printed


def test_main_bad_file(tmp_path, capsys):
    assert main([str(tmp_path / "missing.json")], corpus=corpus()) == 1
    assert "error:" in capsys.readouterr().err


def test_default_out_name():
    assert default_out("reports/answers_groq-gpt-oss-120b_analyse-draft-check_topics.json").name == \
        "diagnose_groq-gpt-oss-120b_analyse-draft-check_topics.csv"


def test_saved_dropped_quotes_are_listed_with_their_reason():
    c = corpus()
    dropped = [{"claim": "Broker: reject orders", "document": "03_x.pdf", "page": 3, "quote": "made up words here",
                "status": "not_found"},
               {"claim": "Broker: keep records", "document": "05_y.pdf", "page": 11, "quote": AUDIT,
                "status": "removed_by_check"}]
    saved = answer([], ["03:3"])
    saved["dropped"] = dropped
    rows = diagnose(c, word_weights(c), [SCENARIO], [{"id": "s1", "error": "", "answer": saved}], POINT_PAGES)
    kinds = [(r["kind"], r["reason"]) for r in rows if r["kind"] in ("rejected", "removed")]
    assert kinds == [("rejected", "quote is not in that document"),
                     ("removed", "check step said the quote does not back the claim")]
    assert "03_x.pdf p3: made up words here" in rows[0]["detail"]


def test_empty_dropped_list_means_nothing_was_dropped():
    c = corpus()
    saved = answer([], ["03:3"])
    saved["dropped"] = []
    rows = diagnose(c, word_weights(c), [SCENARIO], [{"id": "s1", "error": "", "answer": saved}], POINT_PAGES)
    assert not [r for r in rows if r["kind"] in ("rejected", "removed")]
