import json
from pathlib import Path

from app.textnorm import skeleton

ROOT = Path(__file__).resolve().parent.parent
STATUS_WORDS = {"in_force": "in force", "partly_amended": "partly amended", "uncertain": "status uncertain",
                "superseded": "superseded"}


def load_terms(path=None):
    path = Path(path) if path else ROOT / "data" / "outline.json"
    return json.loads(path.read_text(encoding="utf-8"))


def doc_skeleton(corpus, doc_id):
    return "".join(text for (d, _), text in corpus.skeletons.items() if d == doc_id)


def found_terms(corpus, doc_id, terms):
    text = doc_skeleton(corpus, doc_id)
    return [t for t in terms if skeleton(t) in text]


def replaced_by(registry, doc_id):
    return [e["from"] for e in registry["edges"] if e["to"] == doc_id and e["relation"] in ("replaces", "amends")]


def status_text(registry, doc):
    text = STATUS_WORDS.get(doc.get("status"), doc.get("status", "in force"))
    newer = replaced_by(registry, doc["id"])
    return f"{text}, see {', '.join(newer)}" if newer else text


def doc_line(registry, doc, terms):
    head = f"{doc['id']} {doc['authority']} {doc['date']} {doc['title']} ({status_text(registry, doc)})"
    return f"{head}: {'; '.join(terms)}" if terms else head


def build_outline(corpus, terms=None):
    terms = load_terms() if terms is None else terms
    registry = corpus.registry
    lines = [doc_line(registry, d, found_terms(corpus, d["id"], terms.get(d["id"], [])))
             for d in registry["documents"]]
    return "\n".join(lines)
