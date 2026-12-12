import pytest
from fastapi.testclient import TestClient

from app.api import DEFAULT_MODEL, create_app, pick_model
from app.config import ConfigError
from app.guard import Guard
from app.pipeline import Resources
from tests.plan_replies import (GOOD_NOT_ALLOWED, GOOD_PLAN, SCENARIO, analysis_reply, chain_replies, reply_with,
                                verdicts_reply)


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


@pytest.fixture
def client(make_cfg, resources):
    return TestClient(create_app(make_cfg(), resources, Guard()), raise_server_exceptions=False)


@pytest.fixture
def draft_client(client, monkeypatch):
    monkeypatch.setenv("PLAN_STEPS", "draft")
    return client


def post(client, **body):
    body.setdefault("scenario", SCENARIO)
    return client.post("/v1/plan", json=body)


def test_happy_path_shape(client, mock_llm):
    mock_llm.reply = chain_replies(analysis_reply(["static ip api key"]), reply_with(GOOD_PLAN, GOOD_NOT_ALLOWED),
                                   verdicts_reply(True, True))
    resp = post(client)
    assert resp.status_code == 200
    data = resp.json()
    assert set(data) == {"plan", "not_allowed", "open_questions", "usage", "citation_counts", "incomplete",
                         "incomplete_reasons"}
    assert data["incomplete"] is False and data["incomplete_reasons"] == []
    assert data["plan"][0]["citations"][0]["page"] == 2
    usage = data["usage"]
    assert usage["input_tokens"] > 0 and usage["output_tokens"] > 0 and usage["cost_usd"] > 0
    assert usage["latency_ms"] >= 0
    assert [(m["step"], m["model"], m["status"]) for m in usage["models"]] == [
        ("analyse", "m1", "ok"), ("draft 1", "m1", "ok"), ("check", "m1", "ok")]
    assert usage["input_tokens"] == sum(m["input_tokens"] for m in usage["models"])
    assert usage["cost_usd"] == pytest.approx(sum(m["cost_usd"] for m in usage["models"]), abs=1e-5)
    assert data["citation_counts"] == {"verified": 2, "fixed": 0, "repaired": 0, "rejected": 0, "removed": 0,
                                       "moved": 0}


def test_missing_scenario_is_422(client):
    resp = client.post("/v1/plan", json={})
    assert resp.status_code == 422
    assert resp.json()["error"]["type"] == "invalid_request"
    assert "scenario" in resp.json()["error"]["message"]


def test_short_scenario_is_422(client):
    assert post(client, scenario="hi").status_code == 422


def test_negative_budget_is_422(client):
    assert post(client, max_cost_usd=-1).status_code == 422


def test_not_json_body_is_422_with_error_shape(client):
    resp = client.post("/v1/plan", content="nope", headers={"content-type": "application/json"})
    assert resp.status_code == 422
    assert "error" in resp.json()


def test_tiny_budget_is_402(client, mock_llm):
    resp = post(client, max_cost_usd=0.000001)
    assert resp.status_code == 402
    assert resp.json()["error"]["type"] == "budget_exceeded"
    assert mock_llm.requests == []


def test_model_rate_limited_is_429(draft_client, mock_llm):
    mock_llm.faults = [{"status": 429, "retry_after": 3}]
    resp = post(draft_client)
    assert resp.status_code == 429
    assert resp.json()["error"]["type"] == "rate_limited"
    assert resp.headers["retry-after"] == "3.0"


def test_model_timeout_is_504(make_cfg, mock_llm, resources, monkeypatch):
    from app.config import Limits
    monkeypatch.setenv("PLAN_STEPS", "draft")
    client = TestClient(create_app(make_cfg(limits=Limits(timeout_s=0.3)), resources, Guard()),
                        raise_server_exceptions=False)
    mock_llm.faults = [{"sleep": 1.5}]
    resp = post(client)
    assert resp.status_code == 504
    assert resp.json()["error"]["type"] == "timeout"


def test_model_server_error_is_502(draft_client, mock_llm):
    mock_llm.faults = [{"status": 500}]
    resp = post(draft_client)
    assert resp.status_code == 502
    assert resp.json()["error"]["type"] == "model_error"


def test_bad_model_key_is_502(draft_client, mock_llm):
    mock_llm.faults = [{"status": 401}]
    resp = post(draft_client)
    assert resp.status_code == 502
    assert resp.json()["error"]["type"] == "model_auth_error"


def test_unusable_model_output_is_502(client, mock_llm):
    mock_llm.reply = "no json here"
    resp = post(client)
    assert resp.status_code == 502
    assert resp.json()["error"]["type"] == "bad_model_output"


def test_unexpected_failure_is_500(make_cfg, resources, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr("app.api.run_plan", boom)
    client = TestClient(create_app(make_cfg(), resources, Guard()), raise_server_exceptions=False)
    resp = post(client)
    assert resp.status_code == 500
    assert resp.json()["error"]["type"] == "internal_error"


def test_pick_model_uses_env(tmp_path, monkeypatch):
    path = tmp_path / "models.yaml"
    path.write_text("models:\n  - {id: a, api: openai, base_url: http://x, model: m, price_per_million_tokens: {input: 1, output: 2},\n"
                    "    limits: {requests_per_minute: 30, tokens_per_minute: 8000}}\n"
                    "  - {id: b, api: openai, base_url: http://x, model: m, price_per_million_tokens: {input: 1, output: 2},\n"
                    "    limits: {requests_per_minute: 30, tokens_per_minute: 8000}}\n")
    monkeypatch.setenv("PLAN_MODELS_FILE", str(path))
    monkeypatch.setenv("PLAN_MODEL", "b")
    assert pick_model().id == "b"


def test_pick_model_unknown_id_is_config_error(tmp_path, monkeypatch):
    path = tmp_path / "models.yaml"
    path.write_text("models:\n  - {id: a, api: openai, base_url: http://x, model: m, price_per_million_tokens: {input: 1, output: 2},\n"
                    "    limits: {requests_per_minute: 30, tokens_per_minute: 8000}}\n")
    monkeypatch.setenv("PLAN_MODELS_FILE", str(path))
    monkeypatch.setenv("PLAN_MODEL", "zzz")
    with pytest.raises(ConfigError):
        pick_model()


def test_bad_output_body_shows_raw_reply(draft_client, mock_llm):
    mock_llm.reply = "I think the broker should"
    mock_llm.finish_reason = "length"
    resp = post(draft_client)
    assert resp.status_code == 502
    message = resp.json()["error"]["message"]
    assert "max_output_tokens" in message and "I think the broker should" in message
    assert len(mock_llm.requests) == 1


def test_bad_top_k_is_config_error_500(client, mock_llm, monkeypatch):
    monkeypatch.setenv("PLAN_TOP_K", "lots")
    resp = post(client)
    assert resp.status_code == 500
    assert resp.json()["error"]["type"] == "config_error"


def test_pick_model_argument_beats_env(tmp_path, monkeypatch):
    path = tmp_path / "models.yaml"
    path.write_text("models:\n  - {id: a, api: openai, base_url: http://x, model: m, price_per_million_tokens: {input: 1, output: 2},\n"
                    "    limits: {requests_per_minute: 30, tokens_per_minute: 8000}}\n"
                    "  - {id: b, api: openai, base_url: http://x, model: m, price_per_million_tokens: {input: 1, output: 2},\n"
                    "    limits: {requests_per_minute: 30, tokens_per_minute: 8000}}\n")
    monkeypatch.setenv("PLAN_MODEL", "b")
    assert pick_model("a", path).id == "a"


def test_default_model_is_in_example_config(monkeypatch):
    monkeypatch.delenv("PLAN_MODEL", raising=False)
    monkeypatch.setenv("PLAN_MODELS_FILE", "config/models.example.yaml")
    assert pick_model().id == DEFAULT_MODEL == "groq-gpt-oss-120b"


def test_topics_mode_reports_each_topic_call(client, mock_llm, monkeypatch):
    monkeypatch.setenv("PLAN_MODE", "topics")
    mock_llm.reply = chain_replies(analysis_reply(["static ip api key", "orders per second"], ["ip", "ops"]),
                                   reply_with(GOOD_PLAN), verdicts_reply(True))
    resp = post(client)
    assert resp.status_code == 200
    usage = resp.json()["usage"]
    assert [m["step"] for m in usage["models"]] == ["analyse", "draft 1", "draft 2", "check"]
    assert usage["cost_usd"] == pytest.approx(sum(m["cost_usd"] for m in usage["models"]), abs=1e-5)
