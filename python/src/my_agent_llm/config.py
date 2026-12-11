"""LLM 客户端配置：集中校验、可复用、不可变。"""

from typing import Literal

import httpx
import httpx2
from pydantic import BaseModel, ConfigDict, Field

ReasoningEffort = Literal["none", "low", "high", "max"]
DEFAULT_REQUEST_DEADLINE_SECONDS = 300


class Config(BaseModel):
    """统一配置：provider/model/api_key/采样参数/网络参数。"""

    provider: str = "openai"
    model: str | None = None
    api_key: str | None = None
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    timeout: int = Field(default=120, ge=1)
    request_deadline_s: float = Field(default=DEFAULT_REQUEST_DEADLINE_SECONDS, gt=0, allow_inf_nan=False)
    max_retries: int = Field(default=3, ge=0)
    base_url: str | None = None
    reasoning_effort: ReasoningEffort | None = None

    model_config = ConfigDict(frozen=True)

    def network_timeout(self, *, use_httpx2: bool = True) -> int | httpx.Timeout | httpx2.Timeout:
        """显式的旧标量仍适用于所有网络阶段。默认分开限制建连、连接池及读写。"""
        if "timeout" in self.model_fields_set:
            return self.timeout
        timeout = httpx2.Timeout if use_httpx2 else httpx.Timeout
        return timeout(connect=15, pool=10, write=30, read=self.timeout)
