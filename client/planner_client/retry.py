import random
from dataclasses import dataclass

from planner_client.errors import PlanConnectionError, PlanTimeout, RateLimited, ServerError


def is_retryable(error):
    if isinstance(error, (RateLimited, PlanTimeout, PlanConnectionError)):
        return True
    return isinstance(error, ServerError) and error.status == 502 and error.error_type != "model_auth_error"


@dataclass
class RetryPolicy:
    max_retries: int = 2
    backoff_s: float = 1.0
    max_delay_s: float = 30.0

    def delay(self, error, attempt):
        if attempt >= self.max_retries or not is_retryable(error):
            return None
        retry_after = getattr(error, "retry_after", None)
        if retry_after is not None:
            return retry_after if retry_after <= self.max_delay_s else None
        wait = min(self.max_delay_s, self.backoff_s * 2 ** attempt)
        return wait * random.uniform(0.5, 1.0)
