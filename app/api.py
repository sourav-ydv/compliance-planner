import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import ROOT, STEP_NAMES, ConfigError, MissingApiKey, load_env_file, load_models, load_steps
from app.llm import LLMAuthError, LLMError, LLMRateLimited, LLMTimeout
from app.budget import request_cap
from app.guard import Guard
from app.pipeline import BadModelOutput, BudgetExceeded, Resources, all_steps, run_plan

DEFAULT_MODEL = "groq-gpt-oss-120b"
STATIC = Path(__file__).parent / "static"


class PlanRequest(BaseModel):
    scenario: str = Field(min_length=10, max_length=5000)
    max_cost_usd: float | None = Field(default=None, gt=0)


def error_response(status, kind, message, cost_usd=None):
    error = {"type": kind, "message": message}
    if cost_usd:
        error["cost_usd"] = round(cost_usd, 8)
    return JSONResponse(status_code=status, content={"error": error})


def spent(exc):
    return getattr(exc, "cost_usd", None)


def models_path(path=None):
    chosen = path or os.environ.get("PLAN_MODELS_FILE")
    if chosen:
        return Path(chosen)
    own = ROOT / "config" / "models.yaml"
    return own if own.exists() else ROOT / "config" / "models.example.yaml"


def selected_path(path=None):
    return Path(path or os.environ.get("PLAN_SELECTED_FILE") or ROOT / "config" / "selected.yaml")


def pick_model(model_id=None, path=None):
    load_env_file()
    path = models_path(path)
    models = load_models(path)
    model_id = model_id or os.environ.get("PLAN_MODEL") or DEFAULT_MODEL
    if model_id not in models:
        raise ConfigError(f"model '{model_id}' is not in {path}")
    return models[model_id]


def pick_models(model_id=None, path=None, selected=None):
    default = pick_model(model_id, path)
    if model_id:
        return all_steps(default)
    models = load_models(models_path(path))
    chosen = load_steps(models_path(path), models)
    if selected_path(selected).exists():
        chosen.update(load_steps(selected_path(selected), models))
    return {step: models[chosen.get(step, default.id)] for step in STEP_NAMES}


def build_usage(result):
    return {
        "cost_usd": round(result.cost_usd, 8),
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_ms": result.latency_ms,
        "models": [dict(s, cost_usd=round(s["cost_usd"], 8)) for s in result.steps],
    }


def model_catalog(models, from_file):
    steps = models if isinstance(models, dict) else all_steps(models)
    catalog = load_models(models_path()) if from_file else {}
    catalog.update({c.id: c for c in steps.values()})
    return catalog


def create_app(cfg=None, resources=None, guard=None):
    app = FastAPI(title="Compliance Planner")
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    state = {"models": cfg, "resources": resources, "guard": guard}

    def load_state():
        if state["models"] is None:
            state["models"] = pick_models()
        if state["guard"] is None:
            state["guard"] = Guard.from_env(model_catalog(state["models"], cfg is None))
        if state["resources"] is None:
            state["resources"] = Resources.load()
        return state["models"], state["resources"], state["guard"]

    @app.exception_handler(RequestValidationError)
    async def bad_input(request: Request, exc: RequestValidationError):
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"] if p != "body")
        return error_response(422, "invalid_request", f"{where}: {first['msg']}")

    @app.exception_handler(BudgetExceeded)
    async def over_budget(request: Request, exc: BudgetExceeded):
        return error_response(402, "budget_exceeded", str(exc), spent(exc))

    @app.exception_handler(LLMRateLimited)
    async def rate_limited(request: Request, exc: LLMRateLimited):
        response = error_response(429, "rate_limited", str(exc), spent(exc))
        if exc.retry_after:
            response.headers["retry-after"] = str(exc.retry_after)
        return response

    @app.exception_handler(LLMTimeout)
    async def timed_out(request: Request, exc: LLMTimeout):
        return error_response(504, "timeout", str(exc), spent(exc))

    @app.exception_handler(LLMAuthError)
    async def bad_key(request: Request, exc: LLMAuthError):
        return error_response(502, "model_auth_error", str(exc), spent(exc))

    @app.exception_handler(LLMError)
    async def model_failed(request: Request, exc: LLMError):
        return error_response(502, "model_error", str(exc), spent(exc))

    @app.exception_handler(BadModelOutput)
    async def bad_output(request: Request, exc: BadModelOutput):
        return error_response(502, "bad_model_output", str(exc), spent(exc))

    @app.exception_handler(MissingApiKey)
    async def missing_key(request: Request, exc: MissingApiKey):
        return error_response(503, "missing_api_key", f"{exc}. Set it in .env or the environment and restart.")

    @app.exception_handler(ConfigError)
    async def bad_config(request: Request, exc: ConfigError):
        return error_response(500, "config_error", str(exc))

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        return error_response(500, "internal_error", f"{type(exc).__name__}: {exc}")

    @app.post("/v1/plan")
    def plan(body: PlanRequest):
        models, res, guard = load_state()
        result = run_plan(body.scenario, models, res, max_cost_usd=request_cap(body.max_cost_usd), guard=guard)
        return {
            "plan": result.plan,
            "not_allowed": result.not_allowed,
            "open_questions": result.open_questions,
            "usage": build_usage(result),
            "citation_counts": result.citation_counts,
            "incomplete": result.incomplete,
            "incomplete_reasons": result.incomplete_reasons,
        }

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(STATIC / "index.html")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/v1/usage")
    def usage():
        return load_state()[2].stats()

    return app


app = create_app()
