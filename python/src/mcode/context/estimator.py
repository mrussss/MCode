"""Estimate serialized requests and calibrate against model prompt usage."""

import json
import math
import re
from collections.abc import Callable, Mapping

from .errors import ContextEstimationError
from .models import ContextRequest

type ModelKey = tuple[str, str]
type Tokenizer = Callable[[str], int]
_PARTS = re.compile(r"[A-Za-z_]+|[0-9]+|[^\x00-\x7f]|[^A-Za-z_0-9\s]|\s+")


def approximate_tokens(serialized: str) -> int:
    total = 0
    for part in _PARTS.findall(serialized):
        if not part.isascii():
            total += max(1, math.ceil(len(part.encode()) / 2))
        elif part[0].isalpha() or part[0] == "_":
            total += math.ceil(len(part) / 3)
        elif part[0].isdigit():
            total += math.ceil(len(part) / 2)
        elif part.isspace():
            total += math.ceil(len(part) / 4)
        else:
            total += 1
    return total


class TokenEstimator:
    version = "serialized-v1"

    def __init__(self, tokenizers: Mapping[ModelKey, Tokenizer] | None = None, *, alpha: float = 0.20) -> None:
        if not 0 < alpha <= 1:
            raise ValueError("Calibration alpha must be in (0, 1]")
        self._tokenizers = dict(tokenizers or {})
        self._factor: dict[ModelKey, float] = {}
        self._alpha = alpha

    def raw(self, request: ContextRequest, messages: list[dict]) -> int:
        try:
            serialized = json.dumps(
                {"system": request.system_prompt, "developer": request.developer_prompt,
                 "messages": messages, "tools": request.tool_schemas},
                allow_nan=False, ensure_ascii=False, separators=(",", ":"),
            )
            tokenize = self._tokenizers.get((request.provider, request.model), approximate_tokens)
            count = tokenize(serialized)
            if type(count) is not int or count <= 0:
                raise ValueError("Tokenizer returned an invalid token count")
            return count + 8 + 4 * len(messages)
        except Exception as error:
            raise ContextEstimationError("Could not estimate the model request") from error

    def estimate(self, request: ContextRequest, messages: list[dict]) -> int:
        return math.ceil(self.raw(request, messages) * self._factor.get((request.provider, request.model), 1))

    def calibrate(self, request: ContextRequest, usage: dict, raw_estimate: int) -> None:
        key = (request.provider, request.model)
        if key in self._tokenizers or type(raw_estimate) is not int or raw_estimate <= 0:
            return
        actual = usage.get("prompt_tokens", usage.get("input_tokens"))
        cached = [usage.get(field, 0) for field in ("cache_read_tokens", "cache_write_tokens")]
        if type(actual) is not int or actual < 0 or any(type(n) is not int or n < 0 for n in cached):
            return
        ratio = (actual + sum(cached)) / raw_estimate
        if 0.25 <= ratio <= 4:
            old = self._factor.get(key, 1.0)
            self._factor[key] = min(2.0, max(0.75, old + self._alpha * (ratio - old)))
