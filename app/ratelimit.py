import threading
import time

WINDOW_S = 60.0


class RateLimiter:
    def __init__(self, requests_per_minute, tokens_per_minute=None, max_concurrent=None, window_s=WINDOW_S,
                 clock=time.monotonic, sleep=time.sleep, output_tokens_per_minute=None):
        self.rpm = requests_per_minute
        self.tpm = tokens_per_minute
        self.otpm = output_tokens_per_minute
        self.window_s = window_s
        self.clock = clock
        self.sleep = sleep
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(max_concurrent) if max_concurrent else None
        self.used = []
        self.peak_requests = 0
        self.peak_tokens = 0
        self.peak_output = 0
        self.waited_s = 0.0

    def drop_old(self, now):
        self.used = [u for u in self.used if now - u[0] < self.window_s]

    def total(self, column):
        return sum(u[column] for u in self.used)

    def fits(self, tokens, output_tokens):
        if not self.used:
            return True
        if self.rpm and len(self.used) + 1 > self.rpm:
            return False
        if self.tpm and self.total(1) + tokens > self.tpm:
            return False
        if self.otpm and self.total(2) + output_tokens > self.otpm:
            return False
        return True

    def try_take(self, tokens, output_tokens=0):
        with self.lock:
            now = self.clock()
            self.drop_old(now)
            if not self.fits(tokens, output_tokens):
                return self.window_s - (now - self.used[0][0])
            self.used.append((now, tokens, output_tokens))
            self.peak_requests = max(self.peak_requests, len(self.used))
            self.peak_tokens = max(self.peak_tokens, self.total(1))
            self.peak_output = max(self.peak_output, self.total(2))
            return 0.0

    def acquire(self, tokens, output_tokens=0):
        waited = 0.0
        pause = self.try_take(tokens, output_tokens)
        while pause > 0:
            self.sleep(pause)
            waited += pause
            pause = self.try_take(tokens, output_tokens)
        with self.lock:
            self.waited_s += waited
        return waited

    def settle(self, reserved, actual, actual_output=0):
        with self.lock:
            for i in range(len(self.used) - 1, -1, -1):
                if self.used[i][1] == reserved:
                    self.used[i] = (self.used[i][0], actual, actual_output)
                    return

    def enter(self):
        if self.slots:
            self.slots.acquire()

    def leave(self):
        if self.slots:
            self.slots.release()

    def stats(self):
        with self.lock:
            return {"peak_requests_per_minute": self.peak_requests, "limit_requests_per_minute": self.rpm,
                    "peak_tokens_per_minute": self.peak_tokens, "limit_tokens_per_minute": self.tpm,
                    "peak_output_tokens_per_minute": self.peak_output,
                    "limit_output_tokens_per_minute": self.otpm,
                    "waited_s": round(self.waited_s, 3)}


class Limiters:
    def __init__(self, window_s=WINDOW_S, clock=time.monotonic, sleep=time.sleep):
        self.window_s = window_s
        self.clock = clock
        self.sleep = sleep
        self.lock = threading.Lock()
        self.by_model = {}

    def get(self, cfg):
        with self.lock:
            if cfg.id not in self.by_model:
                limits = cfg.limits
                self.by_model[cfg.id] = RateLimiter(limits.requests_per_minute, limits.tokens_per_minute,
                                                    limits.max_concurrent, self.window_s, self.clock, self.sleep,
                                                    limits.output_tokens_per_minute)
            return self.by_model[cfg.id]

    def stats(self):
        with self.lock:
            limiters = dict(self.by_model)
        return {model_id: limiter.stats() for model_id, limiter in limiters.items()}
