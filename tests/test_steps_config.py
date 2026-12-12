import pytest
import yaml

from app.api import pick_models
from app.config import ConfigError, load_models, load_steps, parse_steps

MODEL = {"api": "openai", "base_url": "http://x", "model": "m", "price_per_million_tokens": {"input": 1, "output": 2},
         "limits": {"requests_per_minute": 30, "tokens_per_minute": 8000}}


def write_models(tmp_path, steps=None):
    data = {"models": [dict(MODEL, id="a"), dict(MODEL, id="b"), dict(MODEL, id="c")]}
    if steps is not None:
        data["steps"] = steps
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def write_selected(tmp_path, steps):
    path = tmp_path / "selected.yaml"
    path.write_text(yaml.safe_dump({"steps": steps}), encoding="utf-8")
    return path


def chosen(models):
    return {step: cfg.id for step, cfg in models.items()}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("PLAN_MODEL", "PLAN_MODELS_FILE", "PLAN_SELECTED_FILE"):
        monkeypatch.delenv(name, raising=False)


def test_example_steps_point_at_listed_models():
    models = load_models("config/models.example.yaml")
    steps = load_steps("config/models.example.yaml", models)
    assert steps == {"analyse": "groq-gpt-oss-120b", "draft": "groq-gpt-oss-120b", "check": "groq-gpt-oss-20b"}


def test_no_steps_section_is_fine(tmp_path):
    path = write_models(tmp_path)
    assert load_steps(path, load_models(path)) == {}


@pytest.mark.parametrize("steps,msg", [(["a"], "must be a mapping"), ({"polish": "a"}, "unknown steps"),
                                       ({"draft": "zzz"}, "not in the models list")])
def test_bad_steps_give_clear_error(steps, msg):
    with pytest.raises(ConfigError, match=msg):
        parse_steps(steps, {"a": object()}, "models.yaml")


def test_unmapped_steps_use_the_default_model(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAN_MODEL", "b")
    path = write_models(tmp_path, {"draft": "a"})
    models = pick_models(path=path, selected=tmp_path / "none.yaml")
    assert chosen(models) == {"analyse": "b", "draft": "a", "check": "b"}


def test_selected_file_wins_over_models_file(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAN_MODEL", "a")
    path = write_models(tmp_path, {"draft": "b", "check": "b"})
    selected = write_selected(tmp_path, {"check": "c"})
    assert chosen(pick_models(path=path, selected=selected)) == {"analyse": "a", "draft": "b", "check": "c"}


def test_selected_file_from_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAN_MODEL", "a")
    monkeypatch.setenv("PLAN_SELECTED_FILE", str(write_selected(tmp_path, {"analyse": "c"})))
    assert chosen(pick_models(path=write_models(tmp_path)))["analyse"] == "c"


def test_model_argument_runs_every_step_on_that_model(tmp_path):
    path = write_models(tmp_path, {"draft": "b"})
    selected = write_selected(tmp_path, {"check": "c"})
    assert chosen(pick_models("a", path, selected)) == {"analyse": "a", "draft": "a", "check": "a"}


def test_bad_selected_file_is_config_error(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAN_MODEL", "a")
    selected = write_selected(tmp_path, {"draft": "missing"})
    with pytest.raises(ConfigError, match="missing"):
        pick_models(path=write_models(tmp_path), selected=selected)
