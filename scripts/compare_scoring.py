import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.api import pick_model
from app.budget import BudgetLedger
from app.config import ConfigError
from app.evaluate import (Judge, ModelPacers, answer_text, keyword_hit, load_answers, load_scenarios, quality,
                          readable_answer, scenario_accuracy, share)
from app.retry import MAX_ATTEMPTS

METHODS = ("keyword", "judge", "either")
FIELDS = ["id", "point", "keywords", "keyword_hit", "judge_verdict"]


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Score saved answers with the keyword check and a judge model.")
    ap.add_argument("--answers", required=True)
    ap.add_argument("--judge", required=True)
    ap.add_argument("--models-file")
    ap.add_argument("--scenarios", default=str(ROOT / "eval" / "scenarios.jsonl"))
    ap.add_argument("--tokens-per-minute", type=int)
    ap.add_argument("--max-judge-usd", type=float, default=0.05)
    ap.add_argument("--out")
    return ap.parse_args(argv)


def verdict_name(verdict):
    return {True: "yes", False: "no", None: "error"}[verdict]


def judge_scenario(scenario, answer, judge):
    text, readable = answer_text(answer), readable_answer(answer)
    rows = []
    for p in scenario["key_points"]:
        rows.append({"id": scenario["id"], "point": p["point"], "keywords": " & ".join(p["keywords"]),
                     "keyword_hit": keyword_hit(p, text), "judge_verdict": judge.covers(p["point"], readable)})
    return rows


def method_hit(row, method):
    judge = row["keyword_hit"] if row["judge_verdict"] is None else row["judge_verdict"]
    if method == "keyword":
        return row["keyword_hit"]
    if method == "judge":
        return judge
    return row["keyword_hit"] or judge


def count_cases(rows):
    judged = [r for r in rows if r["judge_verdict"] is not None]
    return {"both_hit": sum(r["keyword_hit"] and r["judge_verdict"] for r in judged),
            "keyword_miss_judge_hit": sum(not r["keyword_hit"] and r["judge_verdict"] for r in judged),
            "keyword_hit_judge_miss": sum(r["keyword_hit"] and not r["judge_verdict"] for r in judged),
            "both_miss": sum(not r["keyword_hit"] and not r["judge_verdict"] for r in judged),
            "judge_errors": len(rows) - len(judged)}


def hallucination_rate(answers):
    counts = [a.citation_counts for a in answers]
    rejected = sum(c["rejected"] for c in counts)
    return share(rejected, sum(c["verified"] + c["fixed"] + c["rejected"] for c in counts))


def method_scores(scenarios, answers, rows):
    rate = hallucination_rate([answers[s["id"]] for s in scenarios])
    scores = {}
    for method in METHODS:
        accuracies = []
        for s in scenarios:
            hits = sum(method_hit(r, method) for r in rows if r["id"] == s["id"])
            accuracies.append(scenario_accuracy(s, answers[s["id"]], hits))
        accuracy = share(sum(accuracies), len(accuracies))
        scores[method] = {"accuracy": accuracy, "quality": quality(accuracy, rate)}
    return scores


def compare(scenarios, answers, judge):
    scenarios = [s for s in scenarios if s["id"] in answers]
    rows = []
    for s in scenarios:
        rows += judge_scenario(s, answers[s["id"]], judge)
    return rows, count_cases(rows), method_scores(scenarios, answers, rows)


def mark(hit):
    return "hit" if hit else "miss"


def print_table(rows):
    print(f"{'scenario':<34} {'keyword':<8} {'judge':<6} point")
    for r in rows:
        print(f"{r['id'][:34]:<34} {mark(r['keyword_hit']):<8} {verdict_name(r['judge_verdict']):<6} {r['point'][:70]}")


def write_rows(rows, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        for r in rows:
            writer.writerow({**r, "keyword_hit": mark(r["keyword_hit"]), "judge_verdict": verdict_name(r["judge_verdict"])})
    return path


def default_out(answers_path):
    stem = Path(answers_path).stem.removeprefix("answers_")
    return ROOT / "reports" / f"compare_{stem}.csv"


def main(argv=None):
    args = parse_args(argv)
    try:
        answers = load_answers(args.answers)
        scenarios = load_scenarios(args.scenarios)
        cfg = pick_model(args.judge, args.models_file)
    except (ConfigError, ValueError, OSError, KeyError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    judge = Judge(cfg, ModelPacers(args.tokens_per_minute), BudgetLedger(args.max_judge_usd), MAX_ATTEMPTS)
    print(f"answers={len(answers)} judge={cfg.id} max_judge_usd={args.max_judge_usd}")
    rows, cases, scores = compare(scenarios, answers, judge)
    print_table(rows)
    print(" ".join(f"{k}={v}" for k, v in cases.items()))
    for method, s in scores.items():
        print(f"{method}: accuracy={s['accuracy']:.2f} quality={s['quality']:.2f}")
    print(f"judge calls={judge.calls} errors={judge.errors} skipped_by_budget={judge.skipped} "
          f"judge_cost=${judge.cost_usd:.4f}")
    print(f"wrote {write_rows(rows, args.out or default_out(args.answers))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
