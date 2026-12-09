import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api import pick_models
from app.config import ConfigError
from app.llm import LLMError
from app.pipeline import MODES, BadModelOutput, BudgetExceeded, Resources, pick_mode, pick_steps, pick_top_k, run_plan


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Run the plan pipeline once and print the JSON result.")
    ap.add_argument("scenario")
    ap.add_argument("--model")
    ap.add_argument("--top-k", type=int)
    ap.add_argument("--steps")
    ap.add_argument("--mode", choices=MODES)
    ap.add_argument("--max-cost-usd", type=float)
    ap.add_argument("--models-file")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        models = pick_models(args.model, args.models_file)
        steps = pick_steps(args.steps)
        top_k = pick_top_k(args.top_k)
        mode = pick_mode(args.mode)
        chosen = " ".join(f"{step}={models[step].id}" for step in steps)
        print(f"steps: {chosen} top_k={top_k} mode={mode}", file=sys.stderr)
        result = run_plan(args.scenario, models, Resources.load(), top_k=top_k, steps=steps,
                          max_cost_usd=args.max_cost_usd, mode=mode)
    except (ConfigError, LLMError, BadModelOutput, BudgetExceeded) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(result), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
