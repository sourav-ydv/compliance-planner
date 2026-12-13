import json
import os
import time
from dataclasses import dataclass, field
from datetime import date

from app.budget import BudgetExceeded
from app.config import STEP_NAMES, ConfigError
from app.corpus import Corpus
from app.guard import Guard
from app.llm import LLMError, LLMRateLimited, build_adapter, estimate_tokens
from app.outline import build_outline
from app.quotefix import repair_quote
from app.retrieve import Retriever
from app.retry import daily_limit, with_retries
from app.textnorm import skeleton
from app.verify import check_quote

DEFAULT_TOP_K = 12
ANALYSE_MAX_TOKENS = 1024
CHECK_MAX_TOKENS = 2048
TOPIC_MAX_TOKENS = 2048
TOPIC_TOP_K = 5
MAX_TOPICS = 6
MAX_TOPIC_QUERIES = 2
MAX_QUERIES = 12
MAX_TEXT = 200
MODES = ("single", "topics")
UNCITED_NOTE = "Not confirmed: no quote from the documents was found for this, so check it before acting on it."

ANALYSE_PROMPT = """You prepare the research for a question about algorithmic trading rules in India (SEBI and NSE circulars).
You get today's date, an outline of the documents that can be searched and a scenario. The outline gives each document's
id, date, title, status and its main topics in its own words.
List the obligation areas a compliant answer to this scenario must cover, up to 6 topics, most important first.
Think of who must register or be empanelled, what each actor must set up, who is responsible or liable, what is not
allowed and its compliant alternative, limits, deadlines, charges, client terms, undertakings and penalties, but only
where the scenario needs them.
For each topic write 1 or 2 search queries. Query rules:
- Build each query from the scenario's own actors and facts, such as the client, broker, algo provider, research
  analyst, API key or orders per second, and from the outline's wording.
- 3 to 8 specific words, in the documents' own terms. Write "client direct API algo registration exchange", not
  "how does a client get approval".
- No generic themes such as "penalties for non-compliance" or "record keeping" unless the scenario is about them.
Do not answer the scenario.
Reply with one JSON object and nothing else, in this shape:
{"topics": [{"topic": "...", "queries": ["..."]}]}"""

SYSTEM_PROMPT = """You are a compliance assistant for algorithmic trading rules in India.
Answer only from the document excerpts you are given. Do not use outside knowledge.
Use today's date to decide which rules and deadlines apply now.
Each excerpt has a document name, a page number and a status.
If a document is marked SUPERSEDED or AMENDED, use the document that replaces or amends it.
If two documents disagree, the newer one in force wins. Say in that item's why which document you followed.
If two documents or paragraphs disagree and neither is clearly newer, put the point in open_questions and name both
documents and paragraphs in why_unclear.
If a document is marked UNCERTAIN, do not treat it as a settled rule. Cite it only with "status uncertain" in that
item's why, and if it is the only source for a point, put the point in open_questions and say its status is unclear.
Follow the note in an excerpt's header. Never cite a footnote that gives the old text of a rule as the current rule.
Apply each rule only to the actor it names. All strategies, including those of empanelled algo providers, must run
on the broker's servers, so a vendor or provider hosting strategies on its own servers goes in not_allowed. The one
exception is a tech-savvy client who writes their own algo: they host it at their own end with a static IP.
Read every excerpt. Turn every obligation, condition, limit, deadline, penalty and record-keeping duty that applies to
the scenario into its own plan item: one rule per item, never several rules merged into one. Keep numbers, dates,
thresholds and amounts exactly as the document writes them.
Start each plan step with who must act, such as "Broker:", "Client:", "Algo provider:" or "Research analyst:",
and keep the items of the same actor next to each other.
Put what the scenario wants but the documents forbid in not_allowed, with the nearest compliant alternative.
If the excerpts do not settle a point, put it in open_questions instead of guessing.
If you are given topics to cover, cover each one in plan, not_allowed or open_questions.
Every item in plan and not_allowed needs citations. Each excerpt starts with its number, such as "Excerpt 3". For
each citation give that number and copy the quote character for character from that one excerpt: 6 to 25 words of one
sentence, no "...", no joined sentences, no changed or corrected words. Never write a quote you cannot see in the
excerpts.
Keep each step and each why to one short sentence so that every item fits.
Reply with one JSON object and nothing else, in this shape:
{"plan": [{"step": "", "why": "", "citations": [{"excerpt": 1, "quote": ""}]}],
 "not_allowed": [{"what": "", "alternative": "", "citations": [{"excerpt": 1, "quote": ""}]}],
 "open_questions": [{"question": "", "why_unclear": ""}]}
This is an engineering exercise, not legal advice."""

CHECK_PROMPT = """You review the citations of a compliance answer. Each claim is followed by the quotes cited for it.
A claim marked "Not allowed:" says the action is forbidden or not permitted.
For each quote, decide only if it must be removed. Set "supports" to false ONLY when the quote is about a clearly
different topic, or when it contradicts the claim.
Keep the quote (true) when it states the rule, restriction, condition or requirement behind the claim, even indirectly
or in the opposite wording. For example, a rule that says X is only allowed through Y supports a claim that X through Z
is not allowed.
A quote does not need to repeat the claim's words. When unsure, keep it.
Reply with one JSON object and nothing else, with one entry for every quote id, in this shape:
{"verdicts": [{"id": "Q1", "supports": true}]}"""


class BadModelOutput(Exception):
    pass


class Resources:
    def __init__(self, retriever, corpus):
        self.retriever = retriever
        self.corpus = corpus
        self.files = {d["id"]: d["file"] for d in corpus.registry["documents"]}
        self.outline = build_outline(corpus)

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
    mode: str = "single"
    dropped: list = field(default_factory=list)
    incomplete: bool = False
    incomplete_reasons: list = field(default_factory=list)


class Chain:
    def __init__(self, models, max_cost_usd=None, pacer=None, guard=None):
        self.models = models
        self.max_cost_usd = max_cost_usd
        self.pacer = pacer
        self.guard = guard or Guard()
        self.steps = []

    def spent(self):
        return sum(s["cost_usd"] for s in self.steps)

    def entry(self, name, step=None):
        for s in self.steps:
            if s["step"] == name:
                return s
        s = {"step": name, "model": self.models[step or name].id, "status": "ok", "input_tokens": 0, "output_tokens": 0,
             "cost_usd": 0.0, "latency_ms": 0, "retries": 0}
        self.steps.append(s)
        return s

    def mark(self, name, status, note, step=None, cause=None):
        s = self.entry(name, step)
        s["status"] = status
        s["note"] = note[:300]
        if cause:
            s["cause"] = cause

    def check_budget(self, step, cfg, system, user, max_tokens):
        if self.max_cost_usd is None:
            return
        worst = cfg.cost(estimate_tokens(system + user), max_tokens)
        if self.spent() + worst > self.max_cost_usd:
            raise BudgetExceeded(f"step {step}: spent {self.spent():.4f} USD plus worst-case {worst:.4f} USD "
                                 f"is above max_cost_usd {self.max_cost_usd}")

    def call(self, step, system, user, max_tokens=None, name=None):
        name = name or step
        cfg = self.models[step]
        tried, failures = [], []
        while True:
            tried.append(cfg.id)
            try:
                result = self.call_model(name, step, cfg, system, user, max_tokens)
            except LLMError as e:
                failures.append(f"{cfg.id}: {type(e).__name__}: {e}")
                cfg = self.guard.fallback_for(cfg)
                if cfg is None or cfg.id in tried:
                    raise
                continue
            self.add_usage(name, step, result, failures)
            return result

    def call_model(self, name, step, cfg, system, user, max_tokens):
        max_tokens = min(max_tokens or cfg.limits.max_output_tokens, cfg.limits.max_output_tokens)
        self.check_budget(name, cfg, system, user, max_tokens)
        ledger = self.guard.ledger
        reserved = ledger.reserve(cfg.cost(estimate_tokens(system + user), max_tokens)) if ledger else 0.0
        try:
            result = with_retries(lambda: self.attempt(cfg, system, user, max_tokens), self.guard.attempts,
                                  self.guard.sleep, on_retry=lambda *_: self.count_retry(name, step))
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
            self.pacer.wait_for(cfg, reserve, max_tokens)
        if limiter:
            limiter.acquire(reserve, max_tokens)
            limiter.enter()
        adapter = build_adapter(cfg)
        try:
            result = adapter.complete(system, user, max_tokens)
        except LLMError as e:
            if isinstance(e, LLMRateLimited):
                self.book(cfg, limiter, reserve, 0, 0)
            else:
                self.book(cfg, limiter, reserve, reserve, max_tokens)
            raise
        finally:
            adapter.close()
            if limiter:
                limiter.leave()
        self.book(cfg, limiter, reserve, result.input_tokens + result.output_tokens, result.output_tokens)
        return result

    def book(self, cfg, limiter, reserve, used, used_output):
        if self.pacer:
            self.pacer.record(cfg, used, used_output)
        if limiter:
            limiter.settle(reserve, used, used_output)

    def count_retry(self, name, step):
        self.entry(name, step)["retries"] += 1

    def add_usage(self, name, step, result, failures):
        s = self.entry(name, step)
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


