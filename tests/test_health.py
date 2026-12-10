import pytest
from fastapi.testclient import TestClient

import app.api as api
from app.config import ConfigError, Limits, MissingApiKey, ModelConfig
from app.pipeline import Resources

SCENARIO = "A stockbroker wants to let retail clients run their own Python strategies through its API."


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


@pytest.fixture
def no_keys(monkeypatch):
    for name in ("GROQ_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(name, "")
    for name in ("PLAN_MODEL", "PLAN_SELECTED_FILE", "PLAN_STEPS", "PER_REQUEST_CAP_USD", "TOTAL_BUDGET_USD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PLAN_MODELS_FILE", "config/models.example.yaml")


def test_health_is_ok_without_any_config(monkeypatch):
    monkeypatch.setenv("PLAN_MODELS_FILE", "does/not/exist.yaml")
    resp = TestClient(api.create_app()).get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_module_app_serves_health():
    assert TestClient(api.app).get("/health").json() == {"status": "ok"}


def test_usage_works_without_keys(no_keys, resources):
    resp = TestClient(api.create_app(resources=resources)).get("/v1/usage")
    assert resp.status_code == 200
    assert resp.json()["budget"]["spent_usd"] == 0


def test_plan_without_key_is_clean_503(no_keys, resources):
    client = TestClient(api.create_app(resources=resources), raise_server_exceptions=False)
    resp = client.post("/v1/plan", json={"scenario": SCENARIO})
    assert resp.status_code == 503
    error = resp.json()["error"]
    assert error["type"] == "missing_api_key"
    assert "GROQ_API_KEY" in error["message"]


def test_missing_key_is_a_config_error(monkeypatch):
    monkeypatch.delenv("NO_SUCH_KEY", raising=False)
    cfg = ModelConfig(id="x", api="openai", base_url="http://x", api_key_env="NO_SUCH_KEY", model="m",
                      price_input=1, price_output=1, limits=Limits())
    with pytest.raises(MissingApiKey) as caught:
        cfg.api_key()
    assert isinstance(caught.value, ConfigError)


def test_models_path_falls_back_to_example(tmp_path, monkeypatch):
    monkeypatch.delenv("PLAN_MODELS_FILE", raising=False)
    monkeypatch.setattr(api, "ROOT", tmp_path)
    (tmp_path / "config").mkdir()
    assert api.models_path() == tmp_path / "config" / "models.example.yaml"
    (tmp_path / "config" / "models.yaml").write_text("models: []\n")
    assert api.models_path() == tmp_path / "config" / "models.yaml"


def test_models_path_env_wins(monkeypatch):
    monkeypatch.setenv("PLAN_MODELS_FILE", "mine.yaml")
    assert str(api.models_path()) == "mine.yaml"
