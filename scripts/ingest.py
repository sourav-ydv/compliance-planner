import json
import re
import sys
from pathlib import Path

import pymupdf
from docx import Document

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "data" / "documents"
OUT = ROOT / "data" / "processed"
FIXES = ROOT / "data" / "page_fixes.json"
WINDOW = 800
OVERLAP = 150
MAX_FIX_GROWTH = 1.5


def normalize(text):
    text = text.replace("\u00ad", "")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def read_pdf(path):
    pages = []
    with pymupdf.open(path) as pdf:
        for i, page in enumerate(pdf, start=1):
            pages.append({"page": i, "text": normalize(page.get_text("text"))})
    return pages


def read_docx(path):
    doc = Document(path)
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return [{"page": 1, "text": normalize("\n".join(parts))}]


def windows(text):
    if len(text) <= WINDOW:
        return [text] if text else []
    out, start = [], 0
    while start < len(text):
        end = min(start + WINDOW, len(text))
        if end < len(text):
            cut = max(text.rfind("\n", start, end), text.rfind(". ", start, end))
            if cut > start + WINDOW // 2:
                end = cut + 1
        out.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - OVERLAP, start + 1)
    return out


def load_fixes():
    return json.loads(FIXES.read_text(encoding="utf-8")) if FIXES.exists() else {}


def chunk_text(text, fix):
    if fix and len(fix) <= MAX_FIX_GROWTH * len(text) + 200:
        return fix
    return text


def main():
    fixes = load_fixes()
    OUT.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in DOCS.iterdir() if p.suffix.lower() in {".pdf", ".docx"})
    if not files:
        sys.exit("no documents found in data/documents")
    registry, chunks, n_pages = [], [], 0
    with open(OUT / "pages.jsonl", "w", encoding="utf-8") as pf:
        for path in files:
            doc_id = path.name[:2]
            pages = read_pdf(path) if path.suffix.lower() == ".pdf" else read_docx(path)
            registry.append({"doc_id": doc_id, "file": path.name, "pages": len(pages), "chars": sum(len(p["text"]) for p in pages)})
            for p in pages:
                n_pages += 1
                pf.write(json.dumps({"doc_id": doc_id, "file": path.name, **p}, ensure_ascii=False) + "\n")
                text = chunk_text(p["text"], fixes.get(f"{doc_id}:{p['page']}"))
                for j, w in enumerate(windows(text)):
                    chunks.append({"chunk_id": f"{doc_id}-p{p['page']}-{j}", "doc_id": doc_id, "file": path.name, "page": p["page"], "text": w})
    with open(OUT / "chunks.jsonl", "w", encoding="utf-8") as cf:
        for c in chunks:
            cf.write(json.dumps(c, ensure_ascii=False) + "\n")
    (OUT / "registry_auto.json").write_text(json.dumps(registry, indent=2), encoding="utf-8")
    empty = [r["file"] for r in registry if r["chars"] < 200]
    print(f"documents={len(registry)} pages={n_pages} chunks={len(chunks)}")
    if empty:
        print("LOW TEXT:", empty)


if __name__ == "__main__":
    main()