import asyncio
import threading
import time

import httpx
import pytest
import uvicorn

from app.api import create_app
from app.pipeline import Resources
from planner_client import AsyncPlanClient, BudgetExceeded, InvalidRequest, PlanClient
from tests.plan_replies import (GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, analysis_reply, chain_replies, reply_with,
                                verdicts_reply)


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def call(app, scenario, max_cost_usd=None):
    async def go():
        transport = httpx.ASGITransport(app=app)
        async with AsyncPlanClient("http://planner", transport=transport, max_retries=0) as client:
            return await client.plan(scenario, max_cost_usd)
    return asyncio.run(go())


def test_client_reads_real_api_reply(make_cfg, mock_llm, resources):
    mock_llm.reply = reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED)
    result = call(create_app(make_cfg(), resources), SCENARIO, 0.05)
    assert result.plan[0].citations[0].page == 2
    assert result.plan[0].unsupported is False
    assert result.not_allowed[0].citations[0].document.startswith("12_NSE")
    assert result.open_questions[0].question
    assert result.usage.models[0].model == "m1"
    assert result.usage.input_tokens > 0 and result.usage.cost_usd > 0
    assert result.citation_counts.verified == 2


def test_client_raises_invalid_request_from_real_api(make_cfg, resources):
    with pytest.raises(InvalidRequest) as info:
        call(create_app(make_cfg(), resources), "hi")
    assert info.value.status == 422 and info.value.error_type == "invalid_request"


def test_client_raises_budget_exceeded_from_real_api(make_cfg, mock_llm, resources):
    with pytest.raises(BudgetExceeded):
        call(create_app(make_cfg(), resources), SCENARIO, 0.000001)
    assert mock_llm.requests == []


def start_server(app):
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    return server, thread


def test_sync_client_against_running_server(make_cfg, mock_llm, resources):
    mock_llm.reply = reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED)
    server, thread = start_server(create_app(make_cfg(), resources))
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        with PlanClient(f"http://127.0.0.1:{port}", max_retries=0) as client:
            assert client.plan(SCENARIO).citation_counts.verified == 2
    finally:
        server.should_exit = True
        thread.join(5)


def test_client_reads_per_step_usage_from_real_api(make_cfg, mock_llm, resources):
    mock_llm.reply = chain_replies(analysis_reply(["static ip"]), reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED),
                                   verdicts_reply(True, False))
    result = call(create_app(make_cfg(), resources), SCENARIO)
    assert [(m.step, m.status) for m in result.usage.models] == [("analyse", "ok"), ("draft 1", "ok"), ("check", "ok")]
    assert result.usage.cost_usd == pytest.approx(sum(m.cost_usd for m in result.usage.models), abs=1e-5)
    assert result.citation_counts.removed == 1 and result.not_allowed == []
    assert result.open_questions[-1].question.startswith("Give a static IP")
