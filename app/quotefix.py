from collections import Counter
from difflib import SequenceMatcher

from app.textnorm import skeleton
from app.verify import ELLIPSIS, MIN_QUOTE_CHARS

MIN_COVER = 0.85
MAX_STRETCH = 1.3
MIN_WORDS = 3
MAX_WORDS = 40
SENTENCE_ENDS = (".", ";", ":")
NEGATIONS = {"not", "no", "never", "nor", "neither", "none", "cannot", "without", "dont", "doesnt", "wont", "shant"}


def keyed_words(text):
    words = [(w, skeleton(w)) for w in text.split()]
    return [(w, k) for w, k in words if k]


def negations(keys):
    return Counter(k for k in keys if k in NEGATIONS)


def window_span(qkeys, keys, start, size):
    blocks = [b for b in SequenceMatcher(None, qkeys, keys[start:start + size], autojunk=False).get_matching_blocks()
              if b.size]
    if not blocks:
        return None
    return sum(b.size for b in blocks), start + blocks[0].b, start + blocks[-1].b + blocks[-1].size


def span_score(span):
    matched, start, end = span
    return matched, start - end


def best_span(qkeys, keys):
    size = int(MAX_STRETCH * len(qkeys)) + 2
    spans = [window_span(qkeys, keys, start, size) for start in range(len(keys))]
    return max((s for s in spans if s), key=span_score, default=None)


def close_enough(qkeys, keys, span):
    matched, start, end = span
    if matched < MIN_COVER * len(qkeys):
        return False
    if end - start > MAX_STRETCH * len(qkeys) + 2:
        return False
    return negations(keys[start:end]) == negations(qkeys)


def widen(words, start, end):
    while start > 0 and not words[start - 1][0].endswith(SENTENCE_ENDS) and end - start < MAX_WORDS:
        start -= 1
    while end < len(words) and not words[end - 1][0].endswith(SENTENCE_ENDS) and end - start < MAX_WORDS:
        end += 1
    if start == 0 and words[0][0][0].islower() and end > 1:
        start = 1
    return start, end


def find_in_hit(qkeys, hit):
    words = keyed_words(hit.text)
    keys = [k for _, k in words]
    span = best_span(qkeys, keys)
    if span is None or not close_enough(qkeys, keys, span):
        return None
    matched, start, end = span
    if len("".join(keys[start:end])) < MIN_QUOTE_CHARS:
        start, end = widen(words, start, end)
    return matched, " ".join(w for w, _ in words[start:end])


def repair_quote(quote, hits):
    qkeys = [k for _, k in keyed_words(ELLIPSIS.sub(" ", quote or ""))]
    if len(qkeys) < MIN_WORDS:
        return None
    best = None
    for hit in hits:
        found = find_in_hit(qkeys, hit)
        if found and (best is None or found[0] > best[0]):
            best = (found[0], hit, found[1])
    return (best[1], best[2]) if best else None
