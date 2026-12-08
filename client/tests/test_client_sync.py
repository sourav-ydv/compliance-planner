import httpx
import pytest

from planner_client import (BudgetExceeded, InvalidRequest, PlanClient, PlanConnectionError, PlanError,
                            PlanTimeout, RateLimited, ServerError)
from fakes import SCENARIO, Script, Sleeps, fail, ok


def make_client(script, sleeps=None, **options):
    return PlanClient("http://planner", transport=httpx.MockTransport(script), sleep=sleeps or Sleeps(), **options)


def test_plan_returns_typed_response():
    script = Script(ok())
    with make_client(script) as client:
        result = client.plan(SCENARIO, max_cost_usd=0.05)
    assert result.plan[0].citations[0].page == 2
    assert script.requests[0].url.path == "/v1/plan"
    assert script.bodies() == [{"scenario": SCENARIO, "max_cost_usd": 0.05}]


@pytest.mark.parametrize("status, error_type, cls", [
    (422, "invalid_request", InvalidRequest),
    (402, "budget_exceeded", BudgetExceeded),
    (500, "internal_error", ServerError),
    (502, "model_auth_error", ServerError),
    (404, None, PlanError),
])
def test_status_maps_to_exception_without_retry(status, error_type, cls):
    script = Script(fail(status, error_type, "bad thing"))
    with make_client(script) as client, pytest.raises(cls) as info:
        client.plan(SCENARIO)
    assert info.value.status == status
    assert info.value.error_type == error_type
    assert "bad thing" in info.value.message
    assert len(script.requests) == 1


@pytest.mark.parametrize("status, cls", [(429, RateLimited), (502, ServerError), (504, PlanTimeout)])
def test_retryable_status_gives_up_after_max_retries(status, cls):
    script = Script(fail(status), fail(status), fail(status))
    sleeps = Sleeps()
    with make_client(script, sleeps) as client, pytest.raises(cls):
        client.plan(SCENARIO)
    assert len(script.requests) == 3
    assert len(sleeps.calls) == 2


def test_retries_then_succeeds():
    script = Script(fail(502, "model_error"), fail(504, "timeout"), ok())
    sleeps = Sleeps()
    with make_client(script, sleeps) as client:
        result = client.plan(SCENARIO)
    assert result.usage.input_tokens == 3000
    assert len(script.requests) == 3
    assert 0.5 <= sleeps.calls[0] <= 1.0
    assert 1.0 <= sleeps.calls[1] <= 2.0


def test_rate_limit_waits_for_retry_after():
    script = Script(fail(429, "rate_limited", headers={"retry-after": "3.0"}), ok())
    sleeps = Sleeps()
    with make_client(script, sleeps) as client:
        client.plan(SCENARIO)
    assert sleeps.calls == [3.0]


def test_rate_limit_error_keeps_retry_after():
    script = Script(fail(429, "rate_limited", headers={"retry-after": "7"}))
    with make_client(script, max_retries=0) as client, pytest.raises(RateLimited) as info:
        client.plan(SCENARIO)
    assert info.value.retry_after == 7.0


def test_retry_after_longer_than_max_delay_is_not_waited():
    script = Script(fail(429, "rate_limited", headers={"retry-after": "120"}))
    sleeps = Sleeps()
    with make_client(script, sleeps, max_delay_s=30) as client, pytest.raises(RateLimited):
        client.plan(SCENARIO)
    assert sleeps.calls == []


def test_client_timeout_is_plan_timeout_and_retried():
    script = Script(httpx.ReadTimeout("slow"), ok())
    with make_client(script) as client:
        client.plan(SCENARIO)
    assert len(script.requests) == 2


def test_client_timeout_after_retries():
    script = Script(httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"))
    with make_client(script, max_retries=1) as client, pytest.raises(PlanTimeout) as info:
        client.plan(SCENARIO)
    assert info.value.status is None
    assert info.value.error_type == "client_timeout"


@pytest.mark.parametrize("exc", [httpx.ConnectError("refused"), httpx.ConnectTimeout("no answer")])
def test_connection_problems_are_connection_errors(exc):
    script = Script(exc)
    with make_client(script, max_retries=0) as client, pytest.raises(PlanConnectionError):
        client.plan(SCENARIO)


def test_error_body_that_is_not_json():
    script = Script(httpx.Response(500, text="Internal Server Error"))
    with make_client(script) as client, pytest.raises(ServerError) as info:
        client.plan(SCENARIO)
    assert info.value.error_type is None
    assert "Internal Server Error" in info.value.message


def test_ok_reply_that_is_not_json_is_server_error():
    script = Script(httpx.Response(200, text="hello"))
    with make_client(script) as client, pytest.raises(ServerError) as info:
        client.plan(SCENARIO)
    assert info.value.error_type == "bad_response"


def test_api_key_is_sent_as_bearer_header():
    script = Script(ok())
    with make_client(script, api_key="secret") as client:
        client.plan(SCENARIO)
    assert script.requests[0].headers["authorization"] == "Bearer secret"


def test_no_api_key_sends_no_header():
    script = Script(ok())
    with make_client(script) as client:
        client.plan(SCENARIO)
    assert "authorization" not in script.requests[0].headers


def test_context_manager_closes_http_client():
    with make_client(Script()) as client:
        pass
    assert client.http.is_closed


def test_every_error_is_a_plan_error():
    for cls in (InvalidRequest, BudgetExceeded, RateLimited, PlanTimeout, ServerError, PlanConnectionError):
        assert issubclass(cls, PlanError)
