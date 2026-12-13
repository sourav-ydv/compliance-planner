import csv
import json
import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from app.budget import BudgetExceeded
from app.guard import Guard
from app.llm import LLMError, LLMRateLimited, build_adapter, estimate_tokens
from app.pipeline import (all_steps, claim_text, pick_mode, pick_steps, pick_today, pick_top_k, pick_topic_top_k,
                          run_plan)
from app.retry import MAX_ATTEMPTS, daily_limit, with_retries

SUPPORT_THRESHOLD = 0.2
TOP_WORDS = 2
JUDGE_MAX_TOKENS = 512
WINDOW_S = 60.0
JUDGE_PROMPT = """You check citations. You get a claim and a quote from a regulation.
Answer yes if the quote, on its own, states or directly backs the claim. Answer no if the quote is about something else
or only shares some words with the claim. Reply with one word: yes or no."""
POINT_PROMPT = """You grade an answer about Indian algo trading rules. You get one expected point and the answer.
Answer yes if the answer states the main fact of the point, in any words. Answer no if it is missing or wrong.
Reply with one word: yes or no."""
POINT_MODES = ("keyword", "judge", "either")
CSV_FIELDS = ["id", "category", "error", "accuracy", "points_hit", "points_total", "missed_points", "failed_checks",
              "verified", "fixed", "repaired", "rejected", "removed", "moved", "answer_claims", "unbacked_claims",
              "quote_rejection_rate", "hallucination_rate", "claims", "unsupported_claims", "flagged_citations",
              "quality", "incomplete", "incomplete_reasons", "cost_usd", "judge_cost_usd", "latency_ms", "input_tokens", "output_tokens",
              "step_status", "error_steps"]
ORG_ID = re.compile(r"org_[A-Za-z0-9]+")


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


def answer_parts(result):
    parts = [f"{i.get('step', '')} {i.get('why', '')}" for i in result.plan]
    parts += [f"{i.get('what', '')} {i.get('alternative', '')}" for i in result.not_allowed]
    parts += [f"{i.get('question', '')} {i.get('why_unclear', '')}" for i in result.open_questions]
    return parts


def answer_text(result):
    return normalize(" ".join(answer_parts(result)))


def readable_answer(result):
    return "\n".join(f"- {p.strip()}" for p in answer_parts(result) if p.strip())


def keyword_hit(point, text):
    return all(has_keyword(text, k) for k in point["keywords"])


def point_hit(point, text, readable, mode="keyword", judge=None):
    keyword = keyword_hit(point, text)
    if mode == "keyword" or (mode == "either" and keyword):
        return keyword
    verdict = judge.covers(point["point"], readable)
    return keyword if verdict is None else verdict


def missed_points(scenario, text, readable="", mode="keyword", judge=None):
    return [p["point"] for p in scenario["key_points"] if not point_hit(p, text, readable, mode, judge)]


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
    def __init__(self, cfg, pacer=None, ledger=None, attempts=1, sleep=time.sleep):
        self.max_tokens = min(JUDGE_MAX_TOKENS, cfg.limits.output_tokens_per_minute or JUDGE_MAX_TOKENS)
        self.cfg = replace(cfg, limits=replace(cfg.limits, max_output_tokens=self.max_tokens))
        self.pacer = pacer
        self.ledger = ledger
        self.attempts = attempts
        self.sleep = sleep
        self.cost_usd = 0.0
        self.calls = 0
        self.errors = 0
        self.skipped = 0
        self.last_error = ""
        self.seen = {}

    def supports(self, claim, quote):
        if (claim, quote) not in self.seen:
            self.seen[(claim, quote)] = self.ask(JUDGE_PROMPT, f"Claim: {claim}\nQuote: {quote}")
        return self.seen[(claim, quote)]

    def covers(self, point, answer):
        return self.ask(POINT_PROMPT, f"Point: {point}\nAnswer:\n{answer}")

    def ask(self, system, user):
        prompt_tokens = estimate_tokens(system + user)
        tokens = prompt_tokens + self.max_tokens
        try:
            reserved = self.ledger.reserve(self.cfg.cost(prompt_tokens, self.max_tokens)) if self.ledger else 0.0
        except BudgetExceeded:
            self.skipped += 1
            return None
        try:
            result = with_retries(lambda: self.call(system, user, tokens), self.attempts, self.sleep)
        except LLMError as e:
            self.errors += 1
            self.last_error = clean_error(f"{type(e).__name__}: {e}")
            if self.ledger:
                self.ledger.release(reserved)
            return None
        if self.ledger:
            self.ledger.settle(reserved, result.cost_usd)
        self.calls += 1
        self.cost_usd += result.cost_usd
        return result.text.strip().lower().startswith("yes")

    def call(self, system, user, tokens):
        if self.pacer:
            self.pacer.wait_for(self.cfg, tokens, self.max_tokens)
        adapter = build_adapter(self.cfg)
        try:
            result = adapter.complete(system, user)
        except LLMError as e:
            if isinstance(e, LLMRateLimited):
                self.book(0, 0)
            else:
                self.book(tokens, self.max_tokens)
            raise
        finally:
            adapter.close()
        self.book(result.input_tokens + result.output_tokens, result.output_tokens)
        return result

    def book(self, tokens, output_tokens):
        if self.pacer:
            self.pacer.record(self.cfg, tokens, output_tokens)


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


