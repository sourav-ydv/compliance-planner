import json

from app.evaluate import answer_text, keyword_hit, quote_rejection_rate, quote_supports
from app.pipeline import as_page, claim_text
from app.recall import miss_type, point_status, quotes_by_page
from app.verify import check_quote

WARN_STATUS = {"superseded", "uncertain"}
COUNT_KEYS = ("verified", "fixed", "repaired", "rejected", "removed", "moved")
DROP_REASONS = {"not_found": "quote is not in that document", "too_short": "quote is shorter than 20 letters",
                "unknown_document": "document name does not match any document", "no_page": "no page or excerpt number",
                "quote_not_text": "quote is not text", "not_an_object": "citation is not an object",
                "removed_by_check": "check step said the quote does not back the claim"}
NO_CITATION = "no citation left: every quote was rejected by check_quote, removed by the check step, or never given"
NOT_SENT = "cited page was not in the excerpts sent to the model"
WEAK = "quote shares too few rare words with the claim"


class AnswerView:
    def __init__(self, answer):
        self.plan = answer.get("plan", [])
        self.not_allowed = answer.get("not_allowed", [])
        self.open_questions = answer.get("open_questions", [])
        self.counts = answer.get("citation_counts", {})
        self.sources = answer.get("sources", [])
        self.dropped = answer.get("dropped")


