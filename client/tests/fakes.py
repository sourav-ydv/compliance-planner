import json

import httpx

PLAN_JSON = {
    "plan": [{"step": "Collect a static IP from each client", "why": "The API key is mapped to it",
              "citations": [{"document": "03_NSE_2025-05-05_Implementation-Standards.pdf", "page": 2,
                             "quote": "clients must mandatorily provide the stockbroker with a static IP"}],
              "unsupported": False}],
    "not_allowed": [{"what": "Static IP for clients who are not tech-savvy", "alternative": "Use an empanelled provider",
                     "citations": [], "unsupported": True}],
    "open_questions": [{"question": "Is a bought strategy tech-savvy?", "why_unclear": "The circulars differ"}],
    "usage": {"cost_usd": 0.0018, "input_tokens": 3000, "output_tokens": 900, "latency_ms": 4300,
              "models": [{"step": "draft", "model": "groq-gpt-oss-120b"}]},
    "citation_counts": {"verified": 1, "fixed": 0, "rejected": 1},
}

SCENARIO = "A stockbroker wants to let retail clients run their own strategies. What must it do?"


def ok():
    return httpx.Response(200, json=PLAN_JSON)


def fail(status, error_type="x", message="it failed", headers=None):
    return httpx.Response(status, json={"error": {"type": error_type, "message": message}}, headers=headers)


class Script:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


class Sleeps:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)


class AsyncSleeps(Sleeps):
    async def __call__(self, seconds):
        self.calls.append(seconds)
