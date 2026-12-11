"""在模型视图中用绝对路径和短预览替代大工具输出，保留已提交历史。"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from mcode.session.jsonl import _private_open, private_tool_directory

from .builder import ContextMessage

DEFAULT_MAX_CHARS = 20_000
DEFAULT_PREVIEW_CHARS = 2_000
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")


@dataclass(frozen=True, slots=True)
class OffloadPolicy:
    """设置开始卸载的字符数和预览长度。"""

    enabled: bool = True
    max_chars: int = DEFAULT_MAX_CHARS
    preview_chars: int = DEFAULT_PREVIEW_CHARS

    def __post_init__(self) -> None:
        if self.max_chars < 1 or self.preview_chars < 0 or self.preview_chars > self.max_chars:
            raise ValueError("Invalid tool output offload thresholds")


@dataclass(frozen=True, slots=True)
class OffloadedOutput:
    tool_call_id: str
    path: str
    original_chars: int
    preview_chars: int


@dataclass(frozen=True, slots=True)
class OffloadResult:
    history: list[ContextMessage]
    outputs: tuple[OffloadedOutput, ...] = ()
    chars_before: int = 0
    chars_after: int = 0


def _call_id(item: ContextMessage, index: int) -> str:
    metadata = item.message.get("metadata") or {}
    value = metadata.get("tool_call_id")
    return str(value) if value not in (None, "") else f"tool-{index}"


def _filename(tool_call_id: str, content: str) -> str:
    readable = _UNSAFE.sub("_", tool_call_id).strip("._")[:80] or "tool"
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
    return f"{readable}-{digest}.txt"


def _preview(path: Path, content: str, limit: int) -> str:
    return (
        "[Tool output persisted outside the session log]\n"
        f"Path: {path}\n"
        f"Preview ({min(limit, len(content))} of {len(content)} characters):\n"
        f"{content[:limit]}\n"
        "[End of preview. Read the path above for the complete result.]"
    )


def _write(path: Path, content: str, *, managed: bool) -> None:
    """原子替换目标，重建模型视图时复用内容相同的私有文件。"""
    if managed:
        private_tool_directory(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    encoded = content.encode()
    try:
        with open(path, "rb", opener=_private_open) as file:
            if file.read(len(encoded) + 1) == encoded:
                if managed and os.name == "posix":
                    os.fchmod(file.fileno(), 0o600)
                return
    except OSError:
        pass
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as file:
            temporary = Path(file.name)
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def offload_tool_outputs(
    history: Sequence[ContextMessage],
    directory: Path | str | None,
    policy: OffloadPolicy | None = None,
    *,
    managed: bool = False,
) -> OffloadResult:
    """落盘失败时保留原始结果，由调用者执行后续硬预算检查。"""
    policy = policy or OffloadPolicy()
    items = list(history)
    if not policy.enabled or directory is None:
        return OffloadResult(items)

    root = Path(directory).absolute()
    outputs: list[OffloadedOutput] = []
    chars_before = chars_after = 0
    for index, item in enumerate(items):
        message = item.message
        content = message.get("content")
        if message.get("role") != "tool" or not isinstance(content, str) or len(content) <= policy.max_chars:
            continue
        tool_call_id = _call_id(item, index)
        path = root / _filename(tool_call_id, content)
        try:
            _write(path, content, managed=managed)
        except OSError:
            continue
        replacement = _preview(path, content, policy.preview_chars)
        items[index] = replace(item, message={**message, "content": replacement})
        outputs.append(OffloadedOutput(tool_call_id, str(path), len(content), len(replacement)))
        chars_before += len(content)
        chars_after += len(replacement)
    return OffloadResult(items, tuple(outputs), chars_before, chars_after)
