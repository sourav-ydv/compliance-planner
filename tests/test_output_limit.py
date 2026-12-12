import json
import threading

import pytest
import yaml

from app.config import ConfigError, Limits, load_models
from app.evaluate import Judge, ModelPacers, TokenPacer
from app.guard import Guard
from app.pipeline import Resources, run_plan
from app.ratelimit import Limiters, RateLimiter
from tests.plan_replies import GOOD_PLAN, SCENARIO, chain_replies, reply_with, verdicts_reply
from tests.test_ratelimit import FakeClock

GOOD = {"id": "m", "api": "openai", "base_url": "http://x/v1", "api_key_env": "", "model": "mm",
        "price_per_million_tokens": {"input": 1, "output": 2}}
TOPICS = [{"topic": f"topic {n}", "queries": [f"static ip query {n}"]} for n in range(1, 7)]


@pytest.fixture(scope="module")
def resources():
    return Resources.load()


def load_one(tmp_path, limits):
    p = tmp_path / "m.yaml"
    limits = dict({"requests_per_minute": 30, "tokens_per_minute": 8000}, **limits)
    p.write_text(yaml.safe_dump({"models": [dict(GOOD, limits=limits)]}), encoding="utf-8")
    return load_models(p)["m"]


def test_config_reads_output_tokens_per_minute(tmp_path):
    m = load_one(tmp_path, {"output_tokens_per_minute": 1000, "max_output_tokens": 900})
    assert m.limits.output_tokens_per_minute == 1000 and m.limits.max_output_tokens == 900


def test_output_limit_is_optional(tmp_path):
    assert load_one(tmp_path, {"max_output_tokens": 4096}).limits.output_tokens_per_minute is None


def test_bad_output_limit_is_rejected(tmp_path):
    with pytest.raises(ConfigError, match="output_tokens_per_minute"):
        load_one(tmp_path, {"output_tokens_per_minute": 0})


def test_max_output_is_clamped_to_output_limit(tmp_path):
    m = load_one(tmp_path, {"output_tokens_per_minute": 1000, "max_output_tokens": 4096})
    assert m.limits.max_output_tokens == 1000


def test_example_qwen_fits_its_output_limit():
    qwen = load_models("config/models.example.yaml")["groq-qwen3-27b"]
    assert qwen.limits.output_tokens_per_minute == 1000
    assert qwen.limits.max_output_tokens <= 1000


def test_limiter_waits_for_output_room():
    clock = FakeClock()
    lim = RateLimiter(None, None, clock=clock, sleep=clock.sleep, output_tokens_per_minute=1000)
    assert lim.acquire(1500, 900) == 0
    assert lim.acquire(1500, 900) == 60
    assert lim.stats()["peak_output_tokens_per_minute"] == 900


def test_limiter_settle_frees_unused_output():
    clock = FakeClock()
    lim = RateLimiter(None, None, clock=clock, sleep=clock.sleep, output_tokens_per_minute=1000)
    lim.acquire(1500, 900)
    lim.settle(1500, 700, 100)
    assert lim.acquire(1500, 900) == 0


def test_pacer_waits_for_output_room():
    clock = FakeClock()
    pacer = TokenPacer(None, clock=clock, sleep=clock.sleep, output_tokens_per_minute=1000)
    pacer.record(1200, 667)
    clock.now = 10
    assert pacer.wait_for(1000, 475) == 50


def test_pacers_off_also_skip_output_limit(make_cfg):
    clock = FakeClock()
    cfg = make_cfg(limits=Limits(output_tokens_per_minute=1000))
    off = ModelPacers(0, clock=clock, sleep=clock.sleep)
    off.record(cfg, 900, 900)
    assert off.wait_for(cfg, 900, 900) == 0


def test_judge_keeps_its_answer_under_output_limit(make_cfg):
    judge = Judge(make_cfg(limits=Limits(output_tokens_per_minute=300)))
    assert judge.cfg.limits.max_output_tokens == 300


def topic_run(mock_llm, make_cfg, resources, pacer=None, guard=None):
    mock_llm.reply = chain_replies(json.dumps({"topics": TOPICS}), reply_with(GOOD_PLAN), verdicts_reply(True))
    cfg = make_cfg(limits=Limits(timeout_s=2, output_tokens_per_minute=1000, max_output_tokens=900))
    return run_plan(SCENARIO, cfg, resources, today="2026-12-11", mode="topics", pacer=pacer, guard=guard)


def test_topic_calls_on_pacer_stay_under_output_limit(mock_llm, make_cfg, resources):
    clock = FakeClock()
    pacer = ModelPacers(None, clock=clock, sleep=clock.sleep)
    checks = []
    original = pacer.wait_for

    def wait_for(cfg, tokens, output_tokens=0):
        waited = original(cfg, tokens, output_tokens)
        checks.append(pacer.pacer(cfg).output_in_window() + output_tokens)
        return waited

    pacer.wait_for = wait_for
    result = topic_run(mock_llm, make_cfg, resources, pacer=pacer)
    assert len(result.plan) >= 1
    assert all(r["body"]["max_tokens"] <= 900 for r in mock_llm.requests)
    assert len(checks) == 8 and max(checks) <= 1000
    assert len(clock.sleeps) >= 1


def test_six_parallel_topic_calls_never_pass_output_limit(make_cfg):
    clock = FakeClock()
    lock = threading.Lock()

    def tick(seconds):
        with lock:
            clock.now += seconds

    lim = Limiters(clock=clock, sleep=tick).get(make_cfg(limits=Limits(output_tokens_per_minute=1000)))
    threads = [threading.Thread(target=lim.acquire, args=(1000, 400)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stats = lim.stats()
    assert stats["peak_output_tokens_per_minute"] <= 1000
    assert stats["peak_requests_per_minute"] <= 2
    assert clock.now >= 120


def test_guard_limiter_paces_topic_drafts(mock_llm, make_cfg, resources):
    clock = FakeClock()
    guard = Guard(Limiters(clock=clock, sleep=clock.sleep))
    topic_run(mock_llm, make_cfg, resources, guard=guard)
    stats = guard.stats()["models"]["m1"]
    assert stats["limit_output_tokens_per_minute"] == 1000
    assert stats["peak_output_tokens_per_minute"] <= 1000
    assert len(mock_llm.requests) == 8
