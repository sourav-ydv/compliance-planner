import json
import os
import time
from dataclasses import dataclass
from datetime import date

from app.config import ConfigError
from app.corpus import Corpus
from app.llm import build_adapter, estimate_tokens
from app.retrieve import Retriever
from app.verify import check_quote

DEFAULT_TOP_K = 6

SYSTEM_PROMPT = """You are a compliance assistant for algorithmic trading rules in India.
Answer only from the document excerpts you are given. Do not use outside knowledge.
Each excerpt has a document name, a page number and a status.
If a document is marked SUPERSEDED or AMENDED, prefer the document that replaces or amends it.
If two documents disagree, the newer one in force wins. If the excerpts do not settle a point, put it in open_questions.
Every item in plan and not_allowed needs citations. A citation has the document name exactly as given, the page number,
and a quote copied word for word from that page, under 25 words. Never write a quote you cannot see in the excerpts.
Reply with one JSON object and nothing else, in this shape:
{"plan": [{"step": "", "why": "", "citations": [{"document": "", "page": 1, "quote": ""}]}],
 "not_allowed": [{"what": "", "alternative": "", "citations": [{"document": "", "page": 1, "quote": ""}]}],
 "open_questions": [{"question": "", "why_unclear": ""}]}
This is an engineering exercise, not legal advice."""


class BadModelOutput(Exception):
    pass


class BudgetExceeded(Exception):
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


def describe_hit(hit, files):
    status = hit.status.upper().replace("_", " ")
    line = f"[{files[hit.doc_id]} | page {hit.page} | status: {status}"
    if hit.changed_by:
        line += " | changed by: " + ", ".join(files[d] for d in hit.changed_by)
    return line + "]\n" + hit.text


def build_prompt(scenario, hits, files, today):
    excerpts = "\n\n".join(describe_hit(h, files) for h in hits)
    return f"Today's date: {today}\n\nExcerpts:\n\n{excerpts}\n\nScenario:\n{scenario}\n\nReturn the JSON object now."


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


def ask_model(adapter, user):
    used = {"input": 0, "output": 0, "cost": 0.0}
    prompt = user
    for attempt in range(2):
        result = adapter.complete(SYSTEM_PROMPT, prompt)
        used["input"] += result.input_tokens
        used["output"] += result.output_tokens
        used["cost"] += result.cost_usd
        try:
            return parse_json(result.text), used
        except BadModelOutput as e:
            if result.finish_reason == "length":
                limit = adapter.cfg.limits.max_output_tokens
                raise BadModelOutput(f"reply was cut off at max_output_tokens={limit}, raise it in the model config "
                                     f"({describe_reply(result)})") from e
            if attempt == 1:
                raise BadModelOutput(f"{e} ({describe_reply(result)})") from e
            prompt = user + f"\n\nYour last reply was rejected: {e}. Reply with only the JSON object."


def pick_top_k(top_k=None):
    value = top_k or os.environ.get("PLAN_TOP_K") or DEFAULT_TOP_K
    try:
        value = int(value)
    except ValueError:
        raise ConfigError(f"PLAN_TOP_K must be a whole number, got {value!r}") from None
    if value < 1:
        raise ConfigError(f"top_k must be at least 1, got {value}")
    return value


def check_budget(cfg, system, user, max_cost_usd):
    if max_cost_usd is None:
        return
    worst = cfg.cost(estimate_tokens(system + user), cfg.limits.max_output_tokens)
    if worst > max_cost_usd:
        raise BudgetExceeded(f"estimated worst-case cost {worst:.4f} USD is above max_cost_usd {max_cost_usd}")


def run_plan(scenario, cfg, resources, today=None, max_cost_usd=None, top_k=None):
    started = time.perf_counter()
    today = today or date.today().isoformat()
    hits = resources.retriever.search(scenario, k=pick_top_k(top_k))
    user = build_prompt(scenario, hits, resources.files, today)
    check_budget(cfg, SYSTEM_PROMPT, user, max_cost_usd)
    adapter = build_adapter(cfg)
    try:
        data, used = ask_model(adapter, user)
    finally:
        adapter.close()
    counts = {"verified": 0, "fixed": 0, "rejected": 0}
    corpus, files = resources.corpus, resources.files
    plan = verify_items(corpus, files, clean_list(data, "plan"), counts)
    not_allowed = verify_items(corpus, files, clean_list(data, "not_allowed"), counts)
    questions = clean_list(data, "open_questions")
    return PlanResult(plan, not_allowed, questions, used["input"], used["output"], used["cost"],
                      int((time.perf_counter() - started) * 1000), cfg.id, counts)
