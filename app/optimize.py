import csv
import math
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.config import STEP_NAMES
from app.evaluate import percentile, run_eval, summarize

SCREEN_SIZE = 4
FINALISTS = 3
SLACK = 0.15
ESTIMATE_MARGIN = 1.25
CSV_FIELDS = ["candidate", "analyse", "draft", "check", "stage", "scenarios", "errors", "accuracy",
              "hallucination_rate", "quote_rejection_rate", "repaired", "rejected", "quality", "cost_per_answer_usd", "latency_p50_ms",
              "latency_p95_ms", "spent_usd", "outcome", "reason", "tokens", "failed_scenarios"]
ERROR_FIELDS = ["candidate", "stage", "scenario", "error_type", "error", "steps"]


@dataclass
class Candidate:
    steps: dict
    rows: dict = field(default_factory=dict)
    trial: dict | None = None
    spent_usd: float = 0.0
    answers: int = 0

    @property
    def name(self):
        return " ".join(f"{step}={cfg.id}" for step, cfg in self.steps.items())

    def models(self):
        return {step: self.steps.get(step, self.steps["draft"]) for step in STEP_NAMES}

    def spend_per_answer(self):
        return self.spent_usd / self.answers if self.answers else 0.0

    def quality(self):
        return self.trial["quality"]

    def cost(self):
        return self.trial["cost_per_answer_usd"]


def missing_key(cfg):
    if cfg.api_key_env and not os.environ.get(cfg.api_key_env, "").strip():
        return f"{cfg.api_key_env} is not set"
    return ""


def price(cfg):
    return cfg.price_input + cfg.price_output


def screen_set(scenarios, size):
    groups = {}
    for s in scenarios:
        groups.setdefault(s.get("category", ""), []).append(s)
    picked = []
    while len(picked) < min(size, len(scenarios)):
        for group in groups.values():
            if group and len(picked) < size:
                picked.append(group.pop(0))
    return picked


def uniform(models, steps):
    return [Candidate({step: cfg for step in steps}) for cfg in sorted(models, key=price)]


def mixes(kept, steps):
    if len(steps) == 1 or len(kept) < 2:
        return []
    cheapest = min(kept, key=lambda c: c.cost())
    helper = cheapest.steps["draft"]
    found = []
    for leader in kept:
        if leader is not cheapest and leader.quality() > cheapest.quality():
            draft = leader.steps["draft"]
            found.append(Candidate({step: draft if step == "draft" else helper for step in steps}))
    return found


def blank_record(cand, stage):
    record = {name: "" for name in CSV_FIELDS}
    record.update({"candidate": cand.name, "stage": stage})
    record.update({step: cfg.id for step, cfg in cand.steps.items()})
    return record


def trial_record(cand, stage, scenarios, spent):
    rows = [cand.rows[s["id"]] for s in scenarios]
    summary = summarize(rows)
    latencies = [r["latency_ms"] for r in rows if not r["error"]]
    record = blank_record(cand, stage)
    record.update({"tokens": sum(r["input_tokens"] + r["output_tokens"] for r in rows),
                   "failed_scenarios": " ".join(r["id"] for r in rows if r["error"])})
    record.update({"scenarios": len(rows), "errors": summary["errors"], "accuracy": summary["accuracy"],
                   "hallucination_rate": summary["hallucination_rate"],
                   "quote_rejection_rate": summary["quote_rejection_rate"], "repaired": summary["repaired"],
                   "rejected": summary["rejected"], "quality": summary["quality"],
                   "cost_per_answer_usd": summary["cost_per_answer_usd"],
                   "latency_p50_ms": percentile(latencies, 50), "latency_p95_ms": percentile(latencies, 95),
                   "spent_usd": round(spent, 6)})
    return record


def mark(cand, outcome, reason):
    cand.trial["outcome"] = outcome
    cand.trial["reason"] = reason


