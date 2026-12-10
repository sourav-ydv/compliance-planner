import json
from collections import Counter
from pathlib import Path

import pytest

from app.corpus import Corpus
from app.evaluate import keyword_hit, load_scenarios, normalize
from app.verify import check_quote

ROOT = Path(__file__).resolve().parent.parent
HELDOUT = ROOT / "eval" / "heldout.jsonl"
DEV = ROOT / "eval" / "scenarios.jsonl"
POINT_PAGES = ROOT / "eval" / "heldout_point_pages.json"
PROCESSED = ROOT / "data" / "processed" / "pages.jsonl"
CATEGORIES = {"plan", "not_allowed", "unsettled", "amended"}
FIELDS = ("id", "category", "expect_not_allowed", "expect_open_questions", "scenario", "key_points",
          "not_allowed", "open_questions", "citations", "notes", "in_force_documents")


def all_citations(scenario):
    found = list(scenario["citations"])
    for item in scenario["not_allowed"]:
        found.extend(item["citations"])
    return found


HELDOUT_SCENARIOS = load_scenarios(HELDOUT)
CASES = [(s["id"], c) for s in HELDOUT_SCENARIOS for c in all_citations(s)]


@pytest.fixture(scope="module")
def corpus():
    if not PROCESSED.exists():
        pytest.fail("data/processed is missing. Run: python scripts/ingest.py")
    return Corpus.load()


def registry_status():
    registry = json.loads((ROOT / "data" / "registry.json").read_text(encoding="utf-8"))
    return {d["file"]: d["status"] for d in registry["documents"]}


def test_heldout_has_all_fields():
    for s in HELDOUT_SCENARIOS:
        for field in FIELDS:
            assert field in s, f"{s.get('id')} is missing {field}"
        assert s["key_points"] and s["citations"], s["id"]


def test_heldout_ids_are_new_and_prefixed():
    ids = [s["id"] for s in HELDOUT_SCENARIOS]
    assert len(set(ids)) == len(ids)
    assert all(i.startswith("hx_") for i in ids)
    assert not set(ids) & {s["id"] for s in load_scenarios(DEV)}


def test_heldout_scenario_texts_are_not_copied_from_dev():
    dev = {s["scenario"] for s in load_scenarios(DEV)}
    assert not dev & {s["scenario"] for s in HELDOUT_SCENARIOS}


def test_heldout_mix():
    counts = Counter(s["category"] for s in HELDOUT_SCENARIOS)
    assert set(counts) <= CATEGORIES
    assert 8 <= len(HELDOUT_SCENARIOS) <= 10
    assert counts["not_allowed"] >= 2 and counts["unsettled"] >= 2 and counts["amended"] >= 2


def test_heldout_flags_match_lists():
    for s in HELDOUT_SCENARIOS:
        assert isinstance(s["expect_not_allowed"], bool) and isinstance(s["expect_open_questions"], bool), s["id"]
        assert s["expect_not_allowed"] == bool(s["not_allowed"]), s["id"]
        assert s["expect_open_questions"] == bool(s["open_questions"]), s["id"]
        if s["category"] == "unsettled":
            assert s["open_questions"], s["id"]
        if s["category"] == "not_allowed":
            assert s["not_allowed"], s["id"]


def test_heldout_key_points_hit_their_own_keywords():
    for s in HELDOUT_SCENARIOS:
        for point in s["key_points"]:
            assert point["point"] and point["keywords"], s["id"]
            assert keyword_hit(point, normalize(point["point"])), f"{s['id']}: {point['point']}"


def test_heldout_in_force_documents_are_in_force_and_cited():
    status = registry_status()
    for s in HELDOUT_SCENARIOS:
        cited = {c["document"] for c in all_citations(s)}
        assert set(s["in_force_documents"]) <= cited, s["id"]
        for doc in s["in_force_documents"]:
            assert status[doc] == "in_force", f"{s['id']}: {doc}"
        if s["category"] == "amended":
            assert s["in_force_documents"], s["id"]


def test_heldout_never_cites_superseded_documents():
    status = registry_status()
    for s in HELDOUT_SCENARIOS:
        for c in all_citations(s):
            assert status[c["document"]] != "superseded", f"{s['id']}: {c['document']}"


def test_heldout_point_pages_match_scenarios(corpus):
    point_pages = json.loads(POINT_PAGES.read_text(encoding="utf-8"))
    assert set(point_pages) == {s["id"] for s in HELDOUT_SCENARIOS}
    for s in HELDOUT_SCENARIOS:
        assert len(point_pages[s["id"]]) == len(s["key_points"]), s["id"]
        cited = {f"{corpus.doc_id(c['document'])}:{c['page']}" for c in all_citations(s)}
        for pages in point_pages[s["id"]]:
            assert pages and set(pages) <= cited, f"{s['id']}: {pages}"


@pytest.mark.parametrize("scenario_id, cit", CASES, ids=[f"{i}-{n}" for n, (i, _) in enumerate(CASES)])
def test_heldout_citation_is_real(corpus, scenario_id, cit):
    assert len(cit["quote"].split()) <= 25, f"{scenario_id}: quote is longer than 25 words: {cit['quote']}"
    result = check_quote(corpus, cit["document"], cit["page"], cit["quote"])
    assert result.ok, (
        f"scenario={scenario_id} doc={cit['document']} page={cit['page']}\n"
        f"quote={cit['quote']!r}\n"
        f"verify status={result.status} found_page={result.found_page}"
    )
