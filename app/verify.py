import re
from dataclasses import dataclass
from typing import Optional

from app.textnorm import skeleton

MIN_QUOTE_CHARS = 20
ELLIPSIS = re.compile(r"\[\s*\.\.\.\s*\]|\.\.\.|\u2026")


@dataclass
class QuoteCheck:
    status: str
    doc_id: Optional[str] = None
    page: Optional[int] = None
    found_page: Optional[int] = None

    @property
    def ok(self):
        return self.status == "ok"


def _segments(quote):
    parts = [skeleton(s) for s in ELLIPSIS.split(quote)]
    return [s for s in parts if s]


def _contains(haystack, segments):
    pos = 0
    for seg in segments:
        idx = haystack.find(seg, pos)
        if idx < 0:
            return False
        pos = idx + len(seg)
    return True


def check_quote(corpus, document, page, quote):
    doc_id = corpus.doc_id(document)
    if doc_id is None:
        return QuoteCheck("unknown_document", None, page)
    segments = _segments(quote or "")
    if sum(len(s) for s in segments) < MIN_QUOTE_CHARS:
        return QuoteCheck("too_short", doc_id, page)
    if _contains(corpus.skeletons.get((doc_id, page), ""), segments):
        return QuoteCheck("ok", doc_id, page, page)
    for other in corpus.page_numbers(doc_id):
        if other != page and _contains(corpus.skeletons[(doc_id, other)], segments):
            return QuoteCheck("wrong_page", doc_id, page, other)
    return QuoteCheck("not_found", doc_id, page)
