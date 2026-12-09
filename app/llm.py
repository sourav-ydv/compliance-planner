import re
import time
from dataclasses import dataclass

import httpx


class LLMError(Exception):
    pass


class LLMTimeout(LLMError):
    pass


class LLMConnectionError(LLMError):
    pass


class LLMAuthError(LLMError):
    pass


class LLMRateLimited(LLMError):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class LLMServerError(LLMError):
    pass


class LLMBadResponse(LLMError):
    pass


@dataclass
class LLMResult:
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    model_id: str
    latency_s: float
    finish_reason: str | None = None


def estimate_tokens(text):
    return max(1, len(text) // 4)


TRY_AGAIN = re.compile(r"try again in (?:(\d+)m)?(\d+(?:\.\d+)?)(ms|s)")


def read_retry_after(resp):
    try:
        return float(resp.headers.get("retry-after"))
    except (TypeError, ValueError):
        pass
    match = TRY_AGAIN.search(resp.text)
    if not match:
        return None
    minutes, amount, unit = match.groups()
    seconds = float(amount) / 1000 if unit == "ms" else float(amount)
    return int(minutes or 0) * 60 + seconds


def raise_for_status(resp):
    code = resp.status_code
    if code < 400:
        return
    detail = resp.text[:300]
    if code == 429:
        raise LLMRateLimited(f"429 rate limited: {detail}", read_retry_after(resp))
    if code in (401, 403):
        raise LLMAuthError(f"{code} auth error: {detail}")
    if code >= 500:
        raise LLMServerError(f"{code} server error: {detail}")
    raise LLMBadResponse(f"{code} request rejected: {detail}")


class Adapter:
    def __init__(self, cfg):
        self.cfg = cfg
        self.client = None

    def build_request(self, system, user, max_tokens, temperature):
        raise NotImplementedError

    def parse_response(self, data):
        raise NotImplementedError

    def finish_reason(self, data):
        raise NotImplementedError

    def to_llm_error(self, error):
        if isinstance(error, httpx.ConnectTimeout):
            return LLMConnectionError(str(error))
        if isinstance(error, httpx.TimeoutException):
            return LLMTimeout(f"timed out after {self.cfg.limits.timeout_s}s")
        return LLMConnectionError(str(error))

    def make_result(self, data, system, user, started):
        try:
            text, tokens_in, tokens_out = self.parse_response(data)
            reason = self.finish_reason(data)
        except (KeyError, IndexError, TypeError) as e:
            raise LLMBadResponse(f"unexpected reply shape: {e!r}") from e
        if not isinstance(text, str):
            raise LLMBadResponse("reply has no text")
        if tokens_in is None:
            tokens_in = estimate_tokens(system + user)
        if tokens_out is None:
            tokens_out = estimate_tokens(text)
        cost = self.cfg.cost(tokens_in, tokens_out)
        return LLMResult(text, tokens_in, tokens_out, cost, self.cfg.id, time.perf_counter() - started, reason)

    def read_json(self, resp):
        raise_for_status(resp)
        try:
            return resp.json()
        except ValueError as e:
            raise LLMBadResponse("reply is not JSON") from e

    def complete(self, system, user, max_tokens=None, temperature=0.0):
        max_tokens = max_tokens or self.cfg.limits.max_output_tokens
        url, headers, body = self.build_request(system, user, max_tokens, temperature)
        started = time.perf_counter()
        if self.client is None:
            self.client = httpx.Client(timeout=self.cfg.limits.timeout_s)
        try:
            resp = self.client.post(url, headers=headers, json=body)
        except httpx.TransportError as e:
            raise self.to_llm_error(e) from e
        return self.make_result(self.read_json(resp), system, user, started)

    async def acomplete(self, system, user, max_tokens=None, temperature=0.0):
        max_tokens = max_tokens or self.cfg.limits.max_output_tokens
        url, headers, body = self.build_request(system, user, max_tokens, temperature)
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self.cfg.limits.timeout_s) as client:
                resp = await client.post(url, headers=headers, json=body)
        except httpx.TransportError as e:
            raise self.to_llm_error(e) from e
        return self.make_result(self.read_json(resp), system, user, started)

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None


class OpenAIAdapter(Adapter):
    def build_request(self, system, user, max_tokens, temperature):
        headers = {"content-type": "application/json"}
        key = self.cfg.api_key()
        if key:
            headers["authorization"] = f"Bearer {key}"
        body = {
            "model": self.cfg.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if self.cfg.reasoning_effort:
            body["reasoning_effort"] = self.cfg.reasoning_effort
        return f"{self.cfg.base_url}/chat/completions", headers, body

    def parse_response(self, data):
        text = data["choices"][0]["message"].get("content") or ""
        usage = data.get("usage") or {}
        return text, usage.get("prompt_tokens"), usage.get("completion_tokens")

    def finish_reason(self, data):
        return data["choices"][0].get("finish_reason")


class AnthropicAdapter(Adapter):
    def build_request(self, system, user, max_tokens, temperature):
        headers = {
            "content-type": "application/json",
            "x-api-key": self.cfg.api_key(),
            "anthropic-version": "2023-06-01",
        }
        body = {
            "model": self.cfg.model,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        return f"{self.cfg.base_url}/v1/messages", headers, body

    def parse_response(self, data):
        text = "".join(block["text"] for block in data["content"] if block.get("type") == "text")
        usage = data.get("usage") or {}
        return text, usage.get("input_tokens"), usage.get("output_tokens")

    def finish_reason(self, data):
        reason = data.get("stop_reason")
        return "length" if reason == "max_tokens" else reason


ADAPTERS = {"openai": OpenAIAdapter, "anthropic": AnthropicAdapter}


def build_adapter(cfg):
    return ADAPTERS[cfg.api](cfg)
