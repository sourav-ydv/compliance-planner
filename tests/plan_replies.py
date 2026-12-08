import json

DOC_03 = "03_NSE_2025-05-05_Implementation-Standards.pdf"
DOC_12 = "12_NSE_2026-11-20_Static-IP-Undertaking.pdf"
STATIC_IP_QUOTE = "clients must mandatorily provide the stockbroker with a static IP address(es)"
NO_STATIC_IP_QUOTE = "must not, under any circumstances, provide Static IP access to retail clients who do not fall under the category"
SCENARIO = "A stockbroker wants to let its retail clients run their own Python strategies through its trading API. What must it do?"


def reply_with(plan_citations, not_allowed_citations=None):
    return json.dumps({
        "plan": [{"step": "Collect a static IP from each client", "why": "The API key is mapped to it",
                  "citations": plan_citations}],
        "not_allowed": [{"what": "Give a static IP to clients who are not tech-savvy",
                         "alternative": "Offer an empanelled algo provider",
                         "citations": not_allowed_citations or []}],
        "open_questions": [{"question": "Is a bought strategy tech-savvy?", "why_unclear": "The circulars differ"}],
    })


def citation(document, page, quote):
    return {"document": document, "page": page, "quote": quote}


GOOD_PLAN = [citation(DOC_03, 2, STATIC_IP_QUOTE)]
GOOD_NOT_ALLOWED = [citation(DOC_12, 2, NO_STATIC_IP_QUOTE)]
