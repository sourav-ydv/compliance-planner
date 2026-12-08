import json
from collections import Counter
from pathlib import Path

import pytest

from app.corpus import Corpus
from app.verify import check_quote

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = ROOT / "eval" / "scenarios.jsonl"
PROCESSED = ROOT / "data" / "processed" / "pages.jsonl"


def load_scenarios():
    with open(SCENARIOS, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def all_citations(scenario):
    found = list(scenario["citations"])
    for item in scenario["not_allowed"]:
        found.extend(item["citations"])
    return found


CASES = [(s["id"], c) for s in load_scenarios() for c in all_citations(s)]


@pytest.fixture(scope="module")
def corpus():
    if not PROCESSED.exists():
        pytest.fail("data/processed is missing. Run: python scripts/ingest.py")
    return Corpus.load()


def test_scenarios_have_required_fields():
    for s in load_scenarios():
        for field in ("id", "scenario", "key_points", "not_allowed", "open_questions", "citations"):
            assert field in s, f"{s.get('id')} is missing {field}"
        assert s["key_points"], f"{s['id']} has no key points"
        assert s["citations"], f"{s['id']} has no citations"


CATEGORIES = {"plan", "not_allowed", "unsettled", "amended"}


def test_scenarios_have_scoring_fields():
    for s in load_scenarios():
        assert s["category"] in CATEGORIES, s["id"]
        assert isinstance(s["expect_not_allowed"], bool) and isinstance(s["expect_open_questions"], bool), s["id"]
        for point in s["key_points"]:
            assert point["point"] and point["keywords"], s["id"]
            assert all(isinstance(k, str) and k.strip() for k in point["keywords"]), s["id"]


def test_scenario_mix_meets_assignment():
    scenarios = load_scenarios()
    counts = Counter(s["category"] for s in scenarios)
    assert len(scenarios) >= 20
    assert counts["not_allowed"] >= 3 and counts["unsettled"] >= 3 and counts["amended"] >= 2
    assert len({s["id"] for s in scenarios}) == len(scenarios)


def test_expected_lists_match_flags():
    for s in load_scenarios():
        if s["expect_not_allowed"]:
            assert s["not_allowed"], s["id"]
        if s["expect_open_questions"]:
            assert s["open_questions"], s["id"]


def test_amended_scenarios_name_and_cite_in_force_documents():
    files = {c["document"] for s in load_scenarios() for c in all_citations(s)}
    for s in load_scenarios():
        if s["category"] == "amended":
            assert s["in_force_documents"], s["id"]
            assert set(s["in_force_documents"]) & {c["document"] for c in all_citations(s)}, s["id"]
        assert set(s["in_force_documents"]) <= files, s["id"]


@pytest.mark.parametrize("scenario_id, cit", CASES, ids=[f"{i}-{n}" for n, (i, _) in enumerate(CASES)])
def test_expected_citation_is_real(corpus, scenario_id, cit):
    assert len(cit["quote"].split()) <= 25, f"{scenario_id}: quote is longer than 25 words: {cit['quote']}"
    result = check_quote(corpus, cit["document"], cit["page"], cit["quote"])
    assert result.ok, (
        f"scenario={scenario_id} doc={cit['document']} page={cit['page']}\n"
        f"quote={cit['quote']!r}\n"
        f"verify status={result.status} found_page={result.found_page}"
    )
