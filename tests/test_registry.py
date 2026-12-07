import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = json.loads((ROOT / "data" / "registry.json").read_text(encoding="utf-8"))
RELATIONS = {"amends", "replaces", "extends_timeline", "implements", "annexure_of", "clarifies", "supplements"}


def test_every_document_file_is_registered():
    on_disk = {p.name for p in (ROOT / "data" / "documents").iterdir()}
    registered = {d["file"] for d in REGISTRY["documents"]}
    assert on_disk == registered


def test_ids_are_unique_and_match_filename_prefix():
    ids = [d["id"] for d in REGISTRY["documents"]]
    assert len(ids) == len(set(ids)) == 16
    assert all(d["file"].startswith(d["id"]) for d in REGISTRY["documents"])


def test_edges_use_known_ids_and_relations():
    ids = {d["id"] for d in REGISTRY["documents"]}
    for e in REGISTRY["edges"]:
        assert e["from"] in ids and e["to"] in ids
        assert e["relation"] in RELATIONS


def test_replaced_documents_are_marked_superseded():
    status = {d["id"]: d["status"] for d in REGISTRY["documents"]}
    for e in REGISTRY["edges"]:
        if e["relation"] == "replaces":
            assert status[e["to"]] == "superseded"
            assert status[e["from"]] == "in_force"
