from planner_client import PlanConnectionError, PlanTimeout, RateLimited, RetryPolicy, ServerError, InvalidRequest


def test_backoff_doubles_and_has_jitter():
    policy = RetryPolicy(max_retries=5, backoff_s=1.0, max_delay_s=30)
    for attempt, top in [(0, 1.0), (1, 2.0), (2, 4.0)]:
        wait = policy.delay(PlanTimeout("t"), attempt)
        assert top / 2 <= wait <= top


def test_backoff_is_capped():
    policy = RetryPolicy(max_retries=10, backoff_s=1.0, max_delay_s=5)
    assert policy.delay(PlanConnectionError("c"), 8) <= 5


def test_stops_after_max_retries():
    assert RetryPolicy(max_retries=2).delay(PlanTimeout("t"), 2) is None


def test_retry_after_is_used_as_is():
    assert RetryPolicy().delay(RateLimited("r", 429, retry_after=4.0), 0) == 4.0


def test_rate_limit_without_retry_after_uses_backoff():
    assert 0.5 <= RetryPolicy().delay(RateLimited("r", 429), 0) <= 1.0


def test_what_is_not_retried():
    policy = RetryPolicy()
    assert policy.delay(InvalidRequest("i", 422), 0) is None
    assert policy.delay(ServerError("s", 500, "internal_error"), 0) is None
    assert policy.delay(ServerError("s", 502, "model_auth_error"), 0) is None
    assert policy.delay(ServerError("s", 502, "bad_model_output"), 0) is not None
