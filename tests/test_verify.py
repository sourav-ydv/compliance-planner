from pathlib import Path

import pytest

from app.corpus import Corpus
from app.textnorm import skeleton
from app.verify import check_quote

PROCESSED = Path(__file__).resolve().parent.parent / "data" / "processed" / "pages.jsonl"


@pytest.fixture
def small():
    pages = [
        {"doc_id": "05", "page": 1, "text": "Th e algo provider shall be empanelled with the exchange before onboarding."},
        {"doc_id": "05", "page": 2, "text": "All the strategies shall be run on the broker's servers.\nOrder messages originate there."},
    ]
    registry = {"documents": [{"id": "05", "file": "05_x.pdf"}], "edges": []}
    return Corpus(pages, registry)


def test_skeleton_ignores_spacing_case_and_punctuation():
    assert skeleton("Th e  Readers, are") == skeleton("the readers are")


def test_quote_found_on_right_page(small):
    r = check_quote(small, "05_x.pdf", 1, "The algo provider shall be empanelled with the exchange")
    assert r.ok


def test_quote_on_wrong_page_reports_real_page(small):
    r = check_quote(small, "05_x.pdf", 1, "all the strategies shall be run on the brokers servers")
    assert r.status == "wrong_page" and r.found_page == 2


def test_made_up_quote_not_found(small):
    r = check_quote(small, "05_x.pdf", 1, "brokers must register every client with the exchange weekly")
    assert r.status == "not_found"


def test_short_quote_rejected(small):
    assert check_quote(small, "05_x.pdf", 1, "algo provider").status == "too_short"


def test_unknown_document(small):
    assert check_quote(small, "99_missing.pdf", 1, "some long enough quote text here").status == "unknown_document"


def test_ellipsis_segments_must_appear_in_order(small):
    assert check_quote(small, "05_x.pdf", 2, "all the strategies ... originate there").ok
    assert not check_quote(small, "05_x.pdf", 2, "originate there ... all the strategies shall be run").ok


needs_data = pytest.mark.skipif(not PROCESSED.exists(), reason="run scripts/ingest.py first")


@pytest.fixture(scope="module")
def real():
    return Corpus.load()


@needs_data
def test_static_ip_circular_quotes_broker_server_rule(real):
    q = "all the strategies shall be run on the brokers servers. The order messages shall be originated from brokers server."
    assert check_quote(real, "12_NSE_2026-11-20_Static-IP-Undertaking.pdf", 1, q).ok


@needs_data
def test_new_nnf_circular_says_it_replaces_old_one(real):
    q = "This consolidated circular replaces earlier consolidated circular NSE/MSD/67753 dated April 29, 2025"
    assert check_quote(real, "11_NSE_2026-04-30_Trading-Software-Circular.pdf", 1, q).ok


@needs_data
def test_corrigendum_iso_change_is_on_page_three(real):
    q = "provisional empanelment subject to completion of the ISO certification within 3 months"
    f = "08_NSE_2025-09-19_Corrigendum.pdf"
    assert check_quote(real, f, 3, q).ok
    assert check_quote(real, f, 1, q).found_page == 3


@needs_data
def test_image_text_recovered(real):
    r = check_quote(real, "03", 6, "should be hosted on brokers' cloud servers")
    assert r.ok