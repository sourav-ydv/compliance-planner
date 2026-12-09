import csv
import json
import math
import re
import time
from collections import Counter
from dataclasses import replace
from datetime import date
from pathlib import Path

from app.llm import LLMError, build_adapter, estimate_tokens
from app.pipeline import all_steps, claim_text, pick_steps, pick_top_k, run_plan

SUPPORT_THRESHOLD = 0.2
TOP_WORDS = 2
JUDGE_MAX_TOKENS = 512
WINDOW_S = 60.0
JUDGE_PROMPT = """You check citations. You get a claim and a quote from a regulation.
Answer yes if the quote, on its own, states or directly backs the claim. Answer no if the quote is about something else
or only shares some words with the claim. Reply with one word: yes or no."""
CSV_FIELDS = ["id", "category", "error", "accuracy", "points_hit", "points_total", "missed_points", "failed_checks",
              "verified", "fixed", "rejected", "removed", "claims", "unsupported_claims", "flagged_citations",
              "cost_usd", "judge_cost_usd", "latency_ms", "input_tokens", "output_tokens", "step_status"]


def load_scenarios(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def select_scenarios(scenarios, ids=None, limit=None):
    if ids:
        known = {s["id"] for s in scenarios}
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise ValueError(f"unknown scenario ids: {unknown}")
        scenarios = [s for s in scenarios if s["id"] in ids]
    return scenarios[:limit] if limit else scenarios


def normalize(text):
    return " " + re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip() + " "


def has_keyword(text, keyword):
    return any(normalize(alt).rstrip() in text for alt in keyword.split("|"))


def answer_text(result):
    parts = [f"{i.get('step', '')} {i.get('why', '')}" for i in result.plan]
    parts += [f"{i.get('what', '')} {i.get('alternative', '')}" for i in result.not_allowed]
    parts += [f"{i.get('question', '')} {i.get('why_unclear', '')}" for i in result.open_questions]
    return normalize(" ".join(parts))


def missed_points(scenario, text):
    return [p["point"] for p in scenario["key_points"] if not all(has_keyword(text, k) for k in p["keywords"])]


def cited_documents(result):
    return {c["document"] for item in result.plan + result.not_allowed for c in item.get("citations", [])}


def category_checks(scenario, result):
    checks = {}
    if scenario.get("expect_not_allowed"):
        checks["not_allowed_present"] = bool(result.not_allowed)
    if scenario.get("expect_open_questions"):
        checks["open_questions_present"] = bool(result.open_questions)
    if scenario.get("in_force_documents"):
        checks["cites_in_force_document"] = bool(cited_documents(result) & set(scenario["in_force_documents"]))
    return checks


def stem(word):
    if len(word) > 3 and word.endswith("s"):
        word = word[:-1]
    return word[:6]


def stems(text):
    return {stem(w) for w in normalize(text).split() if len(w) > 1}


def word_weights(corpus):
    pages = list(corpus.pages.values())
    counts = Counter()
    for text in pages:
        counts.update(stems(text))
    total = len(pages)
    return {w: math.log((total + 1) / (n + 1)) for w, n in counts.items()}, math.log(total + 1)


def support_score(claim, quote, weights):
    table, unknown = weights
    claim_words = stems(claim)
    if not claim_words:
        return 0.0
    quote_words = stems(quote)
    total = sum(table.get(w, unknown) for w in claim_words)
    found = sum(table.get(w, unknown) for w in claim_words & quote_words)
    return found / total if total else 0.0


def top_words(claim, weights):
    table, unknown = weights
    return sorted(stems(claim), key=lambda w: (-table.get(w, unknown), w))[:TOP_WORDS]


def quote_supports(claim, quote, weights):
    if support_score(claim, quote, weights) < SUPPORT_THRESHOLD:
        return False
    quote_words = stems(quote)
    return any(w in quote_words for w in top_words(claim, weights))


class Judge:
    def __init__(self, cfg, pacer=None):
        self.cfg = replace(cfg, limits=replace(cfg.limits, max_output_tokens=JUDGE_MAX_TOKENS))
        self.pacer = pacer
        self.cost_usd = 0.0
        self.errors = 0

    def supports(self, claim, quote):
        user = f"Claim: {claim}\nQuote: {quote}"
        if self.pacer:
            self.pacer.wait_for(self.cfg, estimate_tokens(JUDGE_PROMPT + user) + JUDGE_MAX_TOKENS)
        adapter = build_adapter(self.cfg)
        try:
            result = adapter.complete(JUDGE_PROMPT, user)
        except LLMError:
            self.errors += 1
            return None
        finally:
            adapter.close()
            if self.pacer:
                self.pacer.record(self.cfg, estimate_tokens(JUDGE_PROMPT + user) + JUDGE_MAX_TOKENS)
        self.cost_usd += result.cost_usd
        return result.text.strip().lower().startswith("yes")


def citation_supports(claim, quote, weights, judge=None):
    verdict = judge.supports(claim, quote) if judge else None
    if verdict is None:
        verdict = quote_supports(claim, quote, weights)
    return verdict


def check_claims(result, weights, judge=None):
    claims, unsupported, flagged = 0, 0, []
    for item in result.plan + result.not_allowed:
        claims += 1
        claim = claim_text(item)
        good = False
        for c in item.get("citations", []):
            if citation_supports(claim, c["quote"], weights, judge):
                good = True
            else:
                flagged.append(f"{claim[:80]} <- {c['quote'][:80]}")
        if not good:
            unsupported += 1
    return claims, unsupported, flagged


def score_result(scenario, result, weights, judge=None):
    missed = missed_points(scenario, answer_text(result))
    checks = category_checks(scenario, result)
    failed = [name for name, ok in checks.items() if not ok]
    total = len(scenario["key_points"]) + len(checks)
    passed = len(scenario["key_points"]) - len(missed) + len(checks) - len(failed)
    judge_before = judge.cost_usd if judge else 0.0
    claims, unsupported, flagged = check_claims(result, weights, judge)
    counts = result.citation_counts
    return {"id": scenario["id"], "category": scenario.get("category", ""), "error": "",
            "accuracy": round(passed / total, 4), "points_hit": len(scenario["key_points"]) - len(missed),
            "points_total": len(scenario["key_points"]), "missed_points": missed, "failed_checks": failed,
            "verified": counts["verified"], "fixed": counts["fixed"], "rejected": counts["rejected"],
            "removed": counts.get("removed", 0),
            "claims": claims, "unsupported_claims": unsupported, "flagged_citations": flagged,
            "cost_usd": result.cost_usd, "judge_cost_usd": (judge.cost_usd if judge else 0.0) - judge_before,
            "latency_ms": result.latency_ms, "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
            "step_status": step_status(result.steps)}


def step_status(steps):
    return " ".join(f"{s['step']}={s['status']}" for s in steps)


def error_row(scenario, error):
    row = {name: 0 for name in CSV_FIELDS}
    row.update({"id": scenario["id"], "category": scenario.get("category", ""), "accuracy": 0.0,
                "error": f"{type(error).__name__}: {str(error)[:200]}", "points_total": len(scenario["key_points"]),
                "missed_points": [], "failed_checks": [], "flagged_citations": [], "step_status": ""})
    return row


class TokenPacer:
    def __init__(self, tokens_per_minute, clock=time.monotonic, sleep=time.sleep):
        self.limit = tokens_per_minute
        self.clock = clock
        self.sleep = sleep
        self.used = []

    def in_window(self):
        now = self.clock()
        self.used = [(t, n) for t, n in self.used if now - t < WINDOW_S]
        return sum(n for _, n in self.used)

    def wait_for(self, tokens):
        waited = 0.0
        while self.limit and self.used and self.in_window() + tokens > self.limit:
            pause = WINDOW_S - (self.clock() - self.used[0][0])
            self.sleep(pause)
            waited += pause
        return waited

    def record(self, tokens):
        self.used.append((self.clock(), tokens))


class ModelPacers:
    def __init__(self, tokens_per_minute=None, clock=time.monotonic, sleep=time.sleep):
        self.override = tokens_per_minute
        self.clock = clock
        self.sleep = sleep
        self.pacers = {}
        self.waited_s = 0.0

    def pacer(self, cfg):
        if cfg.id not in self.pacers:
            limit = cfg.limits.tokens_per_minute if self.override is None else self.override
            self.pacers[cfg.id] = TokenPacer(limit or None, self.clock, self.sleep)
        return self.pacers[cfg.id]

    def wait_for(self, cfg, tokens):
        waited = self.pacer(cfg).wait_for(tokens)
        self.waited_s += waited
        return waited

    def record(self, cfg, tokens):
        self.pacer(cfg).record(tokens)


def run_one(scenario, models, resources, weights, pacer, today, top_k, steps, judge):
    waited_before = getattr(pacer, "waited_s", 0.0)
    try:
        result = run_plan(scenario["scenario"], models, resources, today=today, top_k=top_k, steps=steps, pacer=pacer)
    except Exception as e:
        return error_row(scenario, e)
    waited_ms = int((getattr(pacer, "waited_s", 0.0) - waited_before) * 1000)
    result.latency_ms = max(0, result.latency_ms - waited_ms)
    return score_result(scenario, result, weights, judge)


def run_eval(scenarios, models, resources, pacer=None, today=None, top_k=None, delay_s=0.0, judge=None,
             sleep=time.sleep, progress=None, steps=None):
    models = models if isinstance(models, dict) else all_steps(models)
    pacer = pacer or ModelPacers(0)
    weights = word_weights(resources.corpus)
    top_k = pick_top_k(top_k)
    steps = pick_steps(steps)
    today = today or date.today().isoformat()
    rows = []
    for n, scenario in enumerate(scenarios):
        if n and delay_s:
            sleep(delay_s)
        row = run_one(scenario, models, resources, weights, pacer, today, top_k, steps, judge)
        rows.append(row)
        if progress:
            progress(row)
    return rows


def percentile(values, pct):
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(pct / 100 * len(ordered)) - 1)]


