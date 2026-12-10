import httpx
import pytest

from app.llm import LLMAuthError, LLMRateLimited, LLMServerError, LLMTimeout, read_retry_after
from app.retry import MAX_DELAY_S, backoff_delay, daily_limit, with_retries, worth_retry


def flaky(errors, answer="ok"):
    calls = []

    def call():
        calls.append(1)
        if len(calls) <= len(errors):
            raise errors[len(calls) - 1]
        return answer
    return call, calls


def test_backoff_doubles_with_jitter_in_the_upper_half():
    assert backoff_delay(0, LLMServerError("x"), rand=lambda: 0.0) == 0.5
    assert backoff_delay(0, LLMServerError("x"), rand=lambda: 1.0) == 1.0
    assert backoff_delay(3, LLMServerError("x"), rand=lambda: 1.0) == 8.0
    assert backoff_delay(10, LLMServerError("x"), rand=lambda: 1.0) == MAX_DELAY_S


def test_backoff_uses_retry_after_when_given():
    assert backoff_delay(0, LLMRateLimited("x", 7.5), rand=lambda: 0.5) == 8.0
    assert backoff_delay(0, LLMRateLimited("x", 500), rand=lambda: 0.0) == MAX_DELAY_S


def test_retries_until_success():
    call, calls = flaky([LLMRateLimited("x", 1), LLMTimeout("t")])
    sleeps = []
    assert with_retries(call, attempts=3, sleep=sleeps.append, rand=lambda: 0.0) == "ok"
    assert len(calls) == 3 and sleeps == [1.0, 1.0]


def test_gives_up_after_the_last_attempt():
    call, calls = flaky([LLMServerError("a"), LLMServerError("b"), LLMServerError("c")])
    with pytest.raises(LLMServerError, match="c"):
        with_retries(call, attempts=3, sleep=lambda s: None)
    assert len(calls) == 3


def test_auth_errors_are_not_retried():
    call, calls = flaky([LLMAuthError("bad key")])
    with pytest.raises(LLMAuthError):
        with_retries(call, attempts=3, sleep=lambda s: None)
    assert len(calls) == 1


def test_on_retry_hears_each_retry():
    call, _ = flaky([LLMServerError("a")])
    seen = []
    with_retries(call, attempts=2, sleep=lambda s: None, rand=lambda: 0.0,
                 on_retry=lambda n, e, d: seen.append((n, type(e).__name__, d)))
    assert seen == [(1, "LLMServerError", 0.5)]


@pytest.mark.parametrize("headers, text, expected", [
    ({"retry-after": "3"}, "", 3.0),
    ({}, "Rate limit reached. Please try again in 7.66s. Need more tokens?", 7.66),
    ({}, "Please try again in 2m59.5s.", 179.5),
    ({}, "Please try again in 420ms.", 0.42),
    ({}, "slow down", None),
])
def test_read_retry_after(headers, text, expected):
    resp = httpx.Response(429, headers=headers, text=text)
    assert read_retry_after(resp) == (pytest.approx(expected) if expected else None)


DAY_TEXT = ("429 rate limited: Rate limit reached for model `openai/gpt-oss-120b` in organization `org_abc123` on "
            "tokens per day (TPD): Limit 200000, Used 199500, Requested 3687. Please try again in 26m32.4s.")


def test_daily_limit_is_not_retried():
    call, calls = flaky([LLMRateLimited(DAY_TEXT, 1592.4)])
    with pytest.raises(LLMRateLimited):
        with_retries(call, attempts=3, sleep=lambda s: None)
    assert len(calls) == 1
    assert daily_limit(LLMRateLimited(DAY_TEXT)) and not daily_limit(LLMRateLimited("tokens per minute (TPM)"))


def test_wait_longer_than_the_cap_is_not_retried():
    call, calls = flaky([LLMRateLimited("slow down", MAX_DELAY_S + 1)])
    with pytest.raises(LLMRateLimited):
        with_retries(call, attempts=3, sleep=lambda s: None)
    assert len(calls) == 1


def test_minute_limit_is_still_retried():
    call, calls = flaky([LLMRateLimited("tokens per minute (TPM): try again in 7.5s", 7.5)])
    sleeps = []
    assert with_retries(call, attempts=3, sleep=sleeps.append, rand=lambda: 0.0) == "ok"
    assert len(calls) == 2 and sleeps == [7.5]
    assert worth_retry(LLMServerError("x"))