def judges_cost(*judges):
    seen = []
    for j in judges:
        if j and j not in seen:
            seen.append(j)
    return sum(j.cost_usd for j in seen)


def scenario_accuracy(scenario, result, points_hit):
    checks = category_checks(scenario, result)
    passed = points_hit + sum(checks.values())
    return round(passed / (len(scenario["key_points"]) + len(checks)), 4)


def quality(accuracy, hallucination_rate):
    return round(accuracy * (1 - hallucination_rate), 4)


def produced(counts):
    return counts["verified"] + counts["fixed"] + counts.get("repaired", 0) + counts["rejected"]


def quote_rejection_rate(counts):
    total = produced(counts)
    return counts["rejected"] / total if total else 0.0


def judge_unbacked(item, judge):
    verdicts = [judge.supports(claim_text(item), c["quote"]) for c in item["citations"]]
    return all(v is False for v in verdicts)


def claim_support(answer, judge=None):
    items = answer.plan + answer.not_allowed
    moved = answer.citation_counts.get("moved", 0)
    uncited = sum(1 for i in items if not i.get("citations"))
    flagged = sum(1 for i in items if i.get("citations") and judge and judge_unbacked(i, judge))
    return len(items) + moved, moved + uncited + flagged


def hallucination_counts(answer, judge=None):
    claims, unbacked = claim_support(answer, judge)
    counts = answer.citation_counts
    return {"quotes": produced(counts), "rejected": counts["rejected"], "claims": claims, "unbacked": unbacked}


def rates(parts):
    def total(name):
        return sum(p[name] for p in parts)
    bad = total("rejected") + total("unbacked")
    return {"quote_rejection_rate": share(total("rejected"), total("quotes")),
            "unbacked_claim_rate": share(total("unbacked"), total("claims")),
            "hallucination_rate": share(bad, total("quotes") + total("claims"))}


def score_result(scenario, result, weights, judge=None, points="keyword", point_judge=None):
    judge_before = judges_cost(judge, point_judge)
    missed = missed_points(scenario, answer_text(result), readable_answer(result), points, point_judge)
    checks = category_checks(scenario, result)
    failed = [name for name, ok in checks.items() if not ok]
    accuracy = scenario_accuracy(scenario, result, len(scenario["key_points"]) - len(missed))
    claims, unsupported, flagged = check_claims(result, weights, judge)
    counts = result.citation_counts
    parts = hallucination_counts(result, judge)
    row_rates = rates([parts])
    return {"id": scenario["id"], "category": scenario.get("category", ""), "error": "",
            "accuracy": accuracy, "points_hit": len(scenario["key_points"]) - len(missed),
            "points_total": len(scenario["key_points"]), "missed_points": missed, "failed_checks": failed,
            "verified": counts["verified"], "fixed": counts["fixed"], "repaired": counts.get("repaired", 0),
            "rejected": counts["rejected"], "removed": counts.get("removed", 0), "moved": counts.get("moved", 0),
            "answer_claims": parts["claims"], "unbacked_claims": parts["unbacked"],
            "quote_rejection_rate": row_rates["quote_rejection_rate"],
            "hallucination_rate": row_rates["hallucination_rate"],
            "claims": claims, "unsupported_claims": unsupported, "flagged_citations": flagged,
            "quality": quality(accuracy, row_rates["hallucination_rate"]),
            "incomplete": int(result.incomplete), "incomplete_reasons": result.incomplete_reasons,
            "cost_usd": result.cost_usd, "judge_cost_usd": judges_cost(judge, point_judge) - judge_before,
            "latency_ms": result.latency_ms, "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
            "step_status": step_status(result.steps), "error_steps": failed_steps(result.steps)}


def step_status(steps):
    return " ".join(f"{s['step']}={s['status']}" for s in steps)


def clean_error(text):
    return ORG_ID.sub("org_...", " ".join(str(text).split()))


def failed_steps(steps):
    return [clean_error(f"{s['step']} {s['status']}: {s.get('note', '')}")[:300] for s in steps
            if s["status"] != "ok"]


