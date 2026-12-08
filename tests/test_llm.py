import asyncio

import httpx
import pytest

from app.config import Limits
from app.llm import (AnthropicAdapter, LLMAuthError, LLMBadResponse, LLMConnectionError, LLMRateLimited,
                     LLMServerError, LLMTimeout, OpenAIAdapter, build_adapter)


@pytest.mark.parametrize("api,cls", [("openai", OpenAIAdapter), ("anthropic", AnthropicAdapter)])
def test_complete_returns_text_usage_and_cost(mock_llm, make_cfg, api, cls):
    mock_llm.reply = "four words right here"
    cfg = make_cfg(api)
    a = build_adapter(cfg)
    assert isinstance(a, cls)
    r = a.complete("be brief", "hello there")
    assert r.text == "four words right here" and r.model_id == "m1"
    assert r.output_tokens == 4 and r.input_tokens > 0
    assert r.cost_usd == pytest.approx(cfg.cost(r.input_tokens, r.output_tokens))
    assert mock_llm.requests[0]["kind"] == api


def test_request_shapes(mock_llm, make_cfg, monkeypatch):
    monkeypatch.setenv("K1", "abc")
    OpenAIAdapter(make_cfg("openai", api_key_env="K1")).complete("sys", "usr", max_tokens=50)
    AnthropicAdapter(make_cfg("anthropic", api_key_env="K1")).complete("sys", "usr")
    o, a = mock_llm.requests
    assert o["key"] == "abc" and o["body"]["messages"][0] == {"role": "system", "content": "sys"}
    assert o["body"]["max_tokens"] == 50 and o["body"]["model"] == "fake"
    assert a["key"] == "abc" and a["body"]["system"] == "sys" and a["body"]["messages"] == [{"role": "user", "content": "usr"}]


def test_async_call_matches_sync(mock_llm, make_cfg):
    mock_llm.reply = "async ok"
    r = asyncio.run(build_adapter(make_cfg("anthropic")).acomplete("s", "u"))
    assert r.text == "async ok" and r.output_tokens == 2


def test_wrong_key_is_auth_error(mock_llm, make_cfg, monkeypatch):
    mock_llm.required_key = "right"
    monkeypatch.setenv("K1", "wrong")
    with pytest.raises(LLMAuthError):
        build_adapter(make_cfg(api_key_env="K1")).complete("s", "u")


def test_429_carries_retry_after(mock_llm, make_cfg):
    mock_llm.faults = [{"status": 429, "retry_after": "2"}]
    with pytest.raises(LLMRateLimited) as e:
        build_adapter(make_cfg()).complete("s", "u")
    assert e.value.retry_after == 2.0


def test_500_is_server_error_and_400_is_bad_response(mock_llm, make_cfg):
    mock_llm.faults = [{"status": 503}, {"status": 400}]
    a = build_adapter(make_cfg())
    with pytest.raises(LLMServerError):
        a.complete("s", "u")
    with pytest.raises(LLMBadResponse):
        a.complete("s", "u")


def test_slow_server_times_out(mock_llm, make_cfg):
    mock_llm.delay_s = 0.5
    with pytest.raises(LLMTimeout):
        build_adapter(make_cfg(limits=Limits(timeout_s=0.1))).complete("s", "u")


def test_dead_server_is_connection_error(mock_llm, make_cfg):
    mock_llm.stop()
    with pytest.raises(LLMConnectionError):
        build_adapter(make_cfg()).complete("s", "u")


def test_connect_timeout_is_connection_error(make_cfg):
    def connect_timeout(*args, **kwargs):
        raise httpx.ConnectTimeout("no answer")

    adapter = build_adapter(make_cfg())
    adapter.client = httpx.Client()
    adapter.client.post = connect_timeout
    with pytest.raises(LLMConnectionError):
        adapter.complete("s", "u")


def test_missing_usage_is_estimated(mock_llm, make_cfg):
    mock_llm.reply = "x" * 40
    a = build_adapter(make_cfg())
    a.parse_response = lambda data: ("x" * 40, None, None)
    r = a.complete("s" * 8, "u" * 8)
    assert r.output_tokens == 10 and r.input_tokens == 4


def test_unexpected_reply_shape_is_bad_response(make_cfg):
    a = build_adapter(make_cfg())
    with pytest.raises(LLMBadResponse):
        a.make_result({"nothing": 1}, "s", "u", 0)


def test_many_parallel_calls_all_logged(mock_llm, make_cfg):
    a = build_adapter(make_cfg())

    async def go():
        return await asyncio.gather(*[a.acomplete("s", f"q{i}") for i in range(25)])

    assert len(asyncio.run(go())) == 25 and len(mock_llm.requests) == 25


def test_reasoning_effort_sent_only_when_set(mock_llm, make_cfg):
    build_adapter(make_cfg()).complete("s", "u")
    build_adapter(make_cfg(reasoning_effort="low")).complete("s", "u")
    plain, with_effort = mock_llm.requests
    assert "reasoning_effort" not in plain["body"]
    assert with_effort["body"]["reasoning_effort"] == "low"


@pytest.mark.parametrize("api", ["openai", "anthropic"])
def test_finish_reason_is_returned(mock_llm, make_cfg, api):
    a = build_adapter(make_cfg(api))
    assert a.complete("s", "u").finish_reason in ("stop", "end_turn")
    mock_llm.finish_reason = "length"
    assert a.complete("s", "u").finish_reason == "length"


def test_empty_content_becomes_empty_text(make_cfg):
    data = {"choices": [{"message": {"content": None}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 9}}
    r = build_adapter(make_cfg()).make_result(data, "s", "u", 0)
    assert r.text == "" and r.finish_reason == "length" and r.output_tokens == 9
