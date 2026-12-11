"""参考 My-Pi-Agent 的重试策略，为服务端要求的退避设置等待预算。"""

import asyncio
import math
import random
import re
from dataclasses import dataclass

from my_agent_llm.events import ProviderError

from .cancellation import CancellationToken, RunCancelled

_PERMANENT = re.compile(
    r"insufficient.quota|quota exceeded|quota exhausted|available balance|out of budget|"
    r"usage limit reached|billing|invalid.api.key|unauthorized|permission.denied|bad request",
    re.IGNORECASE,
)
_TRANSIENT = re.compile(
    r"overloaded|rate.?limit|too many requests|service.?unavailable|server.?error|"
    r"network.?error|connection.?(?:error|refused|lost|reset)|timed?\s*out|timeout|"
    r"socket hang up|peer closed connection",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class AutoRetryPolicy:
    max_retries: int = 3
    base_delay_ms: float = 2000
    max_delay_ms: float = 30000
    jitter: float = 0.2
    budget_s: float = 600

    def __post_init__(self) -> None:
        if self.max_retries < 0 or any(
            not math.isfinite(value) or value < 0
            for value in (self.base_delay_ms, self.max_delay_ms, self.jitter)
        ):
            raise ValueError("Retry settings must be finite and nonnegative")
        if not math.isfinite(self.budget_s) or self.budget_s <= 0:
            raise ValueError("Model retry budget must be finite and positive")

    def is_retryable(self, error: ProviderError) -> bool:
        if error.permanent:
            return False
        if error.status_code in (408, 429):
            return not _PERMANENT.search(str(error))
        if error.status_code is not None:
            return error.status_code in {500, 502, 503, 504, 520, 524, 529}
        if error.transient:
            return True
        return not _PERMANENT.search(str(error)) and bool(_TRANSIENT.search(str(error)))

    def delay_ms(self, attempt: int, error: ProviderError) -> float | None:
        if attempt > self.max_retries or not self.is_retryable(error):
            return None
        if error.retry_after is not None:
            delay = error.retry_after * 1000
            return delay if delay <= self.max_delay_ms else None
        try:
            delay = math.ldexp(self.base_delay_ms, max(0, attempt - 1))
        except OverflowError:
            return self.max_delay_ms
        factor = 1 + random.uniform(-self.jitter, self.jitter) if self.jitter else 1
        return min(self.max_delay_ms, max(0, delay * factor))

    async def wait(self, delay_ms: float, token: CancellationToken) -> None:
        try:
            async with asyncio.timeout(delay_ms / 1000):
                await token.wait()
        except TimeoutError:
            pass
        if token.is_cancelled():
            raise RunCancelled(token.reason)
