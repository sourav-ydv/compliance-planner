import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

K1 = 1.5
B = 0.75
STATUS_FACTOR = {"in_force": 1.0, "partly_amended": 0.9, "uncertain": 0.6, "superseded": 0.3}
CHANGING_RELATIONS = {"amends", "replaces", "supplements"}
MAX_PER_DOC = 5
STOPWORDS = set("a an and are as at be by for from has have in is it of on or that the to was were will with".split())


def tokenize(text):
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [w for w in words if w not in STOPWORDS]


@dataclass
class Hit:
    chunk_id: str
    doc_id: str
    page: int
    text: str
    score: float
    status: str
    changed_by: list = field(default_factory=list)
    note: str = ""


class Retriever:
    def __init__(self, chunks, registry=None):
        registry = registry or {"documents": [], "edges": []}
        self.chunks = chunks
        self.status = {d["id"]: d.get("status", "in_force") for d in registry["documents"]}
        self.notes = {d["id"]: d.get("note", "") for d in registry["documents"]}
        self.changed_by = {}
        for edge in registry["edges"]:
            if edge["relation"] in CHANGING_RELATIONS:
                self.changed_by.setdefault(edge["to"], []).append(edge["from"])
        self.counts = [Counter(tokenize(c["text"])) for c in chunks]
        self.lengths = [sum(c.values()) for c in self.counts]
        self.avg_len = sum(self.lengths) / len(chunks) if chunks else 0
        self.doc_freq = Counter()
        for counts in self.counts:
            self.doc_freq.update(counts.keys())

    @classmethod
    def load(cls, root=None):
        root = Path(root) if root else ROOT
        with open(root / "data" / "processed" / "chunks.jsonl", encoding="utf-8") as f:
            chunks = [json.loads(line) for line in f]
        registry = json.loads((root / "data" / "registry.json").read_text(encoding="utf-8"))
        return cls(chunks, registry)

    def idf(self, word):
        total = len(self.chunks)
        freq = self.doc_freq.get(word, 0)
        return math.log(1 + (total - freq + 0.5) / (freq + 0.5))

    def bm25(self, i, words):
        counts, length = self.counts[i], self.lengths[i]
        score = 0.0
        for word in words:
            n = counts.get(word, 0)
            if n:
                score += self.idf(word) * n * (K1 + 1) / (n + K1 * (1 - B + B * length / self.avg_len))
        return score

    def search(self, query, k=8, max_per_doc=MAX_PER_DOC):
        words = tokenize(query)
        scored = []
        for i, chunk in enumerate(self.chunks):
            raw = self.bm25(i, words)
            if raw > 0:
                status = self.status.get(chunk["doc_id"], "in_force")
                scored.append((raw * STATUS_FACTOR.get(status, 1.0), i, status))
        scored.sort(key=lambda s: -s[0])
        hits = []
        per_doc = Counter()
        for score, i, status in scored:
            chunk = self.chunks[i]
            if per_doc[chunk["doc_id"]] >= max_per_doc:
                continue
            per_doc[chunk["doc_id"]] += 1
            hits.append(Hit(chunk["chunk_id"], chunk["doc_id"], chunk["page"], chunk["text"],
                            round(score, 4), status, self.changed_by.get(chunk["doc_id"], []),
                            self.notes.get(chunk["doc_id"], "")))
            if len(hits) == k:
                break
        return hits

    def search_many(self, queries, k=8, max_per_doc=MAX_PER_DOC, skip=()):
        depth = k + len(skip)
        lists = [self.search(q, k=depth, max_per_doc=max_per_doc) for q in queries]
        hits, seen, per_doc = [], set(skip), Counter()
        for rank in range(depth):
            for results in lists:
                if rank >= len(results):
                    continue
                hit = results[rank]
                if hit.chunk_id in seen or per_doc[hit.doc_id] >= max_per_doc:
                    continue
                seen.add(hit.chunk_id)
                per_doc[hit.doc_id] += 1
                hits.append(hit)
                if len(hits) == k:
                    return hits
        return hits
