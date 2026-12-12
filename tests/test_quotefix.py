from app.quotefix import repair_quote
from app.retrieve import Hit

TEXT = ("1. Stockbrokers may provide their clients with API access to their trading systems. To gain access,\n"
        "clients must mandatorily provide the stockbroker with a static IP address(es) which will be\n"
        "mapped to the API Keys from which they will connect to the broker's trading platform via API.\n"
        "4. When the clients have taken multiple API keys, the broker will ensure that non-registered algos\n"
        "are run only through one of the predefined API keys. Other API keys can be used only for\n"
        "registered algos.")
OTHER = "The exchange shall levy a penalty of Rs 1,000 per day for late submission of the annual report."


def hit(text, doc_id="03", page=2):
    return Hit(chunk_id=f"{doc_id}-p{page}-0", doc_id=doc_id, page=page, text=text, score=1.0, status="in_force")


def test_exact_quote_comes_back_unchanged():
    quote = "clients must mandatorily provide the stockbroker with a static IP address(es)"
    found, text = repair_quote(quote, [hit(TEXT)])
    assert text == quote and found.page == 2


def test_one_changed_word_is_replaced_by_document_text():
    quote = "clients shall mandatorily provide the stockbroker with a static IP address(es)"
    _, text = repair_quote(quote, [hit(TEXT)])
    assert text == "clients must mandatorily provide the stockbroker with a static IP address(es)"


def test_dropped_word_is_put_back():
    quote = "the broker will ensure that non-registered algos are run only through one of the API keys."
    _, text = repair_quote(quote, [hit(TEXT)])
    expected = "the broker will ensure that non-registered algos are run only through one of the predefined API keys."
    assert text == expected


def test_added_negation_is_not_repaired():
    quote = "clients must not mandatorily provide the stockbroker with a static IP address(es)"
    assert repair_quote(quote, [hit(TEXT)]) is None


def test_invented_sentence_is_not_repaired():
    quote = "brokers may give a static IP to any retail client without an undertaking"
    assert repair_quote(quote, [hit(TEXT)]) is None


def test_short_phrase_is_widened_to_its_sentence():
    _, text = repair_quote("predefined API keys.", [hit(TEXT)])
    assert text.startswith("When the clients") and text.endswith("predefined API keys.")


def test_two_words_are_never_repaired():
    assert repair_quote("static IP", [hit(TEXT)]) is None


def test_far_apart_pieces_joined_by_ellipsis_are_not_repaired():
    quote = "Stockbrokers may provide their clients ... can be used only for registered algos."
    assert repair_quote(quote, [hit(TEXT)]) is None


def test_best_matching_excerpt_wins():
    quote = "levy a penalty of Rs 1,000 per day for late submission of the annual report"
    found, _ = repair_quote(quote, [hit(TEXT), hit(OTHER, "05", 7)])
    assert (found.doc_id, found.page) == ("05", 7)


def test_no_excerpts_means_no_repair():
    assert repair_quote("clients must mandatorily provide the stockbroker", []) is None


def test_widening_skips_a_cut_word_at_chunk_start():
    text = "gos developed by Algo Providers need to be hosted on the Trading platform of the broker."
    _, quote = repair_quote("hosted on the Trading", [hit(text)])
    assert quote.startswith("developed by")


def test_changed_modal_or_scope_word_is_not_repaired():
    for quote in ["clients may mandatorily provide the stockbroker with a static IP address(es)",
                  "the broker will ensure that non-registered algos are run all through one of the predefined API keys.",
                  "Other API keys can be used only for unregistered algos."]:
        assert repair_quote(quote, [hit(TEXT)]) is None, quote


def test_dropped_scope_word_is_not_repaired():
    quote = "the broker will ensure that non-registered algos are run through one of the predefined API keys."
    assert repair_quote(quote, [hit(TEXT)]) is None
