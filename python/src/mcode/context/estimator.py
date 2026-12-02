"""Estimate serialized requests and calibrate against model prompt usage."""

import json
import math
import re
from collections.abc import Callable, Mapping
from copy import copy

from .errors import ContextEstimationError
from .models import ContextRequest

type ModelKey = tuple[str, str]
type Tokenizer = Callable[[str], int]
_PARTS = re.compile(r"[A-Za-z_]+|[0-9]+|[^\x00-\x7f]|[^A-Za-z_0-9\s]|\s+")


def approximate_tokens(serialized: str) -> int:
    total = 0
    for match in _PARTS.finditer(serialized):
        part = match[0]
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
    version = "serialized-v2"

    def __init__(
        self, tokenizers: Mapping[ModelKey, Tokenizer] | None = None, *, alpha: float = 0.20,
        unknown_image_tokens: int = 4096,
    ) -> None:
        if not 0 < alpha <= 1 or unknown_image_tokens <= 0:
            raise ValueError("Invalid token estimator configuration")
        self._tokenizers = dict(tokenizers or {})
        self._factor: dict[ModelKey, float] = {}
        self._alpha = alpha
        self._unknown_image_tokens = unknown_image_tokens

    def _image_cost(self, block: dict) -> int:
        width, height = block.get("width"), block.get("height")
        if type(width) is int and type(height) is int and width > 0 and height > 0:
            tiles = ((width + 383) // 384) * ((height + 383) // 384)
            return 256 * (1 + tiles)
        return self._unknown_image_tokens

    def raw(self, request: ContextRequest, messages: list[dict]) -> int:
        try:
            image_tokens = 0
            text_messages = []
            for message in messages:
                content = message.get("content")
                if not isinstance(content, list):
                    text_messages.append(message)
                    continue
                blocks = []
                for block in content:
                    if block.get("type") == "image":
                        image_tokens += self._image_cost(block)
                        block = copy(block)
                        block.pop("data", None)
                        block.pop("asset_path", None)
                    blocks.append(block)
                text_messages.append({**message, "content": blocks})
            serialized = json.dumps(
                {"system": request.system_prompt, "developer": request.developer_prompt,
                 "messages": text_messages, "tools": request.tool_schemas},
                allow_nan=False, ensure_ascii=False, separators=(",", ":"),
            )
            tokenize = self._tokenizers.get((request.provider, request.model), approximate_tokens)
            count = tokenize(serialized)
            if type(count) is not int or count <= 0:
                raise ValueError("Tokenizer returned an invalid token count")
            return count + 8 + 4 * len(messages) + image_tokens
        except Exception as error:
            raise ContextEstimationError("Could not estimate the model request") from error

    def estimate(self, request: ContextRequest, messages: list[dict]) -> int:
        return self.adjusted(request, self.raw(request, messages))

    def adjusted(self, request: ContextRequest, raw: int) -> int:
        return math.ceil(raw * self._factor.get((request.provider, request.model), 1))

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
