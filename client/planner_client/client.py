import asyncio
import time

import httpx

from planner_client.errors import PlanError, ServerError, error_from_response, error_from_transport
from planner_client.models import PlanRequest, parse_plan_response
from planner_client.retry import RetryPolicy

DEFAULT_URL = "http://localhost:8000"
PLAN_PATH = "/v1/plan"


def make_headers(api_key):
    return {"authorization": f"Bearer {api_key}"} if api_key else {}


def read_response(response):
    if response.status_code != 200:
        raise error_from_response(response)
    try:
        return parse_plan_response(response.json())
    except (ValueError, AttributeError, TypeError) as e:
        raise ServerError(f"reply is not a valid plan: {e}", response.status_code, "bad_response") from e


class PlanClient:
    def __init__(self, base_url=DEFAULT_URL, timeout=120.0, api_key=None, max_retries=2, backoff_s=1.0,
                 max_delay_s=30.0, transport=None, sleep=time.sleep):
        self.retry = RetryPolicy(max_retries, backoff_s, max_delay_s)
        self.sleep = sleep
        self.http = httpx.Client(base_url=base_url, timeout=timeout, headers=make_headers(api_key),
                                 transport=transport)

    def send(self, body):
        try:
            response = self.http.post(PLAN_PATH, json=body)
        except httpx.TransportError as e:
            raise error_from_transport(e) from e
        return read_response(response)

    def plan(self, scenario, max_cost_usd=None):
        body = PlanRequest(scenario, max_cost_usd).to_json()
        attempt = 0
        while True:
            try:
                return self.send(body)
            except PlanError as e:
                wait = self.retry.delay(e, attempt)
                if wait is None:
                    raise
            self.sleep(wait)
            attempt += 1

    def close(self):
        self.http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class AsyncPlanClient:
    def __init__(self, base_url=DEFAULT_URL, timeout=120.0, api_key=None, max_retries=2, backoff_s=1.0,
                 max_delay_s=30.0, transport=None, sleep=asyncio.sleep):
        self.retry = RetryPolicy(max_retries, backoff_s, max_delay_s)
        self.sleep = sleep
        self.http = httpx.AsyncClient(base_url=base_url, timeout=timeout, headers=make_headers(api_key),
                                      transport=transport)

    async def send(self, body):
        try:
            response = await self.http.post(PLAN_PATH, json=body)
        except httpx.TransportError as e:
            raise error_from_transport(e) from e
        return read_response(response)

    async def plan(self, scenario, max_cost_usd=None):
        body = PlanRequest(scenario, max_cost_usd).to_json()
        attempt = 0
        while True:
            try:
                return await self.send(body)
            except PlanError as e:
                wait = self.retry.delay(e, attempt)
                if wait is None:
                    raise
            await self.sleep(wait)
            attempt += 1

    async def close(self):
        await self.http.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()
