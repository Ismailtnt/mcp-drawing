"""Execution limits: timeouts, concurrency, and result-size bounds."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

import anyio
import anyio.to_thread

T = TypeVar("T")


class ProcessingTimeout(TimeoutError):
    pass


class JobLimiter:
    """Runs blocking processing in worker threads with a concurrency cap and a timeout.

    Note: Python threads cannot be forcibly killed.  When a timeout fires the
    caller gets an error immediately and the worker thread is abandoned; it
    finishes in the background while still holding its concurrency slot.
    Per-file size / page limits are the primary defence; for hard isolation run
    the server under OS-level resource limits (see docs/SECURITY.md).
    """

    def __init__(self, max_concurrent: int, timeout_s: float) -> None:
        self.limiter = anyio.CapacityLimiter(max_concurrent)
        self.timeout_s = timeout_s

    async def run(self, fn: Callable[..., T], *args: object, timeout_s: float | None = None) -> T:
        limit = timeout_s or self.timeout_s
        try:
            with anyio.fail_after(limit):
                return await anyio.to_thread.run_sync(fn, *args, limiter=self.limiter, abandon_on_cancel=True)
        except TimeoutError:
            raise ProcessingTimeout(f"Processing exceeded the {limit:g}s time limit") from None


def clamp_limit(requested: int | None, default: int, maximum: int) -> int:
    if requested is None:
        return default
    return max(1, min(int(requested), maximum))
