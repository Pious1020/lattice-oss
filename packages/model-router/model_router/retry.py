from __future__ import annotations

import time
from typing import Callable, TypeVar

T = TypeVar("T")

def retry_call(
    fn: Callable[[], T],
    retries: int = 3,
    transient: tuple[type[BaseException], ...] = (TimeoutError, ConnectionError),
    backoff_s: tuple[float, ...] = (0.1, 0.5, 2.0),
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """
    Call the zero-argument function fn. If it raises an exception in transient,
    retry up to retries times, sleeping between attempts using sleep_fn with the
    durations in backoff_s. Any non-transient exceptions are re-raised immediately.
    """
    attempt = 0
    while True:
        try:
            return fn()
        except transient:
            if attempt >= retries:
                raise
            if backoff_s:
                delay = backoff_s[min(attempt, len(backoff_s) - 1)]
                sleep_fn(delay)
            attempt += 1
