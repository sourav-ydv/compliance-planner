import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Limits, ModelConfig
from app.evaluate import quote_rejection_rate
from app.pipeline import Resources, checked_citation, run_plan
from app.verify import check_quote
from tests.mock_llm import MockLLM

SCENARIO = ("A stockbroker wants to let its retail clients run their own Python strategies through its trading API "
            "with a static IP. What must it do?")
INVENTED = "brokers may give a static IP to any retail client without an undertaking"


def sentences(hit):
    parts = re.split(r"(?<=[.;])\s+", hit.text.replace("\n", " "))
    return [p for p in parts if 10 <= len(p.split()) <= 25 and "Page" not in p]


def pick_sentences(hits, n):
    found = []
    for hit in hits:
        found += [(hit, s) for s in sentences(hit)[:1]]
    return found[:n]


def drop_word(text, n=3):
    words = text.split()
    return " ".join(words[:n] + words[n + 1:])


def add_not(text):
    words = text.split()
    return " ".join(words[:2] + ["not"] + words[2:])


def make_cases(hits, files):
    (h1, s1), (h2, s2), (h3, s3), (h4, s4), (h5, s5) = pick_sentences(hits, 5)
    other = next(f for d, f in files.items() if d != h3.doc_id)
    return [
        ("exact quote", files[h1.doc_id], h1.page, s1),
        ("one word dropped", files[h2.doc_id], h2.page, drop_word(s2)),
        ("right quote, wrong document", other, 1, s3),
        ("page written as text", files[h4.doc_id], str(h4.page), s4),
        ("too short (3 words)", files[h5.doc_id], h5.page, " ".join(s5.split()[3:6])),
        ("'not' added", files[h1.doc_id], h1.page, add_not(s1)),
        ("two sentences joined", files[h1.doc_id], h1.page, s1 + " " + s2),
        ("invented", files[h1.doc_id], h1.page, INVENTED),
    ]


def old_status(corpus, document, page, quote):
    if not isinstance(page, int):
        return "rejected"
    status = check_quote(corpus, document, page, quote).status
    return {"ok": "verified", "wrong_page": "fixed"}.get(status, "rejected")


def mock_model(url):
    return ModelConfig(id="mock", api="openai", base_url=url + "/v1", api_key_env="", model="fake",
                       price_input=0.15, price_output=0.6, limits=Limits(timeout_s=5))


def plan_reply(cases):
    citations = [{"document": d, "page": p, "quote": q} for _, d, p, q in cases]
    return json.dumps({"plan": [{"step": f"Broker: rule {n}", "why": name, "citations": [c]}
                                for n, ((name, *_), c) in enumerate(zip(cases, citations), 1)],
                       "not_allowed": [], "open_questions": []})


def main():
    resources = Resources.load()
    hits = resources.retriever.search_many([SCENARIO], k=12)
    cases = make_cases(hits, resources.files)
    old = {"verified": 0, "fixed": 0, "rejected": 0}
    print(f"{'case':30} {'old check':10} {'new check':10} quote kept")
    for name, document, page, quote in cases:
        before = old_status(resources.corpus, document, page, quote)
        after, kept = checked_citation(resources.corpus, resources.files, {"document": document, "page": page,
                                                                            "quote": quote}, hits)
        old[before] += 1
        print(f"{name:30} {before:10} {after:10} {kept['quote'][:60] if kept else '-'}")
    with MockLLM(reply=plan_reply(cases)) as mock:
        result = run_plan(SCENARIO, mock_model(mock.url), resources, steps="draft", mode="single")
    print()
    print(f"old counts {old} quote_rejection_rate={quote_rejection_rate(old):.2f}")
    print(f"new counts {result.citation_counts} quote_rejection_rate={quote_rejection_rate(result.citation_counts):.2f}")
    bad = [c for item in result.plan for c in item["citations"]
           if not check_quote(resources.corpus, c["document"], c["page"], c["quote"]).ok]
    print(f"citations in the answer that fail check_quote: {len(bad)}")


if __name__ == "__main__":
    main()