def share(part, whole):
    return round(part / whole, 4) if whole else 0.0


def summarize(rows):
    ok = [r for r in rows if not r["error"]]
    produced = sum(r["verified"] + r["fixed"] + r["rejected"] for r in ok)
    latencies = [r["latency_ms"] for r in ok]
    cost = sum(r["cost_usd"] for r in rows)
    return {"scenarios": len(rows), "errors": len(rows) - len(ok),
            "accuracy": share(sum(r["accuracy"] for r in rows), len(rows)),
            "hallucination_rate": share(sum(r["rejected"] for r in ok), produced),
            "verified": sum(r["verified"] for r in ok), "fixed": sum(r["fixed"] for r in ok),
            "rejected": sum(r["rejected"] for r in ok), "removed": sum(r.get("removed", 0) for r in ok),
            "unsupported_claim_rate": share(sum(r["unsupported_claims"] for r in ok), sum(r["claims"] for r in ok)),
            "total_cost_usd": round(cost, 6), "cost_per_answer_usd": round(cost / len(ok), 6) if ok else 0.0,
            "judge_cost_usd": round(sum(r["judge_cost_usd"] for r in rows), 6),
            "latency_mean_ms": round(sum(latencies) / len(latencies)) if latencies else 0,
            "latency_p95_ms": percentile(latencies, 95)}


