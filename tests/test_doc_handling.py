import json

import pytest

from app.outline import build_outline
from app.pipeline import SYSTEM_PROMPT, Resources, build_prompt, run_plan
from app.retrieve import STATUS_FACTOR, Retriever
from app.verify import check_quote
from tests.plan_replies import step_of

HOSTING_SCENARIO = ("An algo provider wants to host retail algo strategies on its own cloud servers instead of the "
                    "broker's servers. Is that allowed?")
TWO_FA_SCENARIO = "A broker offers internet based trading on wireless technology. Does it need two-factor authentication?"
EMPTY_REPLY = json.dumps({"plan": [], "not_allowed": [], "open_questions": []})

HOSTING_QUOTES = [
    ("05", 15, "all the strategies shall be run on the brokers servers"),
    ("11", 46, "All Retail Algorithms, including those provided by empanelled Algo providers should be hosted on "
               "brokers’ cloud servers/environment"),
    ("09", 2, "Tech Savvy client is required to host the Algo using a static IP at their end"),
    ("12", 1, "host the Algo using a static IP at their end where Algo logic resides instead of hosting the Algo on "
              "Trading Member’s cloud server"),
]


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def registry_doc(resources, doc_id):
    return next(d for d in resources.corpus.registry["documents"] if d["id"] == doc_id)


def draft_request(mock_llm):
    return next(r for r in mock_llm.requests if step_of(r) == "draft")


def test_doc_16_is_uncertain_with_a_note(resources):
    doc = registry_doc(resources, "16")
    assert doc["status"] == "uncertain"
    assert "tracked-changes" in doc["note"]


def test_ra_regulations_warn_about_old_text_footnotes(resources):
    for doc_id in ("13", "14"):
        assert "read as under" in registry_doc(resources, doc_id)["note"]
    assert registry_doc(resources, "13")["status"] == "superseded"


def test_uncertain_ranks_between_in_force_and_superseded():
    assert STATUS_FACTOR["superseded"] < STATUS_FACTOR["uncertain"] < STATUS_FACTOR["in_force"]


def test_uncertain_document_scores_lower_than_same_text_in_force():
    chunks = [{"chunk_id": "a", "doc_id": "a", "page": 1, "text": "two factor authentication for login"},
              {"chunk_id": "b", "doc_id": "b", "page": 1, "text": "two factor authentication for login"}]
    registry = {"documents": [{"id": "a", "status": "in_force"}, {"id": "b", "status": "uncertain", "note": "draft"}],
                "edges": []}
    hits = {h.doc_id: h for h in Retriever(chunks, registry).search("two factor authentication")}
    assert hits["b"].score == pytest.approx(hits["a"].score * STATUS_FACTOR["uncertain"], abs=1e-3)
    assert hits["b"].note == "draft" and hits["a"].note == ""


def test_doc_16_excerpt_header_says_uncertain_and_why(resources):
    hits = [h for h in resources.retriever.search("two-factor authentication internet based trading", k=40)
            if h.doc_id == "16"]
    assert hits
    prompt = build_prompt("x", hits[:1], resources.files, "2026-12-11")
    assert "status: UNCERTAIN | note: tracked-changes copy" in prompt


def test_doc_14_excerpt_header_warns_about_footnotes(resources):
    hits = [h for h in resources.retriever.search("qualification certification requirement regulation 7", k=20)
            if h.doc_id == "14"]
    assert hits
    prompt = build_prompt("x", hits[:1], resources.files, "2026-12-11")
    assert "status: IN FORCE | note: footnotes that say what a rule" in prompt


def test_in_force_excerpt_has_no_note(resources):
    hits = [h for h in resources.retriever.search("static IP undertaking", k=20) if h.doc_id == "12"]
    assert "note:" not in build_prompt("x", hits[:1], resources.files, "2026-12-11")


def test_outline_marks_doc_16_uncertain(resources):
    lines = {line[:2]: line for line in build_outline(resources.corpus).splitlines()}
    assert "(status uncertain)" in lines["16"]
    assert "brokers' cloud servers" in lines["11"]


def test_draft_prompt_has_the_three_rules():
    assert "marked UNCERTAIN" in SYSTEM_PROMPT and "only source" in SYSTEM_PROMPT
    assert "old text of a rule" in SYSTEM_PROMPT
    assert "only to the actor it names" in SYSTEM_PROMPT
    assert "on the broker's servers" in SYSTEM_PROMPT and "tech-savvy client who writes their own algo" in SYSTEM_PROMPT


def test_hosting_rule_passages_are_real(resources):
    for doc_id, page, quote in HOSTING_QUOTES:
        assert check_quote(resources.corpus, resources.files[doc_id], page, quote).ok, (doc_id, page)


def test_old_regulation_7_footnote_is_real_text_in_doc_14(resources):
    quote = "Prior to its substitution, regulation 7 read as under"
    assert check_quote(resources.corpus, resources.files["14"], 9, quote).ok


def test_hosting_scenario_reaches_draft_with_rule_and_passages(mock_llm, make_cfg, resources):
    mock_llm.reply = EMPTY_REPLY
    run_plan(HOSTING_SCENARIO, make_cfg(), resources, today="2026-12-11", steps="draft", mode="single")
    body = draft_request(mock_llm)["body"]
    assert body["messages"][0]["content"] == SYSTEM_PROMPT
    user = body["messages"][1]["content"]
    assert "Annexure-I_Operational-Modalities.pdf | page 15" in user and "run on the brokers servers" in user
    assert "Trading-Software-Circular.pdf | page 46" in user
    assert "Tech Savvy client is required to host the Algo" in user


def test_two_fa_scenario_sends_doc_16_with_its_caveat(mock_llm, make_cfg, resources):
    mock_llm.reply = EMPTY_REPLY
    run_plan(TWO_FA_SCENARIO, make_cfg(), resources, today="2026-12-11", steps="draft", mode="single")
    user = draft_request(mock_llm)["body"]["messages"][1]["content"]
    assert "16_SEBI_2026-06_Trading-Software-and-2FA.pdf" in user
    for line in user.splitlines():
        if line.startswith("[16_SEBI"):
            assert "status: UNCERTAIN | note: tracked-changes copy" in line