def describe_hit(hit, files, number=None):
    status = hit.status.upper().replace("_", " ")
    line = f"[{files[hit.doc_id]} | page {hit.page} | status: {status}"
    if number:
        line = f"Excerpt {number} {line}"
    if hit.changed_by:
        line += " | changed by: " + ", ".join(files[d] for d in hit.changed_by)
    if hit.note:
        line += " | note: " + hit.note
    return line + "]\n" + hit.text


def numbered_excerpts(hits, files):
    return "\n\n".join(describe_hit(h, files, n) for n, h in enumerate(hits, 1))


def build_prompt(scenario, hits, files, today, topics=()):
    prompt = f"Today's date: {today}\n\nExcerpts:\n\n{numbered_excerpts(hits, files)}\n\nScenario:\n{scenario}\n\n"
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


def read_topic(item):
    if not isinstance(item, dict):
        return None
    names = clean_strings([item.get("topic")], 1)
    queries = clean_strings(item.get("queries"), MAX_TOPIC_QUERIES)
    if not names or not queries:
        return None
    return {"topic": names[0], "queries": queries}


def read_analysis(text):
    raw = parse_json(text).get("topics")
    topics = [t for t in map(read_topic, raw if isinstance(raw, list) else []) if t][:MAX_TOPICS]
    if not topics:
        raise BadModelOutput("analyse reply has no topics with queries")
    return topics


def flat_queries(topics):
    return [q for t in topics for q in t["queries"]][:MAX_QUERIES]


def build_analyse_prompt(scenario, today, outline):
    return (f"Today's date: {today}\n\nDocuments you can search:\n{outline}\n\nScenario:\n{scenario}\n\n"
            "Return the JSON object now.")


def analyse(chain, scenario, today, outline=""):
    try:
        result = chain.call("analyse", ANALYSE_PROMPT, build_analyse_prompt(scenario, today, outline),
                            ANALYSE_MAX_TOKENS)
        return read_analysis(result.text)
    except BudgetExceeded as e:
        chain.mark("analyse", "skipped", str(e), cause="budget")
    except (LLMError, BadModelOutput) as e:
        chain.mark("analyse", "fallback", f"{type(e).__name__}: {e}")
    return []


