import random
import time

from app.llm import LLMConnectionError, LLMRateLimited, LLMServerError, LLMTimeout

MAX_ATTEMPTS = 3
BASE_DELAY_S = 1.0
MAX_DELAY_S = 30.0
RETRYABLE = (LLMRateLimited, LLMServerError, LLMTimeout, LLMConnectionError)


def backoff_delay(attempt, error, rand=random.random):
    retry_after = getattr(error, "retry_after", None)
    if retry_after:
        return min(retry_after + rand(), MAX_DELAY_S)
    full = min(BASE_DELAY_S * 2 ** attempt, MAX_DELAY_S)
    return full / 2 + rand() * full / 2


def with_retries(call, attempts=MAX_ATTEMPTS, sleep=time.sleep, rand=random.random, on_retry=None):
    for attempt in range(attempts):
        try:
            return call()
        except RETRYABLE as e:
            if attempt == attempts - 1:
                raise
            delay = backoff_delay(attempt, e, rand)
            if on_retry:
                on_retry(attempt + 1, e, delay)
            sleep(delay)
