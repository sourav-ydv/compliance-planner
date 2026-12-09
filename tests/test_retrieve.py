from pathlib import Path

import pytest

from app.retrieve import Retriever, tokenize

REGISTRY = {
    "documents": [
        {"id": "10", "status": "superseded"},
        {"id": "11", "status": "in_force"},
        {"id": "05", "status": "partly_amended"},
        {"id": "08", "status": "in_force"},
    ],
    "edges": [
        {"from": "11", "to": "10", "relation": "replaces"},
        {"from": "08", "to": "05", "relation": "amends"},
        {"from": "09", "to": "05", "relation": "clarifies"},
    ],
}
SAME = "the broker must keep an audit trail of every order for five years"


def chunk(doc, text, page=1):
    return {"chunk_id": f"{doc}-p{page}-0", "doc_id": doc, "page": page, "text": text}


def test_tokenize_lowercases_and_drops_stopwords():
    assert tokenize("The Broker, and the API-key!") == ["broker", "api", "key"]


def test_bm25_prefers_chunk_with_the_query_words():
    r = Retriever([chunk("11", "static ip address for api access"), chunk("11", "unrelated text about fees", 2)], REGISTRY)
    assert r.search("static ip")[0].page == 1


def test_rare_word_counts_more_than_common_word():
    chunks = [chunk("11", "broker broker broker order", 1), chunk("11", "broker undertaking", 2)] + \
             [chunk("11", "broker order", p) for p in range(3, 10)]
    r = Retriever(chunks, REGISTRY)
    assert r.search("broker undertaking")[0].page == 2


def test_in_force_outranks_superseded_with_same_text():
    r = Retriever([chunk("10", SAME), chunk("11", SAME)], REGISTRY)
    hits = r.search("audit trail order")
    assert [h.doc_id for h in hits] == ["11", "10"]
    assert hits[1].status == "superseded" and hits[1].changed_by == ["11"]


def test_superseded_still_returned_when_it_is_the_only_match():
    r = Retriever([chunk("10", "legacy terminal licence fee"), chunk("11", "something else")], REGISTRY)
    assert r.search("legacy licence")[0].doc_id == "10"


def test_partly_amended_is_nudged_down_and_lists_amender_not_clarifier():
    r = Retriever([chunk("05", SAME), chunk("08", SAME)], REGISTRY)
    hits = r.search("audit trail")
    assert hits[0].doc_id == "08"
    old = hits[1]
    assert old.status == "partly_amended" and old.changed_by == ["08"]


def test_max_per_doc_limits_one_document():
    r = Retriever([chunk("11", "audit trail", p) for p in range(6)] + [chunk("08", "audit")], REGISTRY)
    hits = r.search("audit trail", k=6, max_per_doc=2)
    assert sum(h.doc_id == "11" for h in hits) == 2 and any(h.doc_id == "08" for h in hits)


def test_empty_query_or_no_match_returns_nothing():
    r = Retriever([chunk("11", "audit trail")], REGISTRY)
    assert r.search("") == [] and r.search("zebra") == []


PROCESSED = Path(__file__).resolve().parent.parent / "data" / "processed" / "chunks.jsonl"
real = pytest.mark.skipif(not PROCESSED.exists(), reason="run scripts/ingest.py first")


@pytest.fixture(scope="module")
def real_retriever():
    return Retriever.load()


@real
def test_real_nnf_circular_2026_beats_2025(real_retriever):
    hits = real_retriever.search("Non-Neat Frontend facility consolidated circular", k=60, max_per_doc=60)
    ids = [h.doc_id for h in hits]
    assert ids[0] == "11" and ids.index("11") < ids.index("10")


@real
def test_real_static_ip_finds_newest_circular(real_retriever):
    assert "12" in [h.doc_id for h in real_retriever.search("static IP undertaking tech-savvy investors", k=3)]


@real
def test_real_ra_regulations_prefers_2026_version(real_retriever):
    hits = real_retriever.search("research analyst regulations registration", k=10, max_per_doc=10)
    docs = [h.doc_id for h in hits if h.doc_id in ("13", "14")]
    assert docs and docs[0] == "14"


def test_search_many_merges_lists_without_duplicates():
    chunks = [chunk("11", "static ip address", 1), chunk("11", "audit trail five years", 2),
              chunk("11", "static ip and audit trail", 3)]
    hits = Retriever(chunks, REGISTRY).search_many(["static ip", "audit trail"], k=5)
    assert sorted(h.page for h in hits) == [1, 2, 3]


def test_search_many_takes_turns_between_queries():
    chunks = [chunk("11", f"static ip rule {i}", i) for i in range(1, 5)] + [chunk("08", "audit trail", 1)]
    hits = Retriever(chunks, REGISTRY).search_many(["static ip", "audit trail"], k=2)
    assert {h.doc_id for h in hits} == {"11", "08"}


def test_search_many_keeps_per_document_cap():
    chunks = [chunk("11", f"static ip rule {i}", i) for i in range(1, 7)] + [chunk("08", "static ip rule", 1)]
    hits = Retriever(chunks, REGISTRY).search_many(["static ip", "ip rule"], k=6, max_per_doc=2)
    assert sum(h.doc_id == "11" for h in hits) == 2 and any(h.doc_id == "08" for h in hits)


def test_search_many_still_ranks_superseded_lower():
    hits = Retriever([chunk("10", SAME), chunk("11", SAME)], REGISTRY).search_many(["audit trail", "order"], k=2)
    assert [h.doc_id for h in hits] == ["11", "10"]


def test_search_many_with_one_query_matches_search():
    chunks = [chunk("11", f"static ip rule number {i} " + "x " * i, i) for i in range(1, 9)]
    r = Retriever(chunks, REGISTRY)
    assert [h.chunk_id for h in r.search_many(["static ip"], k=4)] == [h.chunk_id for h in r.search("static ip", k=4)]


BROAD = "A stockbroker wants to let its retail clients run their own Python strategies through its trading API. What must it do?"
OPS_PAGES = {("03", 3), ("11", 42)}


@real
def test_real_scenario_alone_misses_the_ops_threshold_page(real_retriever):
    assert not OPS_PAGES & {(h.doc_id, h.page) for h in real_retriever.search(BROAD, k=8)}


@real
def test_real_ops_query_brings_in_the_threshold_page(real_retriever):
    hits = real_retriever.search_many([BROAD, "order per second threshold for client algo registration"], k=8)
    found = [h for h in hits if (h.doc_id, h.page) in OPS_PAGES]
    assert found and "10 OPS" in found[0].text
