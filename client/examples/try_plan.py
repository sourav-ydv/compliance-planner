import asyncio
import os
import sys

from planner_client import AsyncPlanClient, PlanClient, PlanError

URL = os.environ.get("PLAN_URL", "http://localhost:8000")
SCENARIO = "A stockbroker wants to let its retail clients run their own Python strategies through its trading API. What must it do?"


def show(result):
    for number, step in enumerate(result.plan, 1):
        print(f"{number}. {step.step}")
        for c in step.citations:
            print(f"   - {c.document} p.{c.page}: \"{c.quote}\"")
    for item in result.not_allowed:
        print(f"NOT ALLOWED: {item.what} -> {item.alternative}")
    for q in result.open_questions:
        print(f"OPEN: {q.question}")
    u = result.usage
    print(f"cost ${u.cost_usd:.4f}, tokens {u.input_tokens}+{u.output_tokens}, {u.latency_ms} ms, "
          f"model {u.models[0].model if u.models else '?'}, citations {result.citation_counts}")


async def run_async(scenario):
    async with AsyncPlanClient(URL) as client:
        return await client.plan(scenario, max_cost_usd=0.05)


def main():
    words = [a for a in sys.argv[1:] if a != "--async"]
    scenario = words[0] if words else SCENARIO
    try:
        with PlanClient(URL) as client:
            show(client.plan(scenario, max_cost_usd=0.05))
        if "--async" in sys.argv:
            show(asyncio.run(run_async(scenario)))
    except PlanError as e:
        print(f"{type(e).__name__} (status {e.status}, type {e.error_type}): {e.message}")
        sys.exit(1)


if __name__ == "__main__":
    main()
