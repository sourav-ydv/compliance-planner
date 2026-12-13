import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import ConfigError
from app.evaluate import load_scenarios, select_scenarios
from app.pipeline import MODES, flat_queries, pick_top_k, pick_topic_top_k, topic_hits
from app.recall import add_miss_types, count_miss_types, load_point_pages, read_verdicts, scenario_rows, summarize
from app.retrieve import Retriever

FIELDS = ["id", "point_no", "status", "found", "pages", "answer", "miss_type", "point"]


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Check if retrieval finds the pages each key point rests on. No model.")
    ap.add_argument("--scenarios", default=str(ROOT / "eval" / "scenarios.jsonl"))
    ap.add_argument("--point-pages", default=str(ROOT / "eval" / "point_pages.json"))
    ap.add_argument("--top-k", type=int)
    ap.add_argument("--topic-top-k", type=int)
    ap.add_argument("--ids")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--answers")
    ap.add_argument("--queries")
    ap.add_argument("--mode", choices=MODES, default="single")
    ap.add_argument("--compare")
    ap.add_argument("--out")
    return ap.parse_args(argv)


def saved_queries(path):
    if not path:
        return {}
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    return {a["id"]: (a.get("answer") or {}).get("queries", []) for a in saved}


def query_topics(path):
    if not path:
        return {}
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    return {sid: value["topics"] for sid, value in saved.items()}


def scenario_hits(retriever, scenario, topics, queries, mode, k, topic_k):
    if mode == "topics" and topics:
        used = set()
        return [h for t in topics for h in topic_hits(retriever, t, min(k, topic_k), used)]
    return retriever.search_many([scenario] + (flat_queries(topics) or queries), k=k)


def describe_queries(args):
    if args.queries:
        return f"from {Path(args.queries).name}"
    return "saved" if args.answers else "scenario only"


def write_rows(rows, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({**row, "found": " ".join(row["found"]), "pages": " ".join(row["pages"])})
    return path


def print_rows(rows):
    for r in rows:
        line = f"{r['id']:<38} P{r['point_no']:<2} {r['status']:<9} {len(r['found'])}/{len(r['pages'])}"
        if r.get("miss_type"):
            line += f"  answer missed it: {r['miss_type']}"
        print(line)


def main(argv=None, retriever=None):
    args = parse_args(argv)
    try:
        k = pick_top_k(args.top_k)
        topic_k = pick_topic_top_k(args.topic_top_k)
        ids = [i.strip() for i in args.ids.split(",")] if args.ids else None
        scenarios = select_scenarios(load_scenarios(args.scenarios), ids, args.limit)
        point_pages = load_point_pages(args.point_pages)
        queries = saved_queries(args.answers)
        topics = query_topics(args.queries)
        verdicts = read_verdicts(args.compare) if args.compare else {}
    except (ConfigError, ValueError, OSError, KeyError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    retriever = retriever or Retriever.load()
    rows = []
    for s in scenarios:
        hits = scenario_hits(retriever, s["scenario"], topics.get(s["id"], []), queries.get(s["id"], []), args.mode, k,
                             topic_k)
        rows.extend(scenario_rows(s, point_pages[s["id"]], hits))
    add_miss_types(rows, verdicts)
    print_rows(rows)
    summary = summarize(rows)
    print(f"top_k={k} topic_top_k={topic_k} mode={args.mode} queries={describe_queries(args)} points={summary['points']} "
          f"no_source={summary['no_source']}")
    print(f"recall_full={summary['recall_full']:.2f} (all pages found: {summary['full']}) "
          f"recall_some={summary['recall_some']:.2f} (at least one page: {summary['some']})")
    if verdicts:
        print("answer misses: " + ", ".join(f"{name}={n}" for name, n in sorted(count_miss_types(rows).items())))
    path = write_rows(rows, args.out or ROOT / "reports" / f"recall_k{k}.csv")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
