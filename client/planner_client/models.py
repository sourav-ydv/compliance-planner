from dataclasses import dataclass, field


@dataclass
class PlanRequest:
    scenario: str
    max_cost_usd: float | None = None

    def to_json(self):
        body = {"scenario": self.scenario}
        if self.max_cost_usd is not None:
            body["max_cost_usd"] = self.max_cost_usd
        return body


@dataclass
class Citation:
    document: str
    page: int
    quote: str


@dataclass
class PlanStep:
    step: str
    why: str
    citations: list[Citation] = field(default_factory=list)
    unsupported: bool = False


@dataclass
class NotAllowedItem:
    what: str
    alternative: str
    citations: list[Citation] = field(default_factory=list)
    unsupported: bool = False


@dataclass
class OpenQuestion:
    question: str
    why_unclear: str


@dataclass
class ModelUse:
    step: str
    model: str
    status: str = "ok"
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    note: str = ""


@dataclass
class Usage:
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    models: list[ModelUse] = field(default_factory=list)


@dataclass
class CitationCounts:
    verified: int = 0
    fixed: int = 0
    rejected: int = 0
    removed: int = 0
    repaired: int = 0
    moved: int = 0


@dataclass
class PlanResponse:
    plan: list[PlanStep]
    not_allowed: list[NotAllowedItem]
    open_questions: list[OpenQuestion]
    usage: Usage
    citation_counts: CitationCounts
    incomplete: bool = False
    incomplete_reasons: list[str] = field(default_factory=list)


def parse_citations(items):
    return [Citation(c.get("document", ""), c.get("page", 0), c.get("quote", "")) for c in items or []]


def parse_step(item):
    citations = parse_citations(item.get("citations"))
    return PlanStep(item.get("step", ""), item.get("why", ""), citations, item.get("unsupported", not citations))


def parse_not_allowed(item):
    citations = parse_citations(item.get("citations"))
    return NotAllowedItem(item.get("what", ""), item.get("alternative", ""), citations,
                          item.get("unsupported", not citations))


def parse_question(item):
    return OpenQuestion(item.get("question", ""), item.get("why_unclear", ""))


def parse_model_use(data):
    return ModelUse(data.get("step", ""), data.get("model", ""), data.get("status", "ok"), data.get("input_tokens", 0),
                    data.get("output_tokens", 0), data.get("cost_usd", 0.0), data.get("latency_ms", 0),
                    data.get("note", ""))


def parse_usage(data):
    models = [parse_model_use(m) for m in data.get("models", [])]
    return Usage(data.get("cost_usd", 0.0), data.get("input_tokens", 0), data.get("output_tokens", 0),
                 data.get("latency_ms", 0), models)


def parse_counts(data):
    return CitationCounts(data.get("verified", 0), data.get("fixed", 0), data.get("rejected", 0),
                          data.get("removed", 0), data.get("repaired", 0), data.get("moved", 0))


def parse_plan_response(data):
    return PlanResponse(
        plan=[parse_step(i) for i in data.get("plan", [])],
        not_allowed=[parse_not_allowed(i) for i in data.get("not_allowed", [])],
        open_questions=[parse_question(i) for i in data.get("open_questions", [])],
        usage=parse_usage(data.get("usage") or {}),
        citation_counts=parse_counts(data.get("citation_counts") or {}),
        incomplete=bool(data.get("incomplete", False)),
        incomplete_reasons=list(data.get("incomplete_reasons") or []),
    )
