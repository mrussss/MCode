"""Estimate wire input using the character ratio from My-Pi-Agent."""

import json

from my_agent_llm import Message
from my_agent_llm.providers.registry import PROVIDER_REGISTRY

from .errors import ContextEstimationError
from .models import ContextRequest

CHARS_PER_TOKEN = 4
IMAGE_EQUIVALENT_CHARS = 4800


def approximate_tokens(serialized: str) -> int:
    return max(1, len(serialized) // CHARS_PER_TOKEN)


def _without_image_data(message: dict) -> dict:
    content = message.get("content")
    if not isinstance(content, list):
        return message
    return {**message, "content": [
        {**part, "data": "x"} if part.get("type") == "image" and part.get("data") else part
        for part in content
    ]}


def _wire_chars(payload: dict) -> int:
    # Work on provider output so images dropped by the provider do not count.
    images = 0

    def redact(value):
        nonlocal images
        if isinstance(value, list):
            return [redact(item) for item in value]
        if not isinstance(value, dict):
            return value
        if value.get("type") == "image_url":
            images += 1
            url = value["image_url"]
            return {**value, "image_url": {**url, "url": url["url"].partition(",")[0] + ","}}
        if value.get("type") == "image":
            images += 1
            block = {key: item for key, item in value.items() if key not in {"data", "asset_path"}}
            if "source" in block:
                block["source"] = {key: item for key, item in block["source"].items() if key != "data"}
            return block
        if "inlineData" in value:
            images += 1
            return {**value, "inlineData": {k: v for k, v in value["inlineData"].items() if k != "data"}}
        # Tool arguments and schemas are data, even when they contain image-like keys.
        return {key: item if key in {"tools", "tool_calls", "input", "functionCall", "functionResponse", "metadata"}
                else redact(item) for key, item in value.items()}

    serialized = json.dumps(redact(payload), allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    return len(serialized) + images * IMAGE_EQUIVALENT_CHARS


class TokenEstimator:
    version = "serialized-chars-v1"

    def __init__(self) -> None:
        self._ratios: dict[tuple[str, str], float] = {}

    def count_chars(self, request: ContextRequest, messages: list[dict]) -> int:
        try:
            inputs = [{"role": role, "content": text} for role, text in (
                ("system", request.system_prompt), ("developer", request.developer_prompt),
            ) if text]
            inputs.extend(_without_image_data(message) for message in messages)
            provider = PROVIDER_REGISTRY.get(request.provider)
            if provider is None:
                # Standalone Context callers have no Provider serializer.
                payload = {"messages": inputs, "tools": request.tool_schemas}
            else:
                payload = provider.model_input([Message.model_validate(message) for message in inputs], request.tool_schemas)
            return _wire_chars(payload)
        except Exception as error:
            raise ContextEstimationError("Could not estimate the model request") from error

    def estimate(self, request: ContextRequest, messages: list[dict]) -> int:
        return self.adjusted(request, self.count_chars(request, messages))

    def adjusted(self, request: ContextRequest, chars: int) -> int:
        ratio = self._ratios.get((request.provider, request.model))
        return max(1, chars // CHARS_PER_TOKEN) if ratio is None else max(1, round(chars * ratio))

    def calibrate(self, request: ContextRequest, usage: dict | None, chars: int) -> None:
        if not isinstance(usage, dict) or type(chars) is not int or chars <= 0:
            return
        if "prompt_tokens" in usage:
            # MCode Providers normalize prompt_tokens to non-cached input.
            parts = [usage["prompt_tokens"]]
            if not {"prompt_cache_hit_tokens", "prompt_tokens_details"} & usage.keys():
                parts.extend(usage.get(key, 0) for key in ("cache_read_tokens", "cache_write_tokens"))
        else:
            # Raw input_tokens generally includes its cache breakdown. Anthropic's
            # native input_tokens excludes both cache reads and cache creation.
            parts = [usage.get("input_tokens")]
            if request.provider == "anthropic":
                parts.extend(usage.get(key, 0) for key in ("cache_read_input_tokens", "cache_creation_input_tokens"))
        if any(type(value) is not int or value < 0 for value in parts):
            return
        actual = sum(parts)
        if actual:
            self._ratios[request.provider, request.model] = max(0.1, min(actual / chars, 2.5))
