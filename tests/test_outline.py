import pytest

from app.corpus import Corpus
from app.llm import estimate_tokens
from app.outline import build_outline, found_terms, load_terms
from app.pipeline import Resources, run_plan
from tests.plan_replies import GOOD_PLAN, SCENARIO, chain_replies, reply_with, step_of, verdicts_reply


@pytest.fixture(scope="module")
def corpus():
    return Corpus.load()


def test_every_outline_term_is_in_its_document(corpus):
    for doc_id, terms in load_terms().items():
        assert found_terms(corpus, doc_id, terms) == terms, doc_id


def test_outline_has_one_line_per_document(corpus):
    lines = build_outline(corpus).splitlines()
    assert [line[:2] for line in lines] == [d["id"] for d in corpus.registry["documents"]]


def test_outline_stays_small(corpus):
    assert estimate_tokens(build_outline(corpus)) < 750


def test_outline_shows_status_and_newer_document(corpus):
    lines = {line[:2]: line for line in build_outline(corpus).splitlines()}
    assert "(superseded, see 11)" in lines["10"] and "(partly amended, see 08)" in lines["05"]
    assert "(in force)" in lines["12"] and "static IP" in lines["12"]


def test_term_missing_from_the_document_is_dropped():
    corpus = Corpus([{"doc_id": "01", "page": 1, "text": "Static IP is needed."}],
                    {"documents": [{"id": "01", "file": "01.pdf", "authority": "SEBI", "date": "2025-02-04", "title": "T",
                                    "status": "in_force"}], "edges": []})
    assert build_outline(corpus, {"01": ["static IP", "made up term"]}) == "01 SEBI 2025-02-04 T (in force): static IP"


def test_analyse_prompt_carries_the_outline(mock_llm, make_cfg):
    resources = Resources.load()
    mock_llm.reply = chain_replies('{"topics": []}', reply_with(GOOD_PLAN), verdicts_reply(True))
    run_plan(SCENARIO, make_cfg(), resources, today="2026-12-08", steps="analyse,draft")
    analyse = next(r for r in mock_llm.requests if step_of(r) == "analyse")
    text = analyse["body"]["messages"][1]["content"]
    assert "Documents you can search:\n01 SEBI" in text and resources.outline in text
