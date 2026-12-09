import json
import os
import time
from dataclasses import dataclass, field
from datetime import date

from app.budget import BudgetExceeded
from app.config import STEP_NAMES, ConfigError
from app.corpus import Corpus
from app.guard import Guard
from app.llm import LLMError, build_adapter, estimate_tokens
from app.retrieve import Retriever
from app.retry import with_retries
from app.verify import check_quote

DEFAULT_TOP_K = 12
ANALYSE_MAX_TOKENS = 1024
CHECK_MAX_TOKENS = 2048
MAX_TOPICS = 8
MAX_QUERIES = 8
MAX_TEXT = 200

ANALYSE_PROMPT = """You prepare the research for a question about algorithmic trading rules in India (SEBI and NSE circulars).
Read the scenario and list what a compliant plan for it must cover: who must register or be empanelled, what the broker
must set up and keep checking, what the client may and may not do, limits and thresholds, deadlines, penalties and records.
Write up to 8 short topics and up to 8 search queries, one query per topic. A query is 4 to 8 keywords in the words a
circular would use, for example "algo provider empanelment with exchange" rather than "how does a company get approved".
Do not answer the scenario.
Reply with one JSON object and nothing else, in this shape:
{"topics": ["..."], "queries": ["..."]}"""

SYSTEM_PROMPT = """You are a compliance assistant for algorithmic trading rules in India.
Answer only from the document excerpts you are given. Do not use outside knowledge.
Use today's date to decide which rules and deadlines apply now.
Each excerpt has a document name, a page number and a status.
If a document is marked SUPERSEDED or AMENDED, use the document that replaces or amends it.
If two documents disagree, the newer one in force wins. Say in that item's why which document you followed.
Read every excerpt. Turn every obligation, condition, limit, deadline, penalty and record-keeping duty that applies to
the scenario into its own plan item: one rule per item, never several rules merged into one. Keep numbers, dates,
thresholds and amounts exactly as the document writes them.
Start each plan step with who must act, such as "Broker:", "Client:", "Algo provider:" or "Research analyst:",
and keep the items of the same actor next to each other.
Put what the scenario wants but the documents forbid in not_allowed, with the nearest compliant alternative.
If the excerpts do not settle a point, put it in open_questions instead of guessing.
If you are given topics to cover, cover each one in plan, not_allowed or open_questions.
Every item in plan and not_allowed needs citations. A citation has the document name exactly as given, the page number,
and a quote copied word for word from that page, under 25 words. Never write a quote you cannot see in the excerpts.
Keep each step and each why to one short sentence so that every item fits.
Reply with one JSON object and nothing else, in this shape:
{"plan": [{"step": "", "why": "", "citations": [{"document": "", "page": 1, "quote": ""}]}],
 "not_allowed": [{"what": "", "alternative": "", "citations": [{"document": "", "page": 1, "quote": ""}]}],
 "open_questions": [{"question": "", "why_unclear": ""}]}
This is an engineering exercise, not legal advice."""

CHECK_PROMPT = """You review the citations of a compliance answer. Each claim is followed by the quotes cited for it.
For each quote, decide if the quote on its own states or directly backs its claim. A quote that is about something else,
or only shares some words with the claim, does not support it.
Reply with one JSON object and nothing else, with one entry for every quote id, in this shape:
{"verdicts": [{"id": "Q1", "supports": true}]}"""


class BadModelOutput(Exception):
    pass


class Resources:
    def __init__(self, retriever, corpus):
        self.retriever = retriever
        self.corpus = corpus
        self.files = {d["id"]: d["file"] for d in corpus.registry["documents"]}

    @classmethod
    def load(cls):
        return cls(Retriever.load(), Corpus.load())


@dataclass
class PlanResult:
    plan: list
    not_allowed: list
    open_questions: list
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int
    model_id: str
    citation_counts: dict
    steps: list = field(default_factory=list)
    topics: list = field(default_factory=list)
    queries: list = field(default_factory=list)
    sources: list = field(default_factory=list)


