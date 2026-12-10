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
              "hallucination_rate", "repaired", "rejected", "quality", "cost_per_answer_usd", "latency_p50_ms",
              "latency_p95_ms", "spent_usd", "outcome", "reason"]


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
    record.update({"scenarios": len(rows), "errors": summary["errors"], "accuracy": summary["accuracy"],
                   "hallucination_rate": summary["hallucination_rate"], "repaired": summary["repaired"],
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
        self.stopped = False

    def left_usd(self):
        if self.ledger.total_usd is None:
            return math.inf
        return self.ledger.total_usd - self.ledger.spent_usd

    def skip(self, cand, stage, reason):
        cand.trial = blank_record(cand, stage)
        mark(cand, "not run", reason)
        self.trials.append(cand.trial)

    def run(self, cand, scenarios, stage):
        todo = [s for s in scenarios if s["id"] not in cand.rows]
        refused, spent = self.ledger.refused, self.ledger.spent_usd
        rows = run_eval(todo, cand.models(), self.resources, pacer=self.pacer, ledger=self.ledger, **self.options)
        cand.rows.update((r["id"], r) for r in rows)
        used = self.ledger.spent_usd - spent
        cand.spent_usd += used
        cand.answers += len(todo)
        cand.trial = trial_record(cand, stage, scenarios, used)
        self.trials.append(cand.trial)
        if self.ledger.refused > refused:
            self.stopped = True
            mark(cand, "stopped", "budget ran out during this run, numbers are incomplete")
        self.report(cand)
        if self.out:
            write_report(self.trials, self.out)

    def report(self, cand):
        if self.progress:
            t = cand.trial
            self.progress(f"{t['stage']} {cand.name}: quality={t['quality']:.2f} errors={t['errors']} "
                          f"cost_per_answer=${t['cost_per_answer_usd']:.4f} spent=${t['spent_usd']:.4f} "
                          f"left=${self.left_usd():.4f}")


def screen_reason(cand, floor):
    t = cand.trial
    if t["errors"]:
        return f"{t['errors']} of {t['scenarios']} scenarios failed"
    if t["quality"] < floor:
        return f"quality {t['quality']:.2f} below the screen floor {floor:.2f}"
    return ""


def screen_stage(cands, scenarios, floor, search, stage):
    ran, kept = [], []
    for cand in cands:
        if search.stopped:
            search.skip(cand, stage, "budget used up before this run")
            continue
        search.run(cand, scenarios, stage)
        if search.stopped:
            continue
        ran.append(cand)
        reason = screen_reason(cand, floor)
        if reason:
            mark(cand, "dropped", reason)
        else:
            mark(cand, "kept", "")
            kept.append(cand)
    return ran, kept


def best(cands):
    return max(cands, key=lambda c: (-c.trial["errors"], c.quality(), -c.cost()))


def finalists(ran, kept):
    if not kept and ran:
        rescue = best(ran)
        mark(rescue, "kept", "no candidate reached the screen floor, kept the best one")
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
            mark(cand, "dropped", "not run in full: budget used up")
        elif need > search.left_usd():
            mark(cand, "dropped", f"full run needs about ${need:.4f}, only ${search.left_usd():.4f} left")
        else:
            search.run(cand, scenarios, "full")
            if meets(cand, min_quality):
                winner = cand
    return winner


def full_reason(cand, min_quality):
    t = cand.trial
    if t["errors"]:
        return f"{t['errors']} of {t['scenarios']} scenarios failed"
    return f"quality {t['quality']:.2f} below {min_quality}"


def choose(cands, ran, min_quality, winner):
    full = [c for c in cands if c.trial["stage"] == "full" and c.trial["outcome"] != "stopped"]
    pool = full or [c for c in ran if c.trial["outcome"] != "stopped"]
    if not pool:
        return None, False
    pick = winner or best(pool)
    for cand in full:
        if cand is not pick:
            mark(cand, "dropped", full_reason(cand, min_quality))
    if winner:
        mark(pick, "chosen", f"cheapest candidate with quality >= {min_quality}")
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


def write_selected(cand, met, min_quality, mode, today, path):
    t = cand.trial
    data = {"steps": {step: cfg.id for step, cfg in cand.steps.items()},
            "optimize": {"date": today, "mode": mode, "min_quality": min_quality, "met_min_quality": met,
                         "stage": t["stage"], "scenarios": t["scenarios"], "quality": t["quality"],
                         "accuracy": t["accuracy"], "hallucination_rate": t["hallucination_rate"],
                         "cost_per_answer_usd": t["cost_per_answer_usd"]}}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path