def error_row(scenario, error):
    steps = getattr(error, "steps", [])
    row = {name: 0 for name in CSV_FIELDS}
    row.update({"id": scenario["id"], "category": scenario.get("category", ""), "accuracy": 0.0,
                "error": clean_error(f"{type(error).__name__}: {error}")[:300], "error_type": type(error).__name__,
                "daily_limit": daily_limit(error), "points_total": len(scenario["key_points"]),
                "missed_points": [], "failed_checks": [], "flagged_citations": [], "incomplete_reasons": [],
                "step_status": step_status(steps),
                "error_steps": failed_steps(steps), "answer": None})
    return row


class TokenPacer:
    def __init__(self, tokens_per_minute, clock=time.monotonic, sleep=time.sleep, output_tokens_per_minute=None):
        self.limit = tokens_per_minute
        self.output_limit = output_tokens_per_minute
        self.clock = clock
        self.sleep = sleep
        self.used = []

    def drop_old(self):
        now = self.clock()
        self.used = [u for u in self.used if now - u[0] < WINDOW_S]

    def in_window(self):
        self.drop_old()
        return sum(u[1] for u in self.used)

    def output_in_window(self):
        self.drop_old()
        return sum(u[2] for u in self.used)

    def too_full(self, tokens, output_tokens):
        self.drop_old()
        if not self.used:
            return False
        if self.limit and self.in_window() + tokens > self.limit:
            return True
        return bool(self.output_limit and self.output_in_window() + output_tokens > self.output_limit)

    def wait_for(self, tokens, output_tokens=0):
        waited = 0.0
        while self.too_full(tokens, output_tokens):
            pause = WINDOW_S - (self.clock() - self.used[0][0])
            self.sleep(pause)
            waited += pause
        return waited

    def record(self, tokens, output_tokens=0):
        self.used.append((self.clock(), tokens, output_tokens))


class ModelPacers:
    def __init__(self, tokens_per_minute=None, clock=time.monotonic, sleep=time.sleep):
        self.override = tokens_per_minute
        self.clock = clock
        self.sleep = sleep
        self.pacers = {}
        self.waited_s = 0.0
        self.tokens = {}

    def pacer(self, cfg):
        if cfg.id not in self.pacers:
            limit = cfg.limits.tokens_per_minute if self.override is None else self.override
            output_limit = None if self.override == 0 else cfg.limits.output_tokens_per_minute
            self.pacers[cfg.id] = TokenPacer(limit or None, self.clock, self.sleep, output_limit)
        return self.pacers[cfg.id]

    def wait_for(self, cfg, tokens, output_tokens=0):
        waited = self.pacer(cfg).wait_for(tokens, output_tokens)
        self.waited_s += waited
        return waited

    def record(self, cfg, tokens, output_tokens=0):
        self.pacer(cfg).record(tokens, output_tokens)
        self.tokens[cfg.id] = self.tokens.get(cfg.id, 0) + tokens


def answer_record(result):
    return {"plan": result.plan, "not_allowed": result.not_allowed, "open_questions": result.open_questions,
            "citation_counts": result.citation_counts, "model_id": result.model_id, "cost_usd": result.cost_usd,
            "topics": result.topics, "queries": result.queries, "sources": result.sources, "mode": result.mode,
            "steps": result.steps, "dropped": result.dropped, "incomplete": result.incomplete,
            "incomplete_reasons": result.incomplete_reasons}


def run_one(scenario, models, resources, weights, pacer, today, top_k, steps, judge, points="keyword",
            point_judge=None, mode=None, guard=None, topic_top_k=None):
    waited_before = getattr(pacer, "waited_s", 0.0)
    try:
        result = run_plan(scenario["scenario"], models, resources, today=today, top_k=top_k, steps=steps, pacer=pacer,
                          guard=guard, mode=mode, topic_top_k=topic_top_k)
    except Exception as e:
        return error_row(scenario, e)
    waited_ms = int((getattr(pacer, "waited_s", 0.0) - waited_before) * 1000)
    result.latency_ms = max(0, result.latency_ms - waited_ms)
    row = score_result(scenario, result, weights, judge, points, point_judge)
    row["answer"] = answer_record(result)
    return row


def run_eval(scenarios, models, resources, pacer=None, today=None, top_k=None, delay_s=0.0, judge=None,
             sleep=time.sleep, progress=None, steps=None, points="keyword", point_judge=None, mode=None,
             attempts=MAX_ATTEMPTS, ledger=None, topic_top_k=None):
    if points != "keyword" and point_judge is None:
        raise ValueError(f"points={points} needs a judge model")
    models = models if isinstance(models, dict) else all_steps(models)
    pacer = pacer or ModelPacers(0)
    weights = word_weights(resources.corpus)
    top_k = pick_top_k(top_k)
    steps = pick_steps(steps)
    today = pick_today(today)
    mode = pick_mode(mode)
    topic_top_k = pick_topic_top_k(topic_top_k)
    guard = Guard(ledger=ledger, attempts=attempts, sleep=sleep)
    rows = []
    for n, scenario in enumerate(scenarios):
        if n and delay_s:
            sleep(delay_s)
        row = run_one(scenario, models, resources, weights, pacer, today, top_k, steps, judge, points, point_judge,
                      mode, guard, topic_top_k)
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


