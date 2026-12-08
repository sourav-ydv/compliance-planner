import json
from pathlib import Path

from app.textnorm import skeleton

ROOT = Path(__file__).resolve().parent.parent


class Corpus:
    def __init__(self, pages, registry=None, fixes=None):
        fixes = fixes or {}
        self.pages = {}
        self.skeletons = {}
        for p in pages:
            key = (p["doc_id"], p["page"])
            fixed = fixes.get(f"{p['doc_id']}:{p['page']}")
            self.pages[key] = fixed if fixed else p["text"]
            self.skeletons[key] = skeleton(p["text"] + "\n" + fixed) if fixed else skeleton(p["text"])
        self.registry = registry or {"documents": [], "edges": []}
        self.files = {d["file"]: d["id"] for d in self.registry["documents"]}

    @classmethod
    def load(cls, root=None):
        root = Path(root) if root else ROOT
        with open(root / "data" / "processed" / "pages.jsonl", encoding="utf-8") as f:
            pages = [json.loads(line) for line in f]
        registry_path = root / "data" / "registry.json"
        registry = json.loads(registry_path.read_text(encoding="utf-8")) if registry_path.exists() else None
        fixes_path = root / "data" / "page_fixes.json"
        fixes = json.loads(fixes_path.read_text(encoding="utf-8")) if fixes_path.exists() else None
        return cls(pages, registry, fixes)

    def doc_id(self, document):
        document = str(document).strip()
        if document in self.files:
            return self.files[document]
        prefix = document[:2]
        if prefix.isdigit() and any(k[0] == prefix for k in self.pages):
            return prefix
        return None

    def page_numbers(self, doc_id):
        return sorted(p for d, p in self.pages if d == doc_id)

    def text(self, doc_id, page):
        return self.pages.get((doc_id, page))
