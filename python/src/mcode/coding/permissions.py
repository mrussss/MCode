"""编码操作的风险分类和单次调用的路径绑定。"""

import json
import os
import shlex
import stat
from pathlib import Path
from typing import Literal
from weakref import WeakKeyDictionary

from pydantic import BaseModel

from mcode.core.tools.catalog import ToolExecutionContext, ToolSpec
from mcode.core.tools.dispatcher import PermissionDecision
from mcode.harness.permissions import PermissionPrompt, ToolPolicy

from .tools.inputs import BackgroundJobArgs, BashArgs, EditArgs, ListArgs, PathArgs, ReadArgs, SearchArgs, WriteArgs
from .workspace import Workspace

type PermissionMode = Literal["review", "autonomous"]

_PATH_INPUTS = {
    "read": ReadArgs, "ls": ListArgs, "search": SearchArgs, "write": WriteArgs, "edit": EditArgs,
}
_WRITES = {"write", "edit"}


def _dangerous_command(command: str) -> bool:
    """Catch a few explicit destructive commands without interpreting shell syntax."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|\n")
    lexer.whitespace = " \t\r"
    words = []
    try:
        tokens = list(lexer)
    except ValueError:
        return False
    for word in (*tokens, "\n"):
        if not word or any(char not in ";&|\n" for char in word):
            words.append(word)
            continue
        if words and Path(words[0]).name == "sudo":
            words.pop(0)
        if words:
            name, *args = words
            name = Path(name).name
            if name in {"mkfs", "shutdown", "reboot", "poweroff"} or name.startswith("mkfs."):
                return True
            if name == "rm":
                options = args[:args.index("--")] if "--" in args else args
                recursive = any(
                    arg == "--recursive"
                    or (arg.startswith("-") and not arg.startswith("--") and ("r" in arg or "R" in arg))
                    for arg in options
                )
                protected = {"", "/*", "~", "~/*", "$HOME", "${HOME}", str(Path.home())}
                if recursive and any(arg and arg.rstrip("/") in protected for arg in args):
                    return True
        words.clear()
    return False


def _approval_text(value: str) -> str:
    return value if value.isprintable() else json.dumps(value, ensure_ascii=True)


def _identity(info: os.stat_result | None, *, write: bool) -> tuple[int, ...] | None:
    if info is None:
        return None
    identity = (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode))
    return (*identity, info.st_ctime_ns) if write else identity


class CodingPolicy:
    def __init__(self, workspace: Workspace, mode: str) -> None:
        if mode != "review" and mode != "autonomous":
            raise ValueError("Permission mode must be review or autonomous")
        self.workspace = workspace
        self.mode: PermissionMode = mode
        # The dispatcher reuses the context across approval and execution, then releases it.
        self._targets: WeakKeyDictionary[ToolExecutionContext, tuple[Path, tuple[int, ...] | None, bool]] = WeakKeyDictionary()

    def authorize(
        self, tool: ToolSpec, args: BaseModel, context: ToolExecutionContext, override: ToolPolicy | None = None,
    ) -> PermissionDecision | PermissionPrompt:
        if tool.name == "bash" and isinstance(args, BashArgs):
            if not args.command.strip():
                return PermissionDecision("deny", "Expected a nonempty Bash command")
            if _dangerous_command(args.command):
                return PermissionDecision("deny", "Explicitly destructive Bash command")
            if override is not None:
                return override(tool, args)
            if self.mode == "review":
                cwd = _approval_text(str(self.workspace.root))
                action = "Start background Bash" if args.run_in_background else "Run Bash"
                return PermissionPrompt(f"{action} in {cwd}", _approval_text(args.command))
            return PermissionDecision("allow")

        if tool.name in {"background_status", "background_kill"} and isinstance(args, BackgroundJobArgs):
            if override is not None:
                return override(tool, args)
            if tool.name == "background_kill" and self.mode == "review":
                return PermissionPrompt("Stop background job", args.job_id)
            return PermissionDecision("allow")

        if _PATH_INPUTS.get(tool.name) is not type(args) or not isinstance(args, PathArgs):
            return PermissionDecision("deny", "Unknown coding tool")
        try:
            target = self.workspace.resolve(args.path)
            try:
                info = target.lstat()
            except FileNotFoundError:
                info = None
            if info is not None:
                regular = stat.S_ISREG(info.st_mode)
                directory = stat.S_ISDIR(info.st_mode)
                valid = directory if tool.name == "ls" else regular or (directory and tool.name == "search")
                if not valid:
                    return PermissionDecision("deny", f"Invalid target type: {target}")
        except (OSError, RuntimeError, ValueError) as error:
            return PermissionDecision("deny", f"Invalid path: {error}")

        write = tool.name in _WRITES
        self._targets[context] = (target, _identity(info, write=write), write)
        if override is not None:
            return override(tool, args)
        if not target.is_relative_to(self.workspace.root):
            return PermissionPrompt(f"{tool.name} outside the workspace", _approval_text(str(target)))
        if tool.name in _WRITES and self.mode == "review":
            action = "Apply exact edits to file" if tool.name == "edit" else "Create or overwrite file"
            return PermissionPrompt(action, _approval_text(str(target)))
        return PermissionDecision("allow")

    def target(self, args: PathArgs, context: ToolExecutionContext) -> Path:
        approved = self._targets.get(context)
        if approved is None:
            raise ValueError("Path was not authorized")
        target, identity, write = approved
        if self.workspace.resolve(args.path) != target:
            raise ValueError("Path changed after authorization. Retry the tool call.")
        try:
            info = target.lstat()
        except FileNotFoundError:
            info = None
        if _identity(info, write=write) != identity:
            raise ValueError("Target changed after authorization. Re-read it before retrying.")
        return target