class Chain:
    def __init__(self, models, max_cost_usd=None, pacer=None, guard=None):
        self.models = models
        self.max_cost_usd = max_cost_usd
        self.pacer = pacer
        self.guard = guard or Guard()
        self.steps = []

    def spent(self):
        return sum(s["cost_usd"] for s in self.steps)

    def entry(self, step):
        for s in self.steps:
            if s["step"] == step:
                return s
        s = {"step": step, "model": self.models[step].id, "status": "ok", "input_tokens": 0, "output_tokens": 0,
             "cost_usd": 0.0, "latency_ms": 0, "retries": 0}
        self.steps.append(s)
        return s

    def mark(self, step, status, note):
        s = self.entry(step)
        s["status"] = status
        s["note"] = note[:300]

    def check_budget(self, step, cfg, system, user, max_tokens):
        if self.max_cost_usd is None:
            return
        worst = cfg.cost(estimate_tokens(system + user), max_tokens)
        if self.spent() + worst > self.max_cost_usd:
            raise BudgetExceeded(f"step {step}: spent {self.spent():.4f} USD plus worst-case {worst:.4f} USD "
                                 f"is above max_cost_usd {self.max_cost_usd}")

    def call(self, step, system, user, max_tokens=None):
        cfg = self.models[step]
        tried, failures = [], []
        while True:
            tried.append(cfg.id)
            try:
                result = self.call_model(step, cfg, system, user, max_tokens)
            except LLMError as e:
                failures.append(f"{cfg.id}: {type(e).__name__}: {e}")
                cfg = self.guard.fallback_for(cfg)
                if cfg is None or cfg.id in tried:
                    raise
                continue
            self.add_usage(step, result, failures)
            return result

    def call_model(self, step, cfg, system, user, max_tokens):
        max_tokens = min(max_tokens or cfg.limits.max_output_tokens, cfg.limits.max_output_tokens)
        self.check_budget(step, cfg, system, user, max_tokens)
        ledger = self.guard.ledger
        reserved = ledger.reserve(cfg.cost(estimate_tokens(system + user), max_tokens)) if ledger else 0.0
        try:
            result = with_retries(lambda: self.attempt(cfg, system, user, max_tokens), self.guard.attempts,
                                  self.guard.sleep, on_retry=lambda *_: self.count_retry(step))
        except BaseException:
            if ledger:
                ledger.release(reserved)
            raise
        if ledger:
            ledger.settle(reserved, result.cost_usd)
        return result

    def attempt(self, cfg, system, user, max_tokens):
        reserve = estimate_tokens(system + user) + max_tokens
        limiter = self.guard.limiter(cfg)
        if self.pacer:
            self.pacer.wait_for(cfg, reserve)
        if limiter:
            limiter.acquire(reserve)
            limiter.enter()
        adapter = build_adapter(cfg)
        try:
            result = adapter.complete(system, user, max_tokens)
        except LLMError:
            if self.pacer:
                self.pacer.record(cfg, reserve)
            raise
        finally:
            adapter.close()
            if limiter:
                limiter.leave()
        if self.pacer:
            self.pacer.record(cfg, max(reserve, result.input_tokens + result.output_tokens))
        return result

    def count_retry(self, step):
        self.entry(step)["retries"] += 1

    def add_usage(self, step, result, failures):
        s = self.entry(step)
        s["input_tokens"] += result.input_tokens
        s["output_tokens"] += result.output_tokens
        s["cost_usd"] += result.cost_usd
        s["latency_ms"] += int(result.latency_s * 1000)
        if failures:
            s["model"] = result.model_id
            s["fallback_from"] = self.models[step].id
            s["note"] = " | ".join(failures)[:300]


def all_steps(cfg):
    return {step: cfg for step in STEP_NAMES}


def pick_steps(steps=None):
    value = steps or os.environ.get("PLAN_STEPS") or ",".join(STEP_NAMES)
    names = value.split(",") if isinstance(value, str) else value
    chosen = [s.strip() for s in names if s.strip()]
    unknown = [s for s in chosen if s not in STEP_NAMES]
    if unknown:
        raise ConfigError(f"unknown steps {unknown}, use some of {list(STEP_NAMES)}")
    if "draft" not in chosen:
        raise ConfigError("steps must include draft")
    return tuple(s for s in STEP_NAMES if s in chosen)


