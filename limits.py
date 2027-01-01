"""Bound request latency even during a slow library call."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextvars import ContextVar
import math
import time


class Budget(Exception):
    pass


workers = ThreadPoolExecutor(max_workers=2)
expires = ContextVar("expires", default=math.inf)


def checkpoint():
    if time.monotonic() >= expires.get():
        raise Budget()


class RequestBudget:
    def __init__(self, seconds):
        self.start = time.monotonic()
        seconds = float(seconds)
        if not math.isfinite(seconds) or seconds <= 0:
            raise Budget()
        self.end = self.start + seconds
        self.cutoff = self.end - min(.15, seconds * .12)

    def run(self, fn, *args):
        def isolated():
            token = expires.set(self.cutoff)
            try:
                checkpoint()
                result = fn(*args)
                checkpoint()
                return result
            finally:
                expires.reset(token)

        future = workers.submit(isolated)
        try:
            return future.result(timeout=max(0, self.cutoff - time.monotonic()))
        except TimeoutError:
            future.cancel()
            raise Budget() from None
