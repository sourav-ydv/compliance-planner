import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.api import pick_model, pick_models
from app.config import ConfigError
from app.budget import BudgetLedger
from app.evaluate import (POINT_MODES, Judge, ModelPacers, format_summary, load_scenarios, run_eval, select_scenarios,
                          summarize, write_answers, write_csv, write_summary_csv)
from app.pipeline import MODES, Resources, pick_mode, pick_steps, pick_today, pick_top_k, pick_topic_top_k
from app.retry import MAX_ATTEMPTS


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Run the eval scenarios against one model and score the answers.")
    ap.add_argument("--model")
    ap.add_argument("--models-file")
    ap.add_argument("--scenarios", default=str(ROOT / "eval" / "scenarios.jsonl"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--ids")
    ap.add_argument("--top-k", type=int)
    ap.add_argument("--topic-top-k", type=int)
    ap.add_argument("--steps")
    ap.add_argument("--mode", choices=MODES)
    ap.add_argument("--delay-s", type=float, default=0.0)
    ap.add_argument("--tokens-per-minute", type=int)
    ap.add_argument("--judge")
    ap.add_argument("--points", choices=POINT_MODES, default="keyword")
    ap.add_argument("--points-judge")
    ap.add_argument("--max-judge-usd", type=float)
    ap.add_argument("--today")
    ap.add_argument("--out")
    return ap.parse_args(argv)


def pick_ids(text):
    return [i.strip() for i in text.split(",") if i.strip()] if text else None


def make_judge(model_id, args, pacer, ledger):
    if not model_id:
        return None
    return Judge(pick_model(model_id, args.models_file), pacer, ledger, MAX_ATTEMPTS)


def make_point_judge(args, pacer, ledger):
    if args.points == "keyword":
        return None
    if not args.points_judge:
        raise ValueError(f"--points {args.points} needs --points-judge MODEL")
    return make_judge(args.points_judge, args, pacer, ledger)


def describe_models(models, steps):
    return " ".join(f"{step}={models[step].id}" for step in steps)


def report_name(models, steps, mode="single"):
    suffix = "_topics" if mode == "topics" else ""
    return f"eval_{models['draft'].id}_{'-'.join(steps)}{suffix}.csv"


def side_paths(path):
    path = Path(path)
    answers = path.with_name("answers_" + path.stem.removeprefix("eval_") + ".json")
    return answers, path.with_name(path.stem + "_summary.csv")


def print_row(row):
    status = row["error"] or (f"accuracy={row['accuracy']:.2f} rejected={row['rejected']} "
                              f"unbacked_claims={row['unbacked_claims']} hallucination={row['hallucination_rate']:.2f}")
    if row.get("incomplete"):
        status += " INCOMPLETE"
    print(f"{row['id']}: {status}", flush=True)


def main(argv=None, resources=None):
    args = parse_args(argv)
    try:
        models = pick_models(args.model, args.models_file)
        steps = pick_steps(args.steps)
        mode = pick_mode(args.mode)
        scenarios = select_scenarios(load_scenarios(args.scenarios), pick_ids(args.ids), args.limit)
        top_k = pick_top_k(args.top_k)
        topic_top_k = pick_topic_top_k(args.topic_top_k)
        today = pick_today(args.today)
        pacer = ModelPacers(args.tokens_per_minute)
        ledger = BudgetLedger(args.max_judge_usd) if args.max_judge_usd else None
        judge = make_judge(args.judge, args, pacer, ledger)
        point_judge = make_point_judge(args, pacer, ledger)
    except (ConfigError, ValueError, OSError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    tpm = "from config" if args.tokens_per_minute is None else (args.tokens_per_minute or "off")
    print(f"steps: {describe_models(models, steps)} scenarios={len(scenarios)} top_k={top_k} "
          f"topic_top_k={topic_top_k} tokens_per_minute={tpm} judge={args.judge or 'off'} points={args.points} mode={mode} today={today}")
    rows = run_eval(scenarios, models, resources or Resources.load(), pacer=pacer, today=today, top_k=top_k,
                    delay_s=args.delay_s, judge=judge, progress=print_row, steps=steps, points=args.points,
                    point_judge=point_judge, mode=mode, topic_top_k=topic_top_k)
    path = write_csv(rows, args.out or ROOT / "reports" / report_name(models, steps, mode))
    answers_path, summary_path = side_paths(path)
    summary = summarize(rows)
    write_answers(rows, answers_path)
    write_summary_csv(summary, summary_path)
    print(format_summary(summary, rows))
    print(f"pacing waits: {pacer.waited_s:.1f}s in total, not counted in latency")
    print(f"wrote {path}")
    print(f"wrote {summary_path}")
    print(f"wrote {answers_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
