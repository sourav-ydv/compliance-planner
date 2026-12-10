import argparse
import os
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.api import DEFAULT_MODEL, models_path
from app.budget import BudgetLedger
from app.config import ConfigError, load_env_file, load_models
from app.evaluate import POINT_MODES, Judge, ModelPacers, load_scenarios, select_scenarios
from app.optimize import (FINALISTS, SCREEN_SIZE, SLACK, Search, errors_path, missing_key, optimize, selected_is_valid,
                          write_errors, write_report, write_selected)
from app.pipeline import MODES, Resources, pick_mode, pick_steps, pick_today, pick_top_k
from app.retry import MAX_ATTEMPTS
from tests.mock_llm import MockLLM
from tests.plan_replies import GOOD_NOT_ALLOWED, GOOD_PLAN, analysis_reply, chain_replies, reply_with, verdicts_reply


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Pick the cheapest model for each step that meets a quality bar.")
    ap.add_argument("--eval", default=str(ROOT / "eval" / "scenarios.jsonl"))
    ap.add_argument("--min-quality", type=float, default=0.8)
    ap.add_argument("--budget-usd", type=float, default=5.0)
    ap.add_argument("--models-file")
    ap.add_argument("--models")
    ap.add_argument("--steps")
    ap.add_argument("--mode", choices=MODES)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--screen-size", type=int, default=SCREEN_SIZE)
    ap.add_argument("--finalists", type=int, default=FINALISTS)
    ap.add_argument("--slack", type=float, default=SLACK)
    ap.add_argument("--points", choices=POINT_MODES, default="either")
    ap.add_argument("--judge")
    ap.add_argument("--top-k", type=int)
    ap.add_argument("--today")
    ap.add_argument("--out")
    ap.add_argument("--selected")
    ap.add_argument("--dry-run", action="store_true")
    return ap.parse_args(argv)


def output_paths(args):
    if args.dry_run:
        return (args.out or ROOT / "reports" / "optimize_dry_run.csv",
                args.selected or ROOT / "reports" / "selected_dry_run.yaml")
    return args.out or ROOT / "reports" / "optimize.csv", args.selected or ROOT / "config" / "selected.yaml"


def pick_candidates(catalog, ids):
    if not ids:
        return list(catalog.values())
    wanted = [i.strip() for i in ids.split(",") if i.strip()]
    unknown = [i for i in wanted if i not in catalog]
    if unknown:
        raise ValueError(f"unknown model ids in --models: {unknown}")
    return [catalog[i] for i in wanted]


def make_judge(args, catalog, pacer, ledger):
    if args.points == "keyword":
        return None
    judge_id = args.judge or os.environ.get("PLAN_MODEL") or DEFAULT_MODEL
    if judge_id not in catalog:
        raise ConfigError(f"judge model '{judge_id}' is not in the models file, set --judge")
    cfg = catalog[judge_id]
    if missing_key(cfg):
        raise ConfigError(f"judge model '{judge_id}': {missing_key(cfg)}")
    return Judge(cfg, pacer, ledger, MAX_ATTEMPTS)


def mock_reply():
    return chain_replies(analysis_reply(["static ip api key", "algo order tagging"]),
                         reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED), verdicts_reply(True, True))


def mock_catalog(catalog, url):
    fake = {}
    for model_id, cfg in catalog.items():
        base_url = url + "/v1" if cfg.api == "openai" else url
        limits = replace(cfg.limits, tokens_per_minute=None)
        fake[model_id] = replace(cfg, base_url=base_url, api_key_env="", limits=limits)
    return fake


def check_numbers(args):
    if args.budget_usd <= 0:
        raise ValueError("--budget-usd must be above 0")
    if args.screen_size < 1 or args.finalists < 1:
        raise ValueError("--screen-size and --finalists must be at least 1")


def setup(args, mock):
    check_numbers(args)
    catalog = load_models(models_path(args.models_file))
    if mock:
        catalog = mock_catalog(catalog, mock.url)
    ledger = BudgetLedger(args.budget_usd)
    pacer = ModelPacers()
    options = {"today": pick_today(args.today), "top_k": pick_top_k(args.top_k), "steps": pick_steps(args.steps),
               "mode": pick_mode(args.mode), "points": args.points, "attempts": MAX_ATTEMPTS,
               "point_judge": make_judge(args, catalog, pacer, ledger)}
    scenarios = select_scenarios(load_scenarios(args.eval), None, args.limit)
    return pick_candidates(catalog, args.models), scenarios, ledger, pacer, options


def print_run_facts(search, pacer, judge, ledger, args, out):
    print(f"spent ${ledger.spent_usd:.4f} of ${args.budget_usd:g}, calls refused by the budget: {ledger.refused}")
    used = ", ".join(f"{model_id}={n:,}" for model_id, n in pacer.tokens.items())
    print(f"tokens used this run per model: {used or 'none'} (free tiers also have a daily token limit per model)")
    if search.stop_reason:
        print(f"search stopped early: {search.stop_reason}")
    if judge and judge.errors:
        print(f"judge calls that failed and fell back to keyword scoring: {judge.errors}, last: {judge.last_error}")
    if search.errors:
        print(f"{len(search.errors)} scenario runs failed, details in {errors_path(out)}")
    print(f"wrote {out}")


def print_choice(chosen, met, args):
    t = chosen.trial
    verdict = "meets" if met else "does NOT meet"
    print(f"chosen: {chosen.name} ({t['stage']} on {t['scenarios']} scenarios) quality={t['quality']:.2f} "
          f"{verdict} min quality {args.min_quality}, cost_per_answer=${t['cost_per_answer_usd']:.4f}")


def save_selected(chosen, met, args, options, selected):
    if chosen.trial["errors"] and selected_is_valid(selected):
        print(f"NOT writing {selected}: the best run had {chosen.trial['errors']} failed scenarios, "
              f"so the existing file from an earlier valid run is kept")
        return
    write_selected(chosen, met, args.min_quality, options["mode"], options["today"], selected)
    if chosen.trial["errors"]:
        print(f"WARNING: {selected} written from a run with {chosen.trial['errors']} failed scenarios "
              f"because no valid file existed. Rerun optimize before trusting it")
    print(f"wrote {selected}")


def main(argv=None, resources=None):
    args = parse_args(argv)
    load_env_file()
    mock = MockLLM(reply=mock_reply()).start() if args.dry_run else None
    try:
        candidates, scenarios, ledger, pacer, options = setup(args, mock)
        out, selected = output_paths(args)
        search = Search(resources or Resources.load(), ledger, pacer, options, print, out)
        print(f"candidates={len(candidates)} scenarios={len(scenarios)} screen_size={args.screen_size} "
              f"steps={','.join(options['steps'])} mode={options['mode']} points={args.points} "
              f"min_quality={args.min_quality} budget=${args.budget_usd} dry_run={args.dry_run}")
        chosen, met = optimize(scenarios, candidates, options["steps"], args.min_quality, search, args.screen_size,
                               args.finalists, args.slack)
    except (ConfigError, ValueError, OSError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    finally:
        if mock:
            mock.stop()
    write_report(search.trials, out)
    write_errors(search.errors, errors_path(out))
    print_run_facts(search, pacer, options["point_judge"], ledger, args, out)
    if chosen is None:
        print(f"no candidate finished a run, {selected} not written. See {out}", file=sys.stderr)
        return 1
    print_choice(chosen, met, args)
    save_selected(chosen, met, args, options, selected)
    return 0


if __name__ == "__main__":
    sys.exit(main())
