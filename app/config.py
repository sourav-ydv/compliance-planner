import os
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
APIS = ("openai", "anthropic")
REQUIRED_LIMITS = ("requests_per_minute", "tokens_per_minute")
LIMIT_NAMES = {"requests_per_minute", "max_concurrent", "timeout_s", "max_output_tokens", "tokens_per_minute",
               "output_tokens_per_minute"}
REASONING_EFFORTS = ("none", "default", "low", "medium", "high")
STEP_NAMES = ("analyse", "draft", "check")


class ConfigError(Exception):
    pass


class MissingApiKey(ConfigError):
    pass


@dataclass(frozen=True)
class Limits:
    requests_per_minute: int = 30
    max_concurrent: int = 5
    timeout_s: float = 60.0
    max_output_tokens: int = 2048
    tokens_per_minute: int | None = None
    output_tokens_per_minute: int | None = None


@dataclass(frozen=True)
class ModelConfig:
    id: str
    api: str
    base_url: str
    api_key_env: str
    model: str
    price_input: float
    price_output: float
    limits: Limits
    reasoning_effort: str | None = None
    fallback: str | None = None

    def api_key(self):
        if not self.api_key_env:
            return ""
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise MissingApiKey(f"model '{self.id}': environment variable {self.api_key_env} is not set")
        return key

    def cost(self, input_tokens, output_tokens):
        return (input_tokens * self.price_input + output_tokens * self.price_output) / 1_000_000


def check_number(value, where, minimum=0.0):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < minimum:
        raise ConfigError(f"{where} must be a number >= {minimum}, got {value!r}")
    return value


def parse_limits(raw, model_id):
    if not isinstance(raw, dict):
        raise ConfigError(f"model '{model_id}': limits must be a mapping with {list(REQUIRED_LIMITS)}")
    for name in REQUIRED_LIMITS:
        if raw.get(name) is None:
            raise ConfigError(f"model '{model_id}': limits needs '{name}'")
    unknown = set(raw) - LIMIT_NAMES
    if unknown:
        raise ConfigError(f"model '{model_id}': unknown limits {sorted(unknown)}")
    default = Limits()

    def get(name, minimum):
        return check_number(raw.get(name, getattr(default, name)), f"model '{model_id}' {name}", minimum)

    output_per_minute = parse_per_minute(raw, "output_tokens_per_minute", model_id)
    max_output = int(get("max_output_tokens", 1))
    if output_per_minute:
        max_output = min(max_output, output_per_minute)
    return Limits(
        requests_per_minute=int(get("requests_per_minute", 1)),
        max_concurrent=int(get("max_concurrent", 1)),
        timeout_s=float(get("timeout_s", 0.1)),
        max_output_tokens=max_output,
        tokens_per_minute=parse_per_minute(raw, "tokens_per_minute", model_id),
        output_tokens_per_minute=output_per_minute,
    )


def parse_per_minute(raw, name, model_id):
    value = raw.get(name)
    if value is None:
        return None
    return int(check_number(value, f"model '{model_id}' {name}", 1))


def parse_reasoning_effort(raw, model_id):
    effort = raw.get("reasoning_effort")
    if effort is None:
        return None
    if effort not in REASONING_EFFORTS:
        raise ConfigError(f"model '{model_id}': reasoning_effort must be one of {list(REASONING_EFFORTS)}, got {effort!r}")
    if raw["api"] != "openai":
        raise ConfigError(f"model '{model_id}': reasoning_effort only works with api openai")
    return effort


def parse_model(raw, index):
    if not isinstance(raw, dict):
        raise ConfigError(f"models[{index}] must be a mapping")
    model_id = raw.get("id")
    if not isinstance(model_id, str) or not model_id:
        raise ConfigError(f"models[{index}] needs a text 'id'")
    for name in ("api", "base_url", "model", "price_per_million_tokens"):
        if name not in raw:
            raise ConfigError(f"model '{model_id}': missing '{name}'")
    if raw["api"] not in APIS:
        raise ConfigError(f"model '{model_id}': api must be one of {list(APIS)}, got {raw['api']!r}")
    price = raw["price_per_million_tokens"]
    if not isinstance(price, dict) or set(price) != {"input", "output"}:
        raise ConfigError(f"model '{model_id}': price_per_million_tokens needs exactly 'input' and 'output'")
    if "key" in raw or "api_key" in raw:
        raise ConfigError(f"model '{model_id}': do not put keys in the file, use api_key_env")
    return ModelConfig(
        id=model_id,
        api=raw["api"],
        base_url=str(raw["base_url"]).rstrip("/"),
        api_key_env=raw.get("api_key_env") or "",
        model=str(raw["model"]),
        price_input=float(check_number(price["input"], f"model '{model_id}' price input")),
        price_output=float(check_number(price["output"], f"model '{model_id}' price output")),
        limits=parse_limits(raw.get("limits"), model_id),
        reasoning_effort=parse_reasoning_effort(raw, model_id),
        fallback=raw.get("fallback") or None,
    )


def read_yaml(path):
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"config file not found: {path}")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"{path} is not valid YAML: {e}") from e


def load_models(path):
    data = read_yaml(path)
    if not isinstance(data, dict) or not isinstance(data.get("models"), list) or not data["models"]:
        raise ConfigError(f"{path} must have a non-empty 'models:' list")
    models = {}
    for i, raw in enumerate(data["models"]):
        model = parse_model(raw, i)
        if model.id in models:
            raise ConfigError(f"duplicate model id '{model.id}'")
        models[model.id] = model
    for model in models.values():
        check_fallback(model, models)
    return models


def check_fallback(model, models):
    if model.fallback is None:
        return
    if model.fallback not in models:
        raise ConfigError(f"model '{model.id}': fallback '{model.fallback}' is not in the models list")
    if model.fallback == model.id:
        raise ConfigError(f"model '{model.id}': fallback cannot be the same model")


def parse_steps(raw, models, where):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: steps must be a mapping like {{draft: model-id}}")
    unknown = set(raw) - set(STEP_NAMES)
    if unknown:
        raise ConfigError(f"{where}: unknown steps {sorted(unknown)}, use {list(STEP_NAMES)}")
    for step, model_id in raw.items():
        if model_id not in models:
            raise ConfigError(f"{where}: step '{step}' uses model '{model_id}', which is not in the models list")
    return dict(raw)


def load_steps(path, models):
    data = read_yaml(path)
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must be a mapping")
    return parse_steps(data.get("steps"), models, str(path))


def load_env_file(path=None):
    path = Path(path) if path else ROOT / ".env"
    names = []
    if not path.exists():
        return names
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        if name and name not in os.environ:
            os.environ[name] = value.strip().strip('"').strip("'")
            names.append(name)
    return names