def csv_value(value):
    if isinstance(value, list):
        return " | ".join(value)
    if isinstance(value, float):
        return round(value, 6)
    return value


def write_csv(rows, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: csv_value(row[k]) for k in CSV_FIELDS})
    return path


def format_summary(summary, rows):
    lines = [f"scenarios={summary['scenarios']} errors={summary['errors']}",
             f"accuracy={summary['accuracy']:.2f}",
             f"hallucination_rate={summary['hallucination_rate']:.2f} (verified={summary['verified']} "
             f"fixed={summary['fixed']} rejected={summary['rejected']})",
             f"unsupported_claim_rate={summary['unsupported_claim_rate']:.2f} removed_by_check={summary['removed']}",
             f"cost_total=${summary['total_cost_usd']:.4f} cost_per_answer=${summary['cost_per_answer_usd']:.4f} "
             f"judge_cost=${summary['judge_cost_usd']:.4f}",
             f"latency_mean={summary['latency_mean_ms']}ms latency_p95={summary['latency_p95_ms']}ms"]
    for r in rows:
        if r["error"]:
            lines.append(f"ERROR {r['id']}: {r['error']}")
        elif r["missed_points"] or r["failed_checks"] or r["flagged_citations"]:
            lines.append(f"FAIL {r['id']}: accuracy={r['accuracy']:.2f} missed={len(r['missed_points'])} "
                         f"checks={r['failed_checks']} flagged={len(r['flagged_citations'])}")
    return "\n".join(lines)
