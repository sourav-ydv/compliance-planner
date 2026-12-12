from pathlib import Path

import pytest
import yaml

from app.config import ConfigError, load_env_file, load_models

ROOT = Path(__file__).resolve().parent.parent
GOOD = {"id": "m", "api": "openai", "base_url": "http://x/v1/", "api_key_env": "MY_KEY", "model": "mm",
        "price_per_million_tokens": {"input": 1, "output": 2}, "limits": {"requests_per_minute": 30, "tokens_per_minute": 8000}}
LIMITS = GOOD["limits"]
EXAMPLES = ["models.example.yaml", "models.mock.yaml"]


def write(tmp_path, models):
    p = tmp_path / "m.yaml"
    p.write_text(yaml.safe_dump({"models": models}), encoding="utf-8")
    return p


def with_(**over):
    d = dict(GOOD)
    d.update(over)
    return d


def test_example_file_loads():
    models = load_models(ROOT / "config" / "models.example.yaml")
    assert {"groq-gpt-oss-120b", "groq-gpt-oss-20b", "groq-qwen3-27b", "ollama-llama-3b", "claude-haiku"} <= set(models)
    assert models["claude-haiku"].api == "anthropic"


def test_defaults_and_trailing_slash_removed(tmp_path):
    m = load_models(write(tmp_path, [GOOD]))["m"]
    assert m.base_url == "http://x/v1" and m.limits.max_concurrent == 5


def test_cost_uses_both_prices(tmp_path):
    m = load_models(write(tmp_path, [GOOD]))["m"]
    assert m.cost(1_000_000, 500_000) == pytest.approx(2.0)


def test_key_comes_from_environment(tmp_path, monkeypatch):
    m = load_models(write(tmp_path, [GOOD]))["m"]
    monkeypatch.delenv("MY_KEY", raising=False)
    with pytest.raises(ConfigError, match="MY_KEY is not set"):
        m.api_key()
    monkeypatch.setenv("MY_KEY", " secret ")
    assert m.api_key() == "secret"


def test_no_key_needed_when_env_name_empty(tmp_path):
    assert load_models(write(tmp_path, [with_(api_key_env="")]))["m"].api_key() == ""


@pytest.mark.parametrize("bad,msg", [
    (with_(api="gemini"), "api must be one of"),
    (with_(id=""), "needs a text 'id'"),
    (with_(price_per_million_tokens={"input": 1}), "exactly 'input' and 'output'"),
    (with_(price_per_million_tokens={"input": -1, "output": 1}), "price input"),
    (with_(api_key="sk-123"), "do not put keys"),
    (with_(limits=dict(LIMITS, max_concurrent=0)), "max_concurrent"),
    (with_(limits=dict(LIMITS, speed=1)), "unknown limits"),
    ({k: v for k, v in GOOD.items() if k != "model"}, "missing 'model'"),
])
def test_bad_model_gives_clear_error(tmp_path, bad, msg):
    with pytest.raises(ConfigError, match=msg):
        load_models(write(tmp_path, [bad]))


def test_duplicate_ids_rejected(tmp_path):
    with pytest.raises(ConfigError, match="duplicate"):
        load_models(write(tmp_path, [GOOD, GOOD]))


def test_missing_file_bad_yaml_and_empty(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_models(tmp_path / "nope.yaml")
    p = tmp_path / "bad.yaml"
    p.write_text("models: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_models(p)
    p.write_text("other: 1", encoding="utf-8")
    with pytest.raises(ConfigError, match="'models:' list"):
        load_models(p)


def test_env_file_does_not_override_real_variables(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("# c\nA_KEY=one\nB_KEY='two'\n\nBAD LINE\n", encoding="utf-8")
    monkeypatch.setenv("A_KEY", "real")
    monkeypatch.delenv("B_KEY", raising=False)
    assert load_env_file(f) == ["B_KEY"]
    import os
    assert os.environ["A_KEY"] == "real" and os.environ["B_KEY"] == "two"
    monkeypatch.delenv("B_KEY")


def test_example_gpt_oss_settings():
    m = load_models(ROOT / "config" / "models.example.yaml")["groq-gpt-oss-120b"]
    assert m.model == "openai/gpt-oss-120b" and m.reasoning_effort == "low"
    assert m.limits.tokens_per_minute == 8000 and m.limits.max_output_tokens == 4096


def test_reasoning_effort_is_optional(tmp_path):
    m = load_models(write(tmp_path, [GOOD]))["m"]
    assert m.reasoning_effort is None and m.limits.tokens_per_minute == 8000


def test_reasoning_effort_and_tokens_per_minute_load(tmp_path):
    m = load_models(write(tmp_path, [with_(reasoning_effort="low", limits=dict(LIMITS, tokens_per_minute=6000))]))["m"]
    assert m.reasoning_effort == "low" and m.limits.tokens_per_minute == 6000


@pytest.mark.parametrize("bad,msg", [
    (with_(reasoning_effort="extreme"), "reasoning_effort must be one of"),
    (with_(api="anthropic", reasoning_effort="low"), "only works with api openai"),
    (with_(limits=dict(LIMITS, tokens_per_minute=0)), "tokens_per_minute"),
])
def test_bad_reasoning_settings_give_clear_error(tmp_path, bad, msg):
    with pytest.raises(ConfigError, match=msg):
        load_models(write(tmp_path, [bad]))


def test_fallback_must_be_a_known_other_model(tmp_path):
    models = load_models(write(tmp_path, [with_(id="a", fallback="b"), with_(id="b")]))
    assert models["a"].fallback == "b" and models["b"].fallback is None
    with pytest.raises(ConfigError, match="not in the models list"):
        load_models(write(tmp_path, [with_(id="a", fallback="zzz")]))
    with pytest.raises(ConfigError, match="same model"):
        load_models(write(tmp_path, [with_(id="a", fallback="a")]))


@pytest.mark.parametrize("name", ["requests_per_minute", "tokens_per_minute"])
def test_both_rate_limits_are_required(tmp_path, name):
    limits = {k: v for k, v in LIMITS.items() if k != name}
    with pytest.raises(ConfigError, match=f"model 'm': limits needs '{name}'"):
        load_models(write(tmp_path, [with_(limits=limits)]))


def test_limits_block_is_required(tmp_path):
    bad = {k: v for k, v in GOOD.items() if k != "limits"}
    with pytest.raises(ConfigError, match="model 'm': limits must be a mapping"):
        load_models(write(tmp_path, [bad]))


@pytest.mark.parametrize("name", EXAMPLES)
def test_every_example_model_has_both_rate_limits(name):
    raw = yaml.safe_load((ROOT / "config" / name).read_text(encoding="utf-8"))
    for model in raw["models"]:
        assert model["limits"]["requests_per_minute"] > 0, model["id"]
        assert model["limits"]["tokens_per_minute"] > 0, model["id"]
    for model in load_models(ROOT / "config" / name).values():
        assert model.limits.requests_per_minute > 0 and model.limits.tokens_per_minute > 0