class Search:
    def __init__(self, resources, ledger, pacer, options, progress=None, out=None):
        self.resources = resources
        self.out = out
        self.ledger = ledger
        self.pacer = pacer
        self.options = options
        self.progress = progress
        self.trials = []
        self.errors = []
        self.stopped = False
        self.stop_reason = ""

    def left_usd(self):
        if self.ledger.total_usd is None:
            return math.inf
        return self.ledger.total_usd - self.ledger.spent_usd

    def skip(self, cand, stage, reason):
        cand.trial = blank_record(cand, stage)
        mark(cand, "not run", reason)
        self.trials.append(cand.trial)

    def stop(self, reason):
        self.stopped = True
        self.stop_reason = self.stop_reason or reason

    def run(self, cand, scenarios, stage):
        todo = [s for s in scenarios if s["id"] not in cand.rows or cand.rows[s["id"]]["error"]]
        refused, spent = self.ledger.refused, self.ledger.spent_usd
        rows = run_eval(todo, cand.models(), self.resources, pacer=self.pacer, ledger=self.ledger,
                        progress=self.scenario_line, **self.options)
        cand.rows.update((r["id"], r) for r in rows)
        used = self.ledger.spent_usd - spent
        cand.spent_usd += used
        cand.answers += len(todo)
        cand.trial = trial_record(cand, stage, scenarios, used)
        self.trials.append(cand.trial)
        self.errors += [error_record(cand, stage, r) for r in rows if r["error"]]
        if self.ledger.refused > refused:
            self.stop("budget used up")
            mark(cand, "stopped", "budget ran out during this run, numbers are incomplete")
        elif any(r.get("daily_limit") for r in rows):
            self.stop("the provider's daily limit was reached")
            mark(cand, "stopped", "daily limit reached during this run, numbers are incomplete")
        self.report(cand)
        self.save()

    def save(self):
        if self.out:
            write_report(self.trials, self.out)
            write_errors(self.errors, errors_path(self.out))

    def scenario_line(self, row):
        if not self.progress:
            return
        if row["error"]:
            self.progress(f"  {row['id']}: ERROR {row['error']}")
            for note in row.get("error_steps", []):
                self.progress(f"    {note}")
        else:
            self.progress(f"  {row['id']}: quality={row['quality']:.2f} latency={row['latency_ms']}ms "
                          f"steps: {row['step_status']}")

    def report(self, cand):
        if self.progress:
            t = cand.trial
            failed = f" failed: {t['failed_scenarios']}" if t["failed_scenarios"] else ""
            self.progress(f"{t['stage']} {cand.name}: quality={t['quality']:.2f} errors={t['errors']}{failed} "
                          f"cost_per_answer=${t['cost_per_answer_usd']:.4f} spent=${t['spent_usd']:.4f} "
                          f"left=${self.left_usd():.4f}")


def error_record(cand, stage, row):
    return {"candidate": cand.name, "stage": stage, "scenario": row["id"], "error_type": row.get("error_type", ""),
            "error": row["error"], "steps": " | ".join(row.get("error_steps", []))}


def failed_reason(t):
    return f"{t['errors']} of {t['scenarios']} scenarios failed: {t['failed_scenarios']}"


def screen_outcome(cand, floor):
    t = cand.trial
    if t["errors"]:
        return "errors", failed_reason(t)
    if t["quality"] < floor:
        return "dropped", f"quality {t['quality']:.2f} below the screen floor {floor:.2f}"
    return "kept", ""


def screen_stage(cands, scenarios, floor, search, stage):
    ran, kept = [], []
    for cand in cands:
        if search.stopped:
            search.skip(cand, stage, f"not run: {search.stop_reason}")
            continue
        search.run(cand, scenarios, stage)
        if search.stopped:
            continue
        ran.append(cand)
        outcome, reason = screen_outcome(cand, floor)
        mark(cand, outcome, reason)
        if outcome == "kept":
            kept.append(cand)
    return ran, kept


def best(cands):
    return max(cands, key=lambda c: (-c.trial["errors"], c.quality(), -c.cost()))


def clean(cand):
    return not cand.trial["errors"] and cand.trial["outcome"] != "stopped"


def finalists(ran, kept):
    if not kept and ran:
        rescue = best([c for c in ran if clean(c)] or ran)
        if clean(rescue):
            mark(rescue, "kept", "no candidate reached the screen floor, kept the best one")
        else:
            mark(rescue, "errors", f"{failed_reason(rescue.trial)}; run in full anyway to retry them")
        kept = [rescue]
    return sorted(kept, key=lambda c: (c.cost(), -c.quality()))


