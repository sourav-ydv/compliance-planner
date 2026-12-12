import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.corpus import Corpus
from app.diagnose import count_by, counts_line, diagnose, load_saved, saved_counts, total_counts
from app.evaluate import load_scenarios, word_weights
from app.recall import load_point_pages, read_verdicts

FIELDS = ["id", "kind", "item", "reason", "detail"]


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Explain flagged items and missed points in saved answers. No model.")
    ap.add_argument("answers")
    ap.add_argument("--scenarios", default=str(ROOT / "eval" / "scenarios.jsonl"))
    ap.add_argument("--point-pages", default=str(ROOT / "eval" / "point_pages.json"))
    ap.add_argument("--compare")
    ap.add_argument("--out")
    return ap.parse_args(argv)


def default_out(answers):
    return ROOT / "reports" / f"diagnose_{Path(answers).stem.removeprefix('answers_')}.csv"


def write_rows(rows, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def print_scenario(saved, rows):
    print(f"== {saved['id']}  {counts_line(saved_counts(saved))}")
    for r in rows:
        print(f"  {r['kind'].upper():<8} {r['item']:<14} {r['reason']}")
        print(f"           {r['detail']}")


def print_totals(rows, saved_answers):
    print(f"== totals  {counts_line(total_counts(saved_answers))}")
    for kind in ("rejected", "removed", "flag", "miss"):
        for reason, n in sorted(count_by(rows, kind).items(), key=lambda x: -x[1]):
            print(f"  {kind:<8} {n:>3}  {reason}")


def main(argv=None, corpus=None):
    args = parse_args(argv)
    sys.stdout.reconfigure(errors="replace")
    try:
        saved_answers = load_saved(args.answers)
        scenarios = load_scenarios(args.scenarios)
        point_pages = load_point_pages(args.point_pages)
        verdicts = read_verdicts(args.compare) if args.compare else {}
    except (ValueError, OSError, KeyError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    corpus = corpus or Corpus.load()
    rows = diagnose(corpus, word_weights(corpus), scenarios, saved_answers, point_pages, verdicts)
    for saved in saved_answers:
        print_scenario(saved, [r for r in rows if r["id"] == saved["id"]])
    print_totals(rows, saved_answers)
    print(f"points scored by {'judge verdicts from ' + Path(args.compare).name if verdicts else 'keywords'}")
    print(f"wrote {write_rows(rows, args.out or default_out(args.answers))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
