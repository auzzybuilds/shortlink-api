import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int
    retry_after: int


class SlidingWindowLimiter:
    """In-process sliding-window limiter.

    Time is measured with a monotonic clock, so wall-clock jumps cannot reset a
    window. State is per process and is not shared between replicas.
    """

    def __init__(
        self,
        max_requests: int,
        window_seconds: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 10_000,
    ) -> None:
        if max_requests < 1 or window_seconds < 1:
            raise ValueError("max_requests and window_seconds must be positive")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._max_keys = max_keys
        self._events: dict[str, deque[float]] = {}
        self._checks = 0

    def check(self, key: str) -> RateLimitResult:
        now = self._clock()
        cutoff = now - self.window_seconds
        self._checks += 1
        if self._checks % 512 == 0:
            self._sweep(cutoff)

        events = self._events.get(key)
        if events is None:
            if len(self._events) >= self._max_keys:
                # Evict the least recently used key in O(1); periodic sweeps
                # above clear expired buckets without scanning on every new key.
                self._events.pop(next(iter(self._events)))
            events = deque()
            self._events[key] = events
        else:
            # Refresh recency so active clients are not evicted ahead of idle
            # buckets when the key table is full.
            self._events[key] = self._events.pop(key)

        while events and events[0] <= cutoff:
            events.popleft()

        if len(events) >= self.max_requests:
            retry_after = max(1, math.ceil(events[0] + self.window_seconds - now))
            return RateLimitResult(
                allowed=False,
                limit=self.max_requests,
                remaining=0,
                reset_seconds=retry_after,
                retry_after=retry_after,
            )

        events.append(now)
        reset_seconds = max(1, math.ceil(events[0] + self.window_seconds - now))
        return RateLimitResult(
            allowed=True,
            limit=self.max_requests,
            remaining=self.max_requests - len(events),
            reset_seconds=reset_seconds,
            retry_after=0,
        )

    def _sweep(self, cutoff: float) -> None:
        stale = [key for key, events in self._events.items() if not events or events[-1] <= cutoff]
        for key in stale:
            del self._events[key]