def describe_hit(hit, files):
    status = hit.status.upper().replace("_", " ")
    line = f"[{files[hit.doc_id]} | page {hit.page} | status: {status}"
    if hit.changed_by:
        line += " | changed by: " + ", ".join(files[d] for d in hit.changed_by)
    return line + "]\n" + hit.text


def build_prompt(scenario, hits, files, today, topics=()):
    excerpts = "\n\n".join(describe_hit(h, files) for h in hits)
    prompt = f"Today's date: {today}\n\nExcerpts:\n\n{excerpts}\n\nScenario:\n{scenario}\n\n"
    if topics:
        prompt += "Topics to cover:\n" + "\n".join(f"- {t}" for t in topics) + "\n\n"
    return prompt + "Return the JSON object now."


def parse_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise BadModelOutput("model reply has no JSON object")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as e:
        raise BadModelOutput(f"model reply is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise BadModelOutput("model reply JSON is not an object")
    return data


def clean_list(data, name):
    items = data.get(name, [])
    if not isinstance(items, list):
        raise BadModelOutput(f"'{name}' must be a list")
    if not all(isinstance(i, dict) for i in items):
        raise BadModelOutput(f"'{name}' must contain objects")
    return items


def clean_strings(value, limit):
    if not isinstance(value, list):
        return []
    return [v.strip()[:MAX_TEXT] for v in value if isinstance(v, str) and v.strip()][:limit]


def read_analysis(text):
    data = parse_json(text)
    queries = clean_strings(data.get("queries"), MAX_QUERIES)
    if not queries:
        raise BadModelOutput("analyse reply has no queries")
    return clean_strings(data.get("topics"), MAX_TOPICS), queries


def analyse(chain, scenario, today):
    user = f"Today's date: {today}\n\nScenario:\n{scenario}\n\nReturn the JSON object now."
    try:
        result = chain.call("analyse", ANALYSE_PROMPT, user, ANALYSE_MAX_TOKENS)
        return read_analysis(result.text)
    except BudgetExceeded as e:
        chain.mark("analyse", "skipped", str(e))
    except (LLMError, BadModelOutput) as e:
        chain.mark("analyse", "fallback", f"{type(e).__name__}: {e}")
    return [], []


def verify_citations(corpus, files, citations, counts):
    kept = []
    if not isinstance(citations, list):
        return kept
    for c in citations:
        if not isinstance(c, dict) or not isinstance(c.get("page"), int):
            counts["rejected"] += 1
            continue
        result = check_quote(corpus, c.get("document", ""), c["page"], c.get("quote", ""))
        if result.status == "ok":
            counts["verified"] += 1
            kept.append({"document": files[result.doc_id], "page": result.page, "quote": c["quote"]})
        elif result.status == "wrong_page":
            counts["fixed"] += 1
            kept.append({"document": files[result.doc_id], "page": result.found_page, "quote": c["quote"]})
        else:
            counts["rejected"] += 1
    return kept


def verify_items(corpus, files, items, counts):
    for item in items:
        item["citations"] = verify_citations(corpus, files, item.get("citations"), counts)
        item["unsupported"] = not item["citations"]
    return items


def describe_reply(result):
    return f"finish_reason={result.finish_reason}, reply starts: {result.text[:300]!r}"


def ask_draft(chain, user):
    prompt = user
    for attempt in range(2):
        result = chain.call("draft", SYSTEM_PROMPT, prompt)
        try:
            return parse_json(result.text)
        except BadModelOutput as e:
            if result.finish_reason == "length":
                limit = chain.models["draft"].limits.max_output_tokens
                raise BadModelOutput(f"reply was cut off at max_output_tokens={limit}, raise it in the model config "
                                     f"({describe_reply(result)})") from e
            if attempt == 1:
                raise BadModelOutput(f"{e} ({describe_reply(result)})") from e
            prompt = user + f"\n\nYour last reply was rejected: {e}. Reply with only the JSON object."


def claim_text(item):
    if "what" in item:
        return item.get("what", "")
    return f"{item.get('step', '')} {item.get('why', '')}"


def build_check_prompt(items, today):
    lines = [f"Today's date: {today}", ""]
    n = 0
    for c, item in enumerate(items, 1):
        lines.append(f"Claim C{c}: {claim_text(item)}")
        for citation in item["citations"]:
            n += 1
            lines.append(f"  Q{n}: \"{citation['quote']}\"")
    return "\n".join(lines) + "\n\nReturn the JSON object now."


def read_verdicts(text):
    verdicts = parse_json(text).get("verdicts")
    if not isinstance(verdicts, list):
        raise BadModelOutput("check reply has no verdicts list")
    return {v["id"]: v["supports"] for v in verdicts
            if isinstance(v, dict) and isinstance(v.get("id"), str) and isinstance(v.get("supports"), bool)}


def apply_verdicts(items, verdicts):
    removed, n = 0, 0
    for item in items:
        kept = []
        for citation in item["citations"]:
            n += 1
            if verdicts.get(f"Q{n}") is False:
                removed += 1
            else:
                kept.append(citation)
        item["citations"] = kept
        item["unsupported"] = not kept
    return removed


def check_support(chain, items, today):
    if not any(item["citations"] for item in items):
        return 0
    try:
        result = chain.call("check", CHECK_PROMPT, build_check_prompt(items, today), CHECK_MAX_TOKENS)
        return apply_verdicts(items, read_verdicts(result.text))
    except (BudgetExceeded, LLMError, BadModelOutput) as e:
        chain.mark("check", "skipped", f"{type(e).__name__}: {e}")
        return 0


def pick_today(today=None):
    value = today or os.environ.get("AS_OF_DATE") or date.today().isoformat()
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ConfigError(f"AS_OF_DATE must look like 2026-12-09, got {value!r}") from None


def pick_top_k(top_k=None):
    value = top_k or os.environ.get("PLAN_TOP_K") or DEFAULT_TOP_K
    try:
        value = int(value)
    except ValueError:
        raise ConfigError(f"PLAN_TOP_K must be a whole number, got {value!r}") from None
    if value < 1:
        raise ConfigError(f"top_k must be at least 1, got {value}")
    return value


def draft_lists(chain, prompt):
    try:
        data = ask_draft(chain, prompt)
        return clean_list(data, "plan"), clean_list(data, "not_allowed"), clean_list(data, "open_questions")
    except (BudgetExceeded, LLMError, BadModelOutput) as e:
        e.cost_usd = chain.spent()
        raise


def run_plan(scenario, models, resources, today=None, max_cost_usd=None, top_k=None, steps=None, pacer=None,
             guard=None):
    started = time.perf_counter()
    today = pick_today(today)
    models = models if isinstance(models, dict) else all_steps(models)
    steps = pick_steps(steps)
    k = pick_top_k(top_k)
    chain = Chain(models, max_cost_usd, pacer, guard)
    topics, queries = analyse(chain, scenario, today) if "analyse" in steps else ([], [])
    hits = resources.retriever.search_many([scenario] + queries, k=k)
    plan, not_allowed, questions = draft_lists(chain, build_prompt(scenario, hits, resources.files, today, topics))
    counts = {"verified": 0, "fixed": 0, "rejected": 0, "removed": 0}
    plan = verify_items(resources.corpus, resources.files, plan, counts)
    not_allowed = verify_items(resources.corpus, resources.files, not_allowed, counts)
    if "check" in steps:
        counts["removed"] = check_support(chain, plan + not_allowed, today)
    return PlanResult(plan, not_allowed, questions, sum(s["input_tokens"] for s in chain.steps),
                      sum(s["output_tokens"] for s in chain.steps), chain.spent(),
                      int((time.perf_counter() - started) * 1000), models["draft"].id, counts, chain.steps,
                      topics, queries, [f"{h.doc_id}:{h.page}" for h in hits])