def row_parts(row):
    return {"quotes": produced(row), "rejected": row["rejected"], "claims": row.get("answer_claims", 0),
            "unbacked": row.get("unbacked_claims", 0)}


def summarize(rows):
    ok = [r for r in rows if not r["error"]]
    latencies = [r["latency_ms"] for r in ok]
    cost = sum(r["cost_usd"] for r in rows)
    accuracy = share(sum(r["accuracy"] for r in rows), len(rows))
    found = rates([row_parts(r) for r in ok])
    return {"scenarios": len(rows), "errors": len(rows) - len(ok), "incomplete": sum(r.get("incomplete", 0) for r in ok),
            "accuracy": accuracy, "hallucination_rate": found["hallucination_rate"],
            "quote_rejection_rate": found["quote_rejection_rate"], "unbacked_claim_rate": found["unbacked_claim_rate"],
            "answer_claims": sum(r.get("answer_claims", 0) for r in ok),
            "unbacked_claims": sum(r.get("unbacked_claims", 0) for r in ok),
            "quality": quality(accuracy, found["hallucination_rate"]),
            "verified": sum(r["verified"] for r in ok), "fixed": sum(r["fixed"] for r in ok),
            "repaired": sum(r.get("repaired", 0) for r in ok),
            "rejected": sum(r["rejected"] for r in ok), "removed": sum(r.get("removed", 0) for r in ok),
            "moved": sum(r.get("moved", 0) for r in ok),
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


def write_summary_csv(summary, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary))
        writer.writeheader()
        writer.writerow(summary)
    return path


def write_answers(rows, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    answers = [{"id": r["id"], "error": r["error"], "answer": r.get("answer")} for r in rows]
    path.write_text(json.dumps(answers, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


@dataclass
class SavedAnswer:
    plan: list
    not_allowed: list
    open_questions: list
    citation_counts: dict
    incomplete: bool = False
    incomplete_reasons: list = field(default_factory=list)


def saved_answer(answer):
    return SavedAnswer(answer["plan"], answer["not_allowed"], answer["open_questions"], answer["citation_counts"],
                       answer.get("incomplete", False), answer.get("incomplete_reasons", []))


def load_answers(path):
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    return {a["id"]: saved_answer(a["answer"]) for a in saved if a.get("answer")}


def format_summary(summary, rows):
    lines = [f"scenarios={summary['scenarios']} errors={summary['errors']}",
             f"accuracy={summary['accuracy']:.2f} quality={summary['quality']:.2f}",
             f"hallucination_rate={summary['hallucination_rate']:.2f} (rejected quotes {summary['rejected']} + "
             f"unbacked claims {summary['unbacked_claims']}, over {produced(summary)} quotes + "
             f"{summary['answer_claims']} claims)",
             f"quote_rejection_rate={summary['quote_rejection_rate']:.2f} (verified={summary['verified']} "
             f"fixed={summary['fixed']} repaired={summary['repaired']} rejected={summary['rejected']})",
             f"unsupported_claim_rate(word overlap)={summary['unsupported_claim_rate']:.2f} "
             f"removed_by_check={summary['removed']} moved_to_open_questions={summary.get('moved', 0)}",
             f"incomplete_answers={summary['incomplete']}",
             f"cost_total=${summary['total_cost_usd']:.4f} cost_per_answer=${summary['cost_per_answer_usd']:.4f} "
             f"judge_cost=${summary['judge_cost_usd']:.4f}",
             f"latency_mean={summary['latency_mean_ms']}ms latency_p95={summary['latency_p95_ms']}ms"]
    for r in rows:
        if r["error"]:
            lines.append(f"ERROR {r['id']}: {r['error']}")
            lines += [f"  {note}" for note in r.get("error_steps", [])]
        elif r.get("incomplete"):
            lines.append(f"INCOMPLETE {r['id']}: {'; '.join(r['incomplete_reasons'])}")
        if not r["error"] and (r["missed_points"] or r["failed_checks"] or r["flagged_citations"]):
            lines.append(f"FAIL {r['id']}: accuracy={r['accuracy']:.2f} missed={len(r['missed_points'])} "
                         f"checks={r['failed_checks']} flagged={len(r['flagged_citations'])}")
    return "\n".join(lines)
