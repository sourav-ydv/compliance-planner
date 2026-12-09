import csv
import json
from pathlib import Path

from app.textnorm import skeleton

ROOT = Path(__file__).resolve().parent.parent


def load_point_pages(path=None):
    path = Path(path) if path else ROOT / "eval" / "point_pages.json"
    return json.loads(path.read_text(encoding="utf-8"))


def page_key(doc_id, page):
    return f"{doc_id}:{page}"


def scenario_citations(scenario):
    citations = list(scenario.get("citations", []))
    for item in scenario.get("not_allowed", []):
        citations.extend(item.get("citations", []))
    return citations


def quotes_by_page(scenario):
    quotes = {}
    for c in scenario_citations(scenario):
        quotes.setdefault(page_key(c["document"][:2], c["page"]), set()).add(skeleton(c["quote"]))
    return quotes


def seen_pages(hits, quotes):
    texts = [skeleton(hit.text) for hit in hits]
    return {key for key, qs in quotes.items() if any(q in text for q in qs for text in texts)}


def point_status(pages, seen):
    if not pages:
        return "no source"
    found = sum(p in seen for p in pages)
    if found == len(pages):
        return "full"
    return "part" if found else "none"


def scenario_rows(scenario, point_pages, hits):
    seen = seen_pages(hits, quotes_by_page(scenario))
    rows = []
    for n, (point, pages) in enumerate(zip(scenario["key_points"], point_pages), 1):
        rows.append({"id": scenario["id"], "point_no": n, "point": point["point"], "pages": pages,
                     "found": [p for p in pages if p in seen], "status": point_status(pages, seen)})
    return rows


def summarize(rows):
    scored = [r for r in rows if r["status"] != "no source"]
    full = sum(r["status"] == "full" for r in scored)
    some = sum(r["status"] in ("full", "part") for r in scored)
    total = len(scored)
    return {"points": total, "full": full, "some": some, "no_source": len(rows) - total,
            "recall_full": round(full / total, 2) if total else 0.0,
            "recall_some": round(some / total, 2) if total else 0.0}


def read_verdicts(path):
    verdicts = {}
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row.get("judge_verdict") in ("yes", "no", "True", "False"):
                hit = row["judge_verdict"] in ("yes", "True")
            else:
                hit = row.get("keyword_hit") in ("hit", "True")
            verdicts[(row["id"], row["point"])] = hit
    return verdicts


def miss_type(status):
    return {"full": "draft miss", "part": "partly retrieved", "none": "retrieval miss"}.get(status, "no source")


def add_miss_types(rows, verdicts):
    for row in rows:
        hit = verdicts.get((row["id"], row["point"]))
        row["answer"] = "" if hit is None else ("hit" if hit else "miss")
        row["miss_type"] = miss_type(row["status"]) if hit is False else ""
    return rows


def count_miss_types(rows):
    counts = {}
    for row in rows:
        if row.get("miss_type"):
            counts[row["miss_type"]] = counts.get(row["miss_type"], 0) + 1
    return counts