def load_saved(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def doc_statuses(corpus):
    return {d["id"]: d.get("status", "in_force") for d in corpus.registry["documents"]}


def status_reason(status, claim):
    if status == "superseded":
        return "cites a superseded document"
    if status == "uncertain" and "uncertain" not in claim.lower():
        return "cites an uncertain document without saying its status is uncertain"
    return None


def citation_reasons(corpus, statuses, sources, claim, citation, weights):
    page = as_page(citation.get("page"))
    quote = citation.get("quote", "")
    check = check_quote(corpus, citation.get("document", ""), page, quote)
    reasons = [] if check.ok else [f"quote fails check_quote now ({check.status})"]
    if statuses.get(check.doc_id) in WARN_STATUS:
        reasons.append(status_reason(statuses[check.doc_id], claim))
    if sources and f"{check.doc_id}:{page}" not in sources:
        reasons.append(NOT_SENT)
    if not quote_supports(claim, quote, weights):
        reasons.append(WEAK)
    return [r for r in reasons if r]


def flag_row(scenario_id, item_name, claim, reason, quote=""):
    return {"id": scenario_id, "kind": "flag", "item": item_name, "reason": reason,
            "detail": f"{claim[:90]} <- {quote[:90]}" if quote else claim[:120]}


def item_flags(corpus, statuses, sources, weights, scenario_id, item_name, item):
    claim = claim_text(item)
    citations = [c for c in item.get("citations") or [] if isinstance(c, dict)]
    if not citations:
        return [flag_row(scenario_id, item_name, claim, NO_CITATION)]
    rows = []
    for c in citations:
        for reason in citation_reasons(corpus, statuses, sources, claim, c, weights):
            rows.append(flag_row(scenario_id, item_name, claim, reason, c.get("quote", "")))
    return rows


def answer_flags(corpus, statuses, weights, scenario_id, view):
    sources = set(view.sources)
    named = [(f"plan {n}", i) for n, i in enumerate(view.plan, 1)]
    named += [(f"not_allowed {n}", i) for n, i in enumerate(view.not_allowed, 1)]
    rows = []
    for item_name, item in named:
        rows += item_flags(corpus, statuses, sources, weights, scenario_id, item_name, item)
    return rows


def dropped_row(scenario_id, entry):
    kind = "removed" if entry.get("status") == "removed_by_check" else "rejected"
    reason = DROP_REASONS.get(entry.get("status"), str(entry.get("status")))
    detail = (f"{entry.get('claim', '')[:90]} <- {entry.get('document', '')[:40]} p{entry.get('page')}: "
              f"{entry.get('quote', '')[:120]}")
    return {"id": scenario_id, "kind": kind, "item": "", "reason": reason, "detail": detail}


def dropped_rows(scenario_id, counts, dropped=None):
    if dropped is not None:
        return [dropped_row(scenario_id, e) for e in dropped]
    rows = []
    if counts.get("rejected"):
        rows.append({"id": scenario_id, "kind": "rejected", "item": "", "reason": "quotes rejected by check_quote",
                     "detail": f"{counts['rejected']} quote(s), text not saved because the pipeline drops them"})
    if counts.get("removed"):
        rows.append({"id": scenario_id, "kind": "removed", "item": "", "reason": "quotes removed by the check step",
                     "detail": f"{counts['removed']} quote(s), text not saved"})
    return rows


def page_of(key):
    doc_id, page = key.split(":")
    return doc_id, int(page)


def seen_pages(corpus, scenario, sources):
    texts = [corpus.skeletons.get(page_of(s), "") for s in sources]
    quotes = quotes_by_page(scenario)
    repeated = {key for key, qs in quotes.items() if any(q in text for q in qs for text in texts)}
    return set(sources) | repeated


def point_hits(scenario, view, verdicts):
    text = answer_text(view)
    return [verdicts.get((scenario["id"], p["point"]), keyword_hit(p, text)) for p in scenario["key_points"]]


def missed_rows(corpus, scenario, view, pages_per_point, verdicts):
    seen = seen_pages(corpus, scenario, view.sources)
    rows = []
    hits = point_hits(scenario, view, verdicts)
    for n, (point, hit) in enumerate(zip(scenario["key_points"], hits), 1):
        if hit:
            continue
        pages = pages_per_point[n - 1] if n <= len(pages_per_point) else []
        kind = miss_type(point_status(pages, seen)) if view.sources else "unknown: answers file has no sources"
        found = [p for p in pages if p in seen]
        rows.append({"id": scenario["id"], "kind": "miss", "item": f"P{n}", "reason": kind,
                     "detail": f"pages sent {len(found)}/{len(pages)} ({' '.join(pages)}): {point['point'][:100]}"})
    return rows


def diagnose_one(corpus, statuses, weights, scenario, saved, pages_per_point, verdicts):
    if not saved.get("answer"):
        return [{"id": scenario["id"], "kind": "error", "item": "", "reason": "no answer",
                 "detail": str(saved.get("error", ""))[:200]}]
    view = AnswerView(saved["answer"])
    return (dropped_rows(scenario["id"], view.counts, view.dropped)
            + answer_flags(corpus, statuses, weights, scenario["id"], view)
            + missed_rows(corpus, scenario, view, pages_per_point, verdicts))


def diagnose(corpus, weights, scenarios, saved_answers, point_pages, verdicts=None):
    statuses = doc_statuses(corpus)
    by_id = {s["id"]: s for s in scenarios}
    rows = []
    for saved in saved_answers:
        scenario = by_id.get(saved["id"])
        if scenario:
            rows += diagnose_one(corpus, statuses, weights, scenario, saved, point_pages.get(saved["id"], []),
                                 verdicts or {})
    return rows


def saved_counts(saved):
    counts = (saved.get("answer") or {}).get("citation_counts", {})
    return {k: counts.get(k, 0) for k in COUNT_KEYS}


def counts_line(counts):
    shown = " ".join(f"{k}={counts[k]}" for k in COUNT_KEYS)
    return f"{shown} quote_rejection={quote_rejection_rate(counts):.2f}"


def total_counts(saved_answers):
    totals = dict.fromkeys(COUNT_KEYS, 0)
    for saved in saved_answers:
        for k, v in saved_counts(saved).items():
            totals[k] += v
    return totals


def count_by(rows, kind):
    counts = {}
    for r in rows:
        if r["kind"] == kind:
            counts[r["reason"]] = counts.get(r["reason"], 0) + 1
    return counts