def meets(cand, min_quality):
    return cand.trial["stage"] == "full" and not cand.trial["errors"] and cand.quality() >= min_quality


def full_stage(cands, scenarios, min_quality, search, limit):
    winner = None
    for n, cand in enumerate(cands):
        need = cand.spend_per_answer() * (len(scenarios) - len(cand.rows)) * ESTIMATE_MARGIN
        if winner:
            mark(cand, "dropped", f"not run in full: cheaper {winner.name} already met min quality")
        elif n >= limit:
            mark(cand, "dropped", f"not in the {limit} cheapest finalists")
        elif search.stopped:
            mark(cand, "dropped", f"not run in full: {search.stop_reason}")
        elif need > search.left_usd():
            mark(cand, "dropped", f"full run needs about ${need:.4f}, only ${search.left_usd():.4f} left")
        else:
            search.run(cand, scenarios, "full")
            if meets(cand, min_quality):
                winner = cand
    return winner


def full_outcome(cand, min_quality):
    t = cand.trial
    if t["errors"]:
        return "errors", failed_reason(t)
    return "dropped", f"quality {t['quality']:.2f} below {min_quality}"


def pick_pool(cands, ran):
    full = [c for c in cands if c.trial["stage"] == "full"]
    tried = [c for c in full + ran if c.trial["outcome"] != "stopped"]
    good_full = [c for c in full if clean(c)]
    return good_full or [c for c in tried if clean(c)] or tried


def choose(cands, ran, min_quality, winner):
    pool = pick_pool(cands, ran)
    if not pool:
        return None, False
    pick = winner or best(pool)
    for cand in cands:
        if cand is not pick and cand.trial["stage"] == "full" and cand.trial["outcome"] != "stopped":
            mark(cand, *full_outcome(cand, min_quality))
    if winner:
        mark(pick, "chosen", f"cheapest candidate with quality >= {min_quality}")
    elif pick.trial["errors"]:
        mark(pick, "errors", f"{failed_reason(pick.trial)}; every run had errors, so this is only the least bad")
    else:
        mark(pick, "chosen", f"no candidate reached quality {min_quality}, picked the best quality")
    return pick, winner is not None


def optimize(scenarios, models, steps, min_quality, search, screen_size=SCREEN_SIZE, limit=FINALISTS, slack=SLACK):
    usable = []
    for cfg in models:
        reason = missing_key(cfg)
        if reason:
            search.skip(Candidate({step: cfg for step in steps}), "skipped", reason)
        else:
            usable.append(cfg)
    subset = screen_set(scenarios, screen_size)
    floor = min_quality - slack
    ran, kept = screen_stage(uniform(usable, steps), subset, floor, search, "screen")
    ran_mix, kept_mix = screen_stage(mixes(kept, steps), subset, floor, search, "mix")
    ran, kept = ran + ran_mix, kept + kept_mix
    cands = finalists(ran, kept)
    winner = full_stage(cands, scenarios, min_quality, search, limit)
    return choose(cands, ran, min_quality, winner)


def write_report(trials, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(trials)
    return path


def errors_path(out):
    out = Path(out)
    return out.with_name(out.stem + "_errors.csv")


def write_errors(errors, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=ERROR_FIELDS)
        writer.writeheader()
        writer.writerows(errors)
    return path


def selected_is_valid(path):
    path = Path(path)
    if not path.exists():
        return False
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return False
    info = data.get("optimize") or {}
    return bool(data.get("steps")) and not info.get("errors")


def write_selected(cand, met, min_quality, mode, today, path):
    t = cand.trial
    data = {"steps": {step: cfg.id for step, cfg in cand.steps.items()},
            "optimize": {"date": today, "mode": mode, "min_quality": min_quality, "met_min_quality": met,
                         "stage": t["stage"], "scenarios": t["scenarios"], "errors": t["errors"],
                         "quality": t["quality"],
                         "accuracy": t["accuracy"], "hallucination_rate": t["hallucination_rate"],
                         "cost_per_answer_usd": t["cost_per_answer_usd"]}}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path
