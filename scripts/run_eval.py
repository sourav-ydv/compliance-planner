import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.api import pick_model
from app.config import ConfigError
from app.evaluate import (Judge, TokenPacer, format_summary, load_scenarios, run_eval, select_scenarios, summarize,
                          write_csv)
from app.pipeline import Resources, pick_top_k


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Run the eval scenarios against one model and score the answers.")
    ap.add_argument("--model")
    ap.add_argument("--models-file")
    ap.add_argument("--scenarios", default=str(ROOT / "eval" / "scenarios.jsonl"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--ids")
    ap.add_argument("--top-k", type=int)
    ap.add_argument("--delay-s", type=float, default=0.0)
    ap.add_argument("--tokens-per-minute", type=int)
    ap.add_argument("--judge")
    ap.add_argument("--today")
    ap.add_argument("--out")
    return ap.parse_args(argv)


def pick_ids(text):
    return [i.strip() for i in text.split(",") if i.strip()] if text else None


def make_judge(args, cfg, pacer):
    if not args.judge:
        return None
    judge_cfg = pick_model(args.judge, args.models_file)
    if judge_cfg.id == cfg.id:
        return Judge(judge_cfg, pacer)
    return Judge(judge_cfg, TokenPacer(judge_cfg.limits.tokens_per_minute))


def print_row(row):
    status = row["error"] or f"accuracy={row['accuracy']:.2f} rejected={row['rejected']} unsupported={row['unsupported_claims']}"
    print(f"{row['id']}: {status}", flush=True)


def main(argv=None, resources=None):
    args = parse_args(argv)
    try:
        cfg = pick_model(args.model, args.models_file)
        scenarios = select_scenarios(load_scenarios(args.scenarios), pick_ids(args.ids), args.limit)
        top_k = pick_top_k(args.top_k)
        tpm = cfg.limits.tokens_per_minute if args.tokens_per_minute is None else args.tokens_per_minute
        pacer = TokenPacer(tpm or None)
        judge = make_judge(args, cfg, pacer)
    except (ConfigError, ValueError, OSError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(f"model={cfg.id} scenarios={len(scenarios)} tokens_per_minute={tpm or 'off'} judge={args.judge or 'off'}")
    rows = run_eval(scenarios, cfg, resources or Resources.load(), pacer=pacer, today=args.today, top_k=top_k,
                    delay_s=args.delay_s, judge=judge, progress=print_row)
    path = write_csv(rows, args.out or ROOT / "reports" / f"eval_{cfg.id}.csv")
    print(format_summary(summarize(rows), rows))
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
