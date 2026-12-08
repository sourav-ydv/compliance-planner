# compliance-planner-client

A small Python client for the Compliance Planner API (`POST /v1/plan`). It returns typed objects, so you do not need to read the server code.

## Install

From the repo root, with your venv active:

    pip install ./client

## Use

```python
from planner_client import PlanClient

with PlanClient("http://localhost:8000") as client:
    result = client.plan("A fintech app wants to place orders for its users with one shared API key. Is this allowed?",
                         max_cost_usd=0.05)

for step in result.plan:
    print(step.step, [c.document for c in step.citations])
print(result.usage.cost_usd, result.usage.latency_ms)
```

Async:

```python
from planner_client import AsyncPlanClient

async with AsyncPlanClient("http://localhost:8000") as client:
    result = await client.plan("...")
```

Options for both clients: `base_url`, `timeout` (seconds, default 120), `api_key` (sent as a Bearer header, only if given), `max_retries` (default 2), `backoff_s` (default 1), `max_delay_s` (default 30).

## Errors

Every error is a `PlanError` with `status`, `error_type` and `message`.

| Exception | When |
|---|---|
| `InvalidRequest` | 422, bad input |
| `BudgetExceeded` | 402, the request would cost more than `max_cost_usd` |
| `RateLimited` | 429, has `retry_after` in seconds |
| `PlanTimeout` | 504 from the server, or no reply before `timeout` |
| `ServerError` | 500, 502 or another 5xx |
| `PlanConnectionError` | the server cannot be reached |

## Retries

Retried: 429, 504, 502 (except a bad model key), client timeouts and connection errors. Never retried: 402, 422 and 500, because sending the same request again gives the same answer. The wait doubles each time (1 s, 2 s, ...) with random jitter, up to `max_delay_s`. On a 429 the client waits exactly the `Retry-After` seconds, and gives up at once if that is longer than `max_delay_s`.

## Tests

    pytest client/tests

The tests use `httpx.MockTransport`, so they need no server, network or key.
