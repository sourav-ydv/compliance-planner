import json

from app.evaluate import load_scenarios
from app.recall import (add_miss_types, count_miss_types, load_point_pages, point_status, quotes_by_page,
                        read_verdicts, scenario_rows, seen_pages, summarize)
from app.retrieve import Hit

QUOTE = "the broker shall reject any orders exceeding the limit"
SCENARIO = {
    "id": "s1",
    "key_points": [{"point": "Broker rejects orders above the limit."}, {"point": "Keep records."},
                   {"point": "Something with no source."}],
    "citations": [{"document": "03_x.pdf", "page": 3, "quote": QUOTE},
                  {"document": "05_y.pdf", "page": 11, "quote": "audit trail data for at least 5 years"}],
    "not_allowed": [{"citations": [{"document": "12_z.pdf", "page": 2, "quote": "must not provide static IP access"}]}],
}
PAGES = [["03:3"], ["05:11", "12:2"], []]


def hit(doc, page, text):
    return Hit(f"{doc}-p{page}-0", doc, page, text, 1.0, "in_force")


def test_quotes_by_page_includes_not_allowed_citations():
    quotes = quotes_by_page(SCENARIO)
    assert set(quotes) == {"03:3", "05:11", "12:2"}


def test_page_counts_only_when_its_quote_is_in_a_hit():
    quotes = quotes_by_page(SCENARIO)
    assert seen_pages([hit("03", 3, "page header only")], quotes) == set()
    assert seen_pages([hit("03", 3, "x " + QUOTE.upper() + " y")], quotes) == {"03:3"}


def test_same_sentence_in_another_document_counts():
    assert seen_pages([hit("11", 42, QUOTE)], quotes_by_page(SCENARIO)) == {"03:3"}


def test_point_status():
    assert point_status([], set()) == "no source"
    assert point_status(["a", "b"], {"a", "b"}) == "full"
    assert point_status(["a", "b"], {"a"}) == "part"
    assert point_status(["a"], set()) == "none"


def test_scenario_rows_and_summary():
    rows = scenario_rows(SCENARIO, PAGES, [hit("03", 3, QUOTE), hit("05", 11, "audit trail data for at least 5 years")])
    assert [r["status"] for r in rows] == ["full", "part", "no source"]
    assert rows[1]["found"] == ["05:11"]
    summary = summarize(rows)
    assert summary["points"] == 2 and summary["full"] == 1 and summary["some"] == 2 and summary["no_source"] == 1
    assert summary["recall_full"] == 0.5 and summary["recall_some"] == 1.0


def test_summary_of_nothing_is_zero():
    assert summarize([])["recall_full"] == 0.0


def test_read_verdicts_prefers_judge_then_keyword(tmp_path):
    path = tmp_path / "compare.csv"
    path.write_text("id,point,keywords,keyword_hit,judge_verdict\n"
                    "s1,P one,k,hit,no\ns1,P two,k,miss,error\ns1,P three,k,False,True\n", encoding="utf-8")
    assert read_verdicts(path) == {("s1", "P one"): False, ("s1", "P two"): False, ("s1", "P three"): True}


def test_miss_types():
    rows = [{"id": "s", "point": p, "status": st} for p, st in [("a", "full"), ("b", "none"), ("c", "part"), ("d", "none")]]
    add_miss_types(rows, {("s", "a"): False, ("s", "b"): False, ("s", "c"): False, ("s", "d"): True})
    assert [r["miss_type"] for r in rows] == ["draft miss", "retrieval miss", "partly retrieved", ""]
    assert rows[3]["answer"] == "hit"
    assert count_miss_types(rows) == {"draft miss": 1, "retrieval miss": 1, "partly retrieved": 1}


def test_point_pages_file_matches_the_scenarios():
    point_pages = load_point_pages()
    scenarios = load_scenarios("eval/scenarios.jsonl")
    assert set(point_pages) == {s["id"] for s in scenarios}
    for s in scenarios:
        cited = set(quotes_by_page(s))
        assert len(point_pages[s["id"]]) == len(s["key_points"]), s["id"]
        for pages in point_pages[s["id"]]:
            assert set(pages) <= cited, (s["id"], pages)


def test_point_pages_file_is_valid_json():
    with open("eval/point_pages.json", encoding="utf-8") as f:
        assert isinstance(json.load(f), dict)
