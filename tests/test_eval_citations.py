import json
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
    """Every citation in a scenario: the top-level ones and the ones inside not_allowed."""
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


@pytest.mark.parametrize("scenario_id, cit", CASES, ids=[f"{i}-{n}" for n, (i, _) in enumerate(CASES)])
def test_expected_citation_is_real(corpus, scenario_id, cit):
    assert len(cit["quote"].split()) <= 25, f"{scenario_id}: quote is longer than 25 words: {cit['quote']}"
    result = check_quote(corpus, cit["document"], cit["page"], cit["quote"])
    assert result.ok, (
        f"scenario={scenario_id} doc={cit['document']} page={cit['page']}\n"
        f"quote={cit['quote']!r}\n"
        f"verify status={result.status} found_page={result.found_page}"
    )
