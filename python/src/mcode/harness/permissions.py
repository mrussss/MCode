"""终端宿主与产品权限策略共享的审批契约。"""

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel

from mcode.core.tools.catalog import ToolSpec
from mcode.core.tools.dispatcher import PermissionDecision


@dataclass(frozen=True, slots=True)
class PermissionPrompt:
    """策略明确选择向终端公开的审批说明。"""

    summary: str
    target: str | None = None


type ToolPolicy = Callable[[ToolSpec, BaseModel], PermissionDecision | PermissionPrompt]