def as_page(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def exact_in_hits(corpus, files, quote, hits, doc_id=None):
    pages = dict.fromkeys((h.doc_id, h.page) for h in sorted(hits, key=lambda h: h.doc_id != doc_id))
    for doc_id, page in pages:
        if check_quote(corpus, files[doc_id], page, quote).ok:
            return {"document": files[doc_id], "page": page, "quote": quote}
    return None


def reject_reason(corpus, citation):
    page = as_page(citation.get("page"))
    if not isinstance(citation.get("quote", ""), str):
        return "quote_not_text"
    if page is None:
        return "no_page"
    return check_quote(corpus, citation.get("document", ""), page, citation.get("quote", "")).status


def dropped_entry(claim, citation, status):
    return {"claim": claim[:200], "document": str(citation.get("document", ""))[:120], "page": citation.get("page"),
            "quote": str(citation.get("quote", ""))[:400], "status": status}


def checked_citation(corpus, files, citation, hits):
    page = as_page(citation.get("page"))
    quote = citation.get("quote", "")
    if not isinstance(quote, str):
        return "rejected", None
    result = check_quote(corpus, citation.get("document", ""), page, quote) if page is not None else None
    if result and result.status == "ok":
        return "verified", {"document": files[result.doc_id], "page": result.page, "quote": quote}
    if result and result.status == "wrong_page":
        return "fixed", {"document": files[result.doc_id], "page": result.found_page, "quote": quote}
    found = exact_in_hits(corpus, files, quote, hits, corpus.doc_id(citation.get("document", "")))
    if found:
        return "fixed", found
    repaired = repair_quote(quote, hits)
    if repaired:
        hit, text = repaired
        if check_quote(corpus, files[hit.doc_id], hit.page, text).ok:
            return "repaired", {"document": files[hit.doc_id], "page": hit.page, "quote": text}
    return "rejected", None


def verify_citations(corpus, files, citations, counts, hits=(), dropped=None, claim=""):
    kept, seen = [], set()
    dropped = [] if dropped is None else dropped
    if not isinstance(citations, list):
        return kept
    for c in citations:
        if not isinstance(c, dict):
            counts["rejected"] += 1
            dropped.append(dropped_entry(claim, {"quote": str(c)}, "not_an_object"))
            continue
        status, citation = checked_citation(corpus, files, c, hits)
        if status == "rejected":
            dropped.append(dropped_entry(claim, c, reject_reason(corpus, c)))
        if citation:
            key = (citation["document"], citation["page"], skeleton(citation["quote"]))
            if key in seen:
                continue
            seen.add(key)
            kept.append(citation)
        counts[status] += 1
    return kept


def verify_items(corpus, files, items, counts, hits=(), dropped=None):
    for item in items:
        item["citations"] = verify_citations(corpus, files, item.get("citations"), counts, hits, dropped,
                                             claim_text(item))
        item["unsupported"] = not item["citations"]
    return items


def resolve_excerpts(items, hits, files):
    for item in items:
        citations = item.get("citations")
        for c in citations if isinstance(citations, list) else []:
            if isinstance(c, dict) and "excerpt" in c:
                n = as_page(c.pop("excerpt"))
                if n and 1 <= n <= len(hits):
                    c["document"], c["page"] = files[hits[n - 1].doc_id], hits[n - 1].page
    return items


def resolve_lists(lists, hits, files):
    plan, not_allowed, questions = lists
    return resolve_excerpts(plan, hits, files), resolve_excerpts(not_allowed, hits, files), questions


def as_question(item):
    if "what" in item:
        text = item.get("what", "")
        if item.get("alternative"):
            text += f" (alternative: {item['alternative']})"
        return text
    return claim_text(item)


def move_uncited(plan, not_allowed, questions, counts):
    moved = [i for i in plan + not_allowed if not i["citations"]]
    counts["moved"] = len(moved)
    questions = questions + [{"question": as_question(i).strip(), "why_unclear": UNCITED_NOTE} for i in moved]
    return [i for i in plan if i["citations"]], [i for i in not_allowed if i["citations"]], questions


def describe_reply(result):
    return f"finish_reason={result.finish_reason}, reply starts: {result.text[:300]!r}"


def ask_draft(chain, user, name="draft", max_tokens=None):
    prompt = user
    for attempt in range(2):
        result = chain.call("draft", SYSTEM_PROMPT, prompt, max_tokens, name)
        try:
            return parse_json(result.text)
        except BadModelOutput as e:
            if result.finish_reason == "length":
                most = chain.models["draft"].limits.max_output_tokens
                limit = min(max_tokens or most, most)
                raise BadModelOutput(f"reply was cut off at max_output_tokens={limit}, raise it in the model config "
                                     f"({describe_reply(result)})") from e
            if attempt == 1:
                raise BadModelOutput(f"{e} ({describe_reply(result)})") from e
            prompt = user + f"\n\nYour last reply was rejected: {e}. Reply with only the JSON object."


def claim_text(item):
    if "what" in item:
        return item.get("what", "")
    return f"{item.get('step', '')} {item.get('why', '')}"


def check_claim(item):
    if "what" in item:
        return f"Not allowed: {item.get('what', '')}"
    return claim_text(item)


def build_check_prompt(items, today):
    lines = [f"Today's date: {today}", ""]
    n = 0
    for c, item in enumerate(items, 1):
        lines.append(f"Claim C{c}: {check_claim(item)}")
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


def apply_verdicts(items, verdicts, dropped=None):
    removed, n = 0, 0
    for item in items:
        ids = [f"Q{n + i}" for i in range(1, len(item["citations"]) + 1)]
        n += len(ids)
        rejected = [verdicts.get(q) is False for q in ids]
        if "what" in item and rejected and all(rejected):
            rejected[-1] = False
        kept = []
        for citation, drop in zip(item["citations"], rejected):
            if drop:
                removed += 1
                if dropped is not None:
                    dropped.append(dropped_entry(claim_text(item), citation, "removed_by_check"))
            else:
                kept.append(citation)
        item["citations"] = kept
        item["unsupported"] = not kept
    return removed


def check_support(chain, items, today, dropped=None):
    if not any(item["citations"] for item in items):
        return 0
    try:
        result = chain.call("check", CHECK_PROMPT, build_check_prompt(items, today), CHECK_MAX_TOKENS)
        return apply_verdicts(items, read_verdicts(result.text), dropped)
    except (BudgetExceeded, LLMError, BadModelOutput) as e:
        chain.mark("check", "skipped", f"{type(e).__name__}: {e}", cause=failure_cause(e))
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


def pick_topic_top_k(topic_top_k=None):
    value = topic_top_k
    if value is None:
        value = os.environ.get("PLAN_TOPIC_TOP_K") or TOPIC_TOP_K
    try:
        value = int(value)
    except ValueError:
        raise ConfigError(f"PLAN_TOPIC_TOP_K must be a whole number, got {value!r}") from None
    if value < 1:
        raise ConfigError(f"topic_top_k must be at least 1, got {value}")
    return value


def pick_mode(mode=None):
    value = (mode or os.environ.get("PLAN_MODE") or "topics").strip()
    if value not in MODES:
        raise ConfigError(f"PLAN_MODE must be one of {list(MODES)}, got {value!r}")
    return value


def split_lists(data):
    return clean_list(data, "plan"), clean_list(data, "not_allowed"), clean_list(data, "open_questions")


def draft_lists(chain, prompt):
    try:
        return split_lists(ask_draft(chain, prompt))
    except (BudgetExceeded, LLMError, BadModelOutput) as e:
        chain.mark("draft", "failed", f"{type(e).__name__}: {e}")
        e.cost_usd = chain.spent()
        e.steps = chain.steps
        raise


def build_topic_prompt(scenario, topic, others, hits, files, today):
    prompt = (f"Today's date: {today}\n\nExcerpts:\n\n{numbered_excerpts(hits, files)}\n\nScenario:\n{scenario}\n\n"
              f"Cover only this topic: {topic}\n")
    if others:
        prompt += "Other topics are answered separately, so leave them out: " + "; ".join(others) + "\n"
    return prompt + "\nReturn the JSON object now."


def dedupe(items, key):
    seen, kept = set(), []
    for item in items:
        text = skeleton(str(item.get(key, "")))
        if text and text in seen:
            continue
        seen.add(text)
        kept.append(item)
    return kept


def merge_drafts(drafts):
    plan, not_allowed, questions = [], [], []
    for p, n, q in drafts:
        plan += p
        not_allowed += n
        questions += q
    return dedupe(plan, "step"), dedupe(not_allowed, "what"), dedupe(questions, "question")


def topic_hits(retriever, topic, k, used):
    hits = retriever.search_many(topic["queries"], k=k, skip=used)
    used.update(h.chunk_id for h in hits)
    return hits


def failure_cause(error):
    if isinstance(error, BudgetExceeded):
        return "budget"
    return "daily limit" if daily_limit(error) else "error"


def skip_rest(chain, topics, start, note, cause):
    for n in range(start, len(topics) + 1):
        chain.mark(f"draft {n}", "skipped", note, "draft", cause)


def topic_number(step):
    name = step["step"]
    return int(name.split()[1]) if name.startswith("draft ") else None


def topic_label(numbers):
    if len(numbers) == 1:
        return f"topic {numbers[0]}"
    return f"topics {numbers[0]}-{numbers[-1]}"


def group_topics(topics):
    groups = []
    for n, how in topics:
        if groups and groups[-1][1] == how and groups[-1][0][-1] == n - 1:
            groups[-1][0].append(n)
        else:
            groups.append(([n], how))
    return [f"{topic_label(numbers)} {how}" for numbers, how in groups]


def incomplete_reasons(steps):
    reasons, topics = [], []
    for s in steps:
        if s["status"] not in ("skipped", "failed"):
            continue
        how = f"{s['status']}: {s.get('cause', 'error')}"
        n = topic_number(s)
        if n is None:
            reasons.append(f"{s['step']} {how}")
        else:
            topics.append((n, how))
    return group_topics(topics) + reasons


def draft_topics(chain, scenario, topics, resources, today, k):
    drafts, sources, used, first_error = [], [], set(), None
    names = [t["topic"] for t in topics]
    for n, topic in enumerate(topics, 1):
        hits = topic_hits(resources.retriever, topic, k, used)
        sources += hits
        others = [name for name in names if name != topic["topic"]]
        prompt = build_topic_prompt(scenario, topic["topic"], others, hits, resources.files, today)
        try:
            drafts.append(resolve_lists(split_lists(ask_draft(chain, prompt, f"draft {n}", TOPIC_MAX_TOKENS)), hits,
                                        resources.files))
        except BudgetExceeded as e:
            first_error = first_error or e
            skip_rest(chain, topics, n, str(e), "budget")
            break
        except (LLMError, BadModelOutput) as e:
            first_error = first_error or e
            chain.mark(f"draft {n}", "failed", f"{type(e).__name__}: {e}", "draft", failure_cause(e))
            if daily_limit(e):
                skip_rest(chain, topics, n + 1, "skipped: daily limit reached", "daily limit")
                break
    if not drafts:
        first_error.cost_usd = chain.spent()
        first_error.steps = chain.steps
        raise first_error
    return merge_drafts(drafts), sources


def run_plan(scenario, models, resources, today=None, max_cost_usd=None, top_k=None, steps=None, pacer=None,
             guard=None, mode=None, topic_top_k=None):
    started = time.perf_counter()
    today = pick_today(today)
    models = models if isinstance(models, dict) else all_steps(models)
    steps = pick_steps(steps)
    k = pick_top_k(top_k)
    topic_k = pick_topic_top_k(topic_top_k)
    mode = pick_mode(mode)
    chain = Chain(models, max_cost_usd, pacer, guard)
    topics = analyse(chain, scenario, today, resources.outline) if "analyse" in steps else []
    if mode == "topics" and topics:
        (plan, not_allowed, questions), hits = draft_topics(chain, scenario, topics, resources, today,
                                                            min(k, topic_k))
    else:
        mode = "single"
        hits = resources.retriever.search_many([scenario] + flat_queries(topics), k=k)
        names = [t["topic"] for t in topics]
        plan, not_allowed, questions = resolve_lists(
            draft_lists(chain, build_prompt(scenario, hits, resources.files, today, names)), hits, resources.files)
    counts = {"verified": 0, "fixed": 0, "repaired": 0, "rejected": 0, "removed": 0, "moved": 0}
    dropped = []
    plan = verify_items(resources.corpus, resources.files, plan, counts, hits, dropped)
    not_allowed = verify_items(resources.corpus, resources.files, not_allowed, counts, hits, dropped)
    if "check" in steps:
        counts["removed"] = check_support(chain, plan + not_allowed, today, dropped)
    plan, not_allowed, questions = move_uncited(plan, not_allowed, questions, counts)
    reasons = incomplete_reasons(chain.steps)
    return PlanResult(plan, not_allowed, questions, sum(s["input_tokens"] for s in chain.steps),
                      sum(s["output_tokens"] for s in chain.steps), chain.spent(),
                      int((time.perf_counter() - started) * 1000), models["draft"].id, counts, chain.steps,
                      [t["topic"] for t in topics], flat_queries(topics), [f"{h.doc_id}:{h.page}" for h in hits], mode,
                      dropped, bool(reasons), reasons)
