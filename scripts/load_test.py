import argparse
import asyncio
import os
import sys
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx
import uvicorn

from app.api import create_app
from app.budget import BudgetLedger
from app.config import Limits, ModelConfig
from app.guard import Guard
from app.pipeline import Resources
from app.ratelimit import Limiters
from app.retry import MAX_ATTEMPTS
from tests.mock_llm import MockLLM
from tests.plan_replies import (GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, analysis_reply, chain_replies, reply_with,
                                verdicts_reply)

REQUESTS = 25
FLAKY_FAULTS = [{"status": 429, "retry_after": 0.2}, {"sleep": 1.5}, {"status": 500}]
BIG_PRICE = (0.33, 0.71)
SMALL_PRICE = (0.17, 0.36)


def mock_reply():
    return chain_replies(analysis_reply(["static ip api key", "algo order tagging"]),
                         reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED), verdicts_reply(True, True))


def mock_model(model_id, server, price, rpm, tpm, timeout_s=10.0, fallback=None):
    limits = Limits(requests_per_minute=rpm, tokens_per_minute=tpm, max_concurrent=10, timeout_s=timeout_s,
                    max_output_tokens=1024)
    return ModelConfig(id=model_id, api="openai", base_url=server.url + "/v1", api_key_env="", model=model_id,
                       price_input=price[0], price_output=price[1], limits=limits, fallback=fallback)


def start_server(app):
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, thread, f"http://127.0.0.1:{port}"


async def fire(url, n):
    async with httpx.AsyncClient(timeout=600) as client:
        posts = [client.post(url + "/v1/plan", json={"scenario": SCENARIO}) for _ in range(n)]
        replies = await asyncio.gather(*posts)
        usage = (await client.get(url + "/v1/usage")).json()
    return [(r.status_code, r.json()) for r in replies], usage


def request_cost(status, body):
    if status == 200:
        return body["usage"]["cost_usd"]
    return body["error"].get("cost_usd", 0.0)


def fallback_count(replies):
    return sum(1 for status, body in replies if status == 200
               and any(m.get("fallback_from") for m in body["usage"]["models"]))


def run_load(models, catalog, resources, n=REQUESTS, window_s=60.0, ledger=None):
    guard = Guard(Limiters(window_s), ledger or BudgetLedger(), catalog, MAX_ATTEMPTS)
    server, thread, url = start_server(create_app(models, resources, guard))
    started = time.perf_counter()
    try:
        replies, usage = asyncio.run(fire(url, n))
    finally:
        server.should_exit = True
        thread.join(10)
    errors = Counter(body["error"]["type"] for status, body in replies if status != 200)
    return {"answered": sum(1 for status, _ in replies if status == 200), "sent": n,
            "statuses": dict(Counter(status for status, _ in replies)), "errors": dict(errors),
            "request_costs": round(sum(request_cost(s, b) for s, b in replies), 6),
            "ledger": usage["budget"], "models": usage["models"], "fallbacks": fallback_count(replies),
            "incomplete": sum(1 for status, body in replies if status == 200 and body.get("incomplete")),
            "sample_error": next((b["error"]["message"] for s, b in replies if s != 200), ""),
            "seconds": round(time.perf_counter() - started, 1)}


def steps_for(analyse, draft, check):
    return {"analyse": analyse, "draft": draft, "check": check}


def normal_run(big, small, resources, window_s):
    return run_load(steps_for(small, big, small), {big.id: big, small.id: small}, resources, window_s=window_s)


def budget_run(big, small, resources, window_s, total_usd):
    os.environ["TOTAL_BUDGET_USD"] = str(total_usd)
    try:
        ledger = BudgetLedger.from_env()
    finally:
        del os.environ["TOTAL_BUDGET_USD"]
    return run_load(steps_for(small, big, small), {big.id: big, small.id: small}, resources, window_s=window_s,
                    ledger=ledger)


def fallback_run(flaky, big, small, resources, window_s):
    catalog = {flaky.id: flaky, big.id: big, small.id: small}
    return run_load(steps_for(small, flaky, small), catalog, resources, window_s=window_s)


def format_limit(value):
    return "none" if value is None else f"{value:,}"


def per_window(window_s):
    return "min" if window_s == 60 else f"{window_s:g} s"


def print_common(result, window_s):
    print(f"  answered: {result['answered']} of {result['sent']} (incomplete {result['incomplete']})  "
          f"statuses={result['statuses']} errors={result['errors']}  wall time {result['seconds']} s")
    for model_id, s in result["models"].items():
        unit = per_window(window_s)
        print(f"  {model_id}: peak {s['peak_requests_per_minute']} requests/{unit} "
              f"(limit {format_limit(s['limit_requests_per_minute'])}), peak {s['peak_tokens_per_minute']:,} "
              f"tokens/{unit} (limit {format_limit(s['limit_tokens_per_minute'])}), "
              f"limiter wait summed over requests {s['waited_s']} s")
    ledger = result["ledger"]
    print(f"  ledger total: ${ledger['spent_usd']:.6f} over {ledger['calls']} model calls, "
          f"sum of per-request costs: ${result['request_costs']:.6f}, "
          f"difference ${abs(ledger['spent_usd'] - result['request_costs']):.6f}")


def print_budget(result):
    ledger = result["ledger"]
    print(f"  budget ${ledger['total_budget_usd']:.6f}, spent ${ledger['spent_usd']:.6f}, "
          f"over budget: {'YES' if ledger['spent_usd'] > ledger['total_budget_usd'] else 'no'}, "
          f"model calls refused by the ledger: {ledger['refused']}")
    print(f"  first error message: {result['sample_error'][:160]}")


def print_fallback(result, flaky):
    print(f"  requests answered by the fallback model: {result['fallbacks']} of {result['answered']}")
    print(f"  calls the flaky model received: {flaky.cycle_count} (each one a 429, a timeout or a 500)")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Send 25 parallel requests to the API backed by mock LLM servers.")
    ap.add_argument("--window-s", type=float, default=60.0)
    args = ap.parse_args(argv)
    resources = Resources.load()
    with MockLLM(reply=mock_reply(), delay_s=0.3) as big_server, MockLLM(reply=mock_reply(), delay_s=0.1) as small_server, \
            MockLLM(fault_cycle=FLAKY_FAULTS) as flaky_server:
        big = mock_model("mock-gpt-oss-120b", big_server, BIG_PRICE, rpm=30, tpm=60000)
        small = mock_model("mock-gpt-oss-20b", small_server, SMALL_PRICE, rpm=30, tpm=40000)
        flaky = mock_model("mock-flaky", flaky_server, BIG_PRICE, rpm=600, tpm=None, timeout_s=1.0, fallback=big.id)
        print(f"Run 1: {REQUESTS} parallel requests, 4 model calls each (analyse, 2 topic drafts, check), 30 requests per {per_window(args.window_s)} "
              f"per model like the Groq free tier, token limits scaled up so the run stays short")
        first = normal_run(big, small, resources, args.window_s)
        print_common(first, args.window_s)
        total = round(first["ledger"]["spent_usd"] * 0.4, 6)
        print(f"\nRun 2: same load with TOTAL_BUDGET_USD={total} (40% of run 1)")
        second = budget_run(big, small, resources, args.window_s, total)
        print_common(second, args.window_s)
        print_budget(second)
        print(f"\nRun 3: draft model returns 429s, timeouts and 500s, fallback is {big.id}")
        third = fallback_run(flaky, big, small, resources, args.window_s)
        print_common(third, args.window_s)
        print_fallback(third, flaky_server)
    return 0


if __name__ == "__main__":
    sys.exit(main())
