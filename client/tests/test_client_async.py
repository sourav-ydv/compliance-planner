import asyncio

import httpx
import pytest

from planner_client import AsyncPlanClient, BudgetExceeded, InvalidRequest, PlanConnectionError, PlanTimeout, RateLimited
from fakes import SCENARIO, AsyncSleeps, Script, fail, ok


def make_client(script, sleeps=None, **options):
    return AsyncPlanClient("http://planner", transport=httpx.MockTransport(script), sleep=sleeps or AsyncSleeps(),
                           **options)


def run_plan(script, sleeps=None, **options):
    async def go():
        async with make_client(script, sleeps, **options) as client:
            return await client.plan(SCENARIO, max_cost_usd=0.05)
    return asyncio.run(go())


def test_async_plan_returns_typed_response():
    script = Script(ok())
    result = run_plan(script)
    assert result.usage.models[0].model == "groq-gpt-oss-120b"
    assert script.bodies() == [{"scenario": SCENARIO, "max_cost_usd": 0.05}]


@pytest.mark.parametrize("status, cls", [(422, InvalidRequest), (402, BudgetExceeded)])
def test_async_never_retries_client_mistakes(status, cls):
    script = Script(fail(status))
    with pytest.raises(cls):
        run_plan(script)
    assert len(script.requests) == 1


def test_async_retries_then_succeeds_with_retry_after():
    script = Script(fail(429, "rate_limited", headers={"retry-after": "2"}), fail(504, "timeout"), ok())
    sleeps = AsyncSleeps()
    run_plan(script, sleeps)
    assert len(script.requests) == 3
    assert sleeps.calls[0] == 2.0
    assert 1.0 <= sleeps.calls[1] <= 2.0


def test_async_retries_exhausted():
    script = Script(fail(429), fail(429), fail(429))
    with pytest.raises(RateLimited):
        run_plan(script)
    assert len(script.requests) == 3


def test_async_client_timeout():
    script = Script(httpx.ReadTimeout("slow"))
    with pytest.raises(PlanTimeout):
        run_plan(script, max_retries=0)


def test_async_connection_error():
    script = Script(httpx.ConnectError("refused"))
    with pytest.raises(PlanConnectionError):
        run_plan(script, max_retries=0)


def test_async_context_manager_closes():
    async def go():
        async with make_client(Script()) as client:
            pass
        return client
    assert asyncio.run(go()).http.is_closed


def test_async_parallel_calls():
    script = Script(*[ok() for _ in range(5)])

    async def go():
        async with make_client(script) as client:
            return await asyncio.gather(*[client.plan(SCENARIO) for _ in range(5)])
    results = asyncio.run(go())
    assert len(results) == 5 and len(script.requests) == 5
