import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import ConfigError
from app.evaluate import load_scenarios, select_scenarios
from app.pipeline import pick_top_k
from app.recall import add_miss_types, count_miss_types, load_point_pages, read_verdicts, scenario_rows, summarize
from app.retrieve import Retriever

FIELDS = ["id", "point_no", "status", "found", "pages", "answer", "miss_type", "point"]


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Check if retrieval finds the pages each key point rests on. No model.")
    ap.add_argument("--scenarios", default=str(ROOT / "eval" / "scenarios.jsonl"))
    ap.add_argument("--point-pages", default=str(ROOT / "eval" / "point_pages.json"))
    ap.add_argument("--top-k", type=int)
    ap.add_argument("--ids")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--answers")
    ap.add_argument("--compare")
    ap.add_argument("--out")
    return ap.parse_args(argv)


def saved_queries(path):
    if not path:
        return {}
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    return {a["id"]: (a.get("answer") or {}).get("queries", []) for a in saved}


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
        ids = [i.strip() for i in args.ids.split(",")] if args.ids else None
        scenarios = select_scenarios(load_scenarios(args.scenarios), ids, args.limit)
        point_pages = load_point_pages(args.point_pages)
        queries = saved_queries(args.answers)
        verdicts = read_verdicts(args.compare) if args.compare else {}
    except (ConfigError, ValueError, OSError, KeyError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    retriever = retriever or Retriever.load()
    rows = []
    for s in scenarios:
        hits = retriever.search_many([s["scenario"]] + queries.get(s["id"], []), k=k)
        rows.extend(scenario_rows(s, point_pages[s["id"]], hits))
    add_miss_types(rows, verdicts)
    print_rows(rows)
    summary = summarize(rows)
    print(f"top_k={k} queries={'saved' if args.answers else 'scenario only'} points={summary['points']} "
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
