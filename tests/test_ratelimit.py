import threading
import time

from app.config import Limits, ModelConfig
from app.ratelimit import Limiters, RateLimiter


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def limiter(rpm=None, tpm=None, concurrent=None):
    clock = FakeClock()
    return RateLimiter(rpm, tpm, concurrent, clock=clock, sleep=clock.sleep), clock


def test_requests_per_minute_waits_for_the_window():
    lim, clock = limiter(rpm=2)
    assert lim.acquire(10) == 0
    clock.now = 20
    assert lim.acquire(10) == 0
    assert lim.acquire(10) == 40
    assert clock.now == 60
    assert lim.stats()["peak_requests_per_minute"] == 2


def test_tokens_per_minute_waits_for_room():
    lim, clock = limiter(tpm=8000)
    lim.acquire(5000)
    assert lim.acquire(4000) == 60
    assert lim.stats()["peak_tokens_per_minute"] == 5000


def test_one_call_bigger_than_the_limit_still_runs_alone():
    lim, _ = limiter(tpm=1000)
    assert lim.acquire(5000) == 0
    assert lim.stats()["peak_tokens_per_minute"] == 5000


def test_waited_time_is_summed_in_stats():
    lim, _ = limiter(rpm=1)
    lim.acquire(1)
    lim.acquire(1)
    lim.acquire(1)
    assert lim.stats()["waited_s"] == 120


def test_parallel_threads_never_pass_the_limits():
    lim = RateLimiter(10, 1000, window_s=0.5)

    def work():
        lim.acquire(100)

    threads = [threading.Thread(target=work) for _ in range(25)]
    started = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stats = lim.stats()
    assert stats["peak_requests_per_minute"] <= 10
    assert stats["peak_tokens_per_minute"] <= 1000
    assert time.monotonic() - started >= 1.0


def test_max_concurrent_caps_calls_in_flight():
    lim = RateLimiter(None, None, max_concurrent=3)
    busy, peak, lock = [0], [0], threading.Lock()

    def work():
        lim.enter()
        with lock:
            busy[0] += 1
            peak[0] = max(peak[0], busy[0])
        time.sleep(0.05)
        with lock:
            busy[0] -= 1
        lim.leave()

    threads = [threading.Thread(target=work) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak[0] == 3


def test_limiters_keep_one_limiter_per_model():
    def cfg(model_id):
        return ModelConfig(model_id, "openai", "http://x", "", "m", 1.0, 1.0,
                           Limits(requests_per_minute=7, tokens_per_minute=900))

    limiters = Limiters()
    assert limiters.get(cfg("a")) is limiters.get(cfg("a"))
    assert limiters.get(cfg("a")) is not limiters.get(cfg("b"))
    stats = limiters.stats()
    assert set(stats) == {"a", "b"}
    assert stats["a"]["limit_requests_per_minute"] == 7 and stats["a"]["limit_tokens_per_minute"] == 900


def test_settle_swaps_the_reserve_for_real_use():
    lim, clock = limiter(tpm=8000)
    lim.acquire(5000)
    lim.settle(5000, 1200)
    assert lim.acquire(5000) == 0
    assert lim.acquire(5000) == 60
