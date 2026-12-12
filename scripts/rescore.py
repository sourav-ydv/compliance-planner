import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.api import pick_model
from app.budget import BudgetLedger
from app.config import ConfigError
from app.evaluate import (Judge, ModelPacers, answer_text, hallucination_counts, load_answers, load_scenarios,
                          missed_points, quality, rates, scenario_accuracy, share)
from app.retry import MAX_ATTEMPTS

FIELDS = ["id", "file", "accuracy", "quotes", "rejected", "claims", "unbacked", "quote_rejection_rate",
          "hallucination_rate", "quality", "incomplete"]


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Score saved answers files again, offline, as one combined report.")
    ap.add_argument("answers", nargs="+")
    ap.add_argument("--scenarios", action="append")
    ap.add_argument("--judge")
    ap.add_argument("--models-file")
    ap.add_argument("--max-judge-usd", type=float, default=0.05)
    ap.add_argument("--tokens-per-minute", type=int)
    ap.add_argument("--out", default=str(ROOT / "reports" / "rescore.csv"))
    return ap.parse_args(argv)


def load_all(paths):
    answers, files = {}, {}
    for path in paths:
        for scenario_id, answer in load_answers(path).items():
            answers[scenario_id] = answer
            files[scenario_id] = Path(path).name
    return answers, files


def load_scenario_files(paths):
    scenarios = []
    for path in paths:
        scenarios += load_scenarios(path)
    return scenarios


def score_answer(scenario, answer, judge=None):
    missed = missed_points(scenario, answer_text(answer))
    accuracy = scenario_accuracy(scenario, answer, len(scenario["key_points"]) - len(missed))
    parts = hallucination_counts(answer, judge)
    found = rates([parts])
    return {"id": scenario["id"], "accuracy": accuracy, **parts, **found,
            "quality": quality(accuracy, found["hallucination_rate"]), "incomplete": int(answer.incomplete)}


def rescore(scenarios, answers, files, judge=None):
    rows = []
    for s in scenarios:
        if s["id"] in answers:
            rows.append(dict(score_answer(s, answers[s["id"]], judge), file=files[s["id"]]))
    return rows


def combine(rows, scenarios):
    found = rates(rows)
    accuracy = share(sum(r["accuracy"] for r in rows), len(rows))
    return {"scenarios": len(scenarios), "scored": len(rows),
            "missing": [s["id"] for s in scenarios if s["id"] not in {r["id"] for r in rows}],
            "accuracy": accuracy, **found, "quality": quality(accuracy, found["hallucination_rate"]),
            "incomplete": sum(r["incomplete"] for r in rows)}


def print_table(rows, total):
    print(f"{'scenario':<34} {'acc':>5} {'quotes':>6} {'rej':>4} {'claims':>6} {'unbck':>5} {'halluc':>6} "
          f"{'quality':>7}  file")
    for r in rows:
        print(f"{r['id'][:34]:<34} {r['accuracy']:>5.2f} {r['quotes']:>6} {r['rejected']:>4} {r['claims']:>6} "
              f"{r['unbacked']:>5} {r['hallucination_rate']:>6.2f} {r['quality']:>7.2f}  {r['file']}"
              + ("  INCOMPLETE" if r["incomplete"] else ""))
    print(f"scored {total['scored']} of {total['scenarios']} scenarios, incomplete answers {total['incomplete']}")
    if total["missing"]:
        print(f"missing (no saved answer): {' '.join(total['missing'])}")
    print(f"accuracy={total['accuracy']:.2f} hallucination_rate={total['hallucination_rate']:.2f} "
          f"quote_rejection_rate={total['quote_rejection_rate']:.2f} unbacked_claim_rate={total['unbacked_claim_rate']:.2f} "
          f"quality={total['quality']:.2f}")


def write_rows(rows, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r[k] for k in FIELDS})
    return path


def make_judge(args):
    if not args.judge:
        return None
    cfg = pick_model(args.judge, args.models_file)
    return Judge(cfg, ModelPacers(args.tokens_per_minute), BudgetLedger(args.max_judge_usd), MAX_ATTEMPTS)


def main(argv=None):
    args = parse_args(argv)
    try:
        answers, files = load_all(args.answers)
        scenarios = load_scenario_files(args.scenarios or [ROOT / "eval" / "scenarios.jsonl"])
        judge = make_judge(args)
    except (ConfigError, ValueError, OSError, KeyError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    unknown = sorted(set(answers) - {s["id"] for s in scenarios})
    if unknown:
        print(f"skipped answers with no scenario: {' '.join(unknown)}")
    rows = rescore(scenarios, answers, files, judge)
    print_table(rows, combine(rows, scenarios))
    if judge:
        print(f"judge={judge.cfg.id} calls={judge.calls} errors={judge.errors} skipped_by_budget={judge.skipped} "
              f"judge_cost=${judge.cost_usd:.4f}")
    print(f"wrote {write_rows(rows, args.out)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
