import json

import pytest

from scripts.ingest import OVERLAP, WINDOW, chunk_text, windows

PROCESSED = "data/processed/chunks.jsonl"


def test_repaired_text_is_used_for_chunks():
    assert chunk_text("broken text", "repaired text") == "repaired text"


def test_missing_repair_keeps_original():
    assert chunk_text("original", None) == "original"


def test_repair_much_longer_than_original_is_ignored():
    original = "x" * 1000
    assert chunk_text(original, "y " * 1000) == original


def test_windows_are_small_and_overlap():
    text = " ".join(f"word{i}." for i in range(600))
    parts = windows(text)
    assert len(parts) > 1 and all(len(p) <= WINDOW for p in parts)
    assert parts[0][-OVERLAP // 2:] in parts[1]


def test_short_text_is_one_window():
    assert windows("short") == ["short"] and windows("") == []


def test_real_chunk_has_the_repaired_registration_sentence():
    try:
        with open(PROCESSED, encoding="utf-8") as f:
            chunks = [json.loads(line) for line in f]
    except FileNotFoundError:
        pytest.skip("run scripts/ingest.py first")
    texts = [c["text"] for c in chunks if c["doc_id"] == "03" and c["page"] == 3]
    assert any("wouldn’t" in t and "require registration" in t for t in texts)
