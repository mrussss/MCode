"""终端和其他宿主共用的 Coding Runtime 装配入口。"""

import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path

from mcode.core.tools.catalog import ToolRegistry, ToolSpec

from .background import BackgroundRunner
from .permissions import CodingPolicy
from .prompt import coding_prompt
from .skills import SkillManager
from .tools.bash import background_kill, background_status, run_bash
from .tools.files import change_file, read_file
from .tools.inputs import (
    BACKGROUND_WAIT_SECONDS,
    BASH_CLEANUP_SECONDS,
    BASH_MAX_SECONDS,
    BackgroundJobArgs,
    BackgroundStatusArgs,
    BashArgs,
    EditArgs,
    ListArgs,
    ReadArgs,
    SearchArgs,
    WriteArgs,
)
from .tools.logs import ProcessLogs
from .tools.search import SEARCH_TIMEOUT, list_directory, search_files
from .workspace import Workspace

logger = logging.getLogger(__name__)


class CodingAgent:
    def __init__(
        self,
        workspace: Workspace,
        mode: str = "review",
        *,
        tools: ToolRegistry | None = None,
        user_skills: Path | None = None,
        extra_instructions: str = "",
        session_directory: Callable[[], Path | None] | None = None,
    ) -> None:
        self.workspace = workspace
        self.policy = CodingPolicy(workspace, mode)
        self._logs = ProcessLogs(session_directory)
        self.background = BackgroundRunner(self._logs)
        self.skills = SkillManager(
            user_skills if user_skills is not None else Path.home() / ".agents" / "skills",
            workspace.root / ".agents" / "skills",
        )
        self.discover_skills()
        self.extra_instructions = extra_instructions
        self.tools = tools if tools is not None else ToolRegistry()
        if tools is None:
            self._register_tools()

    def discover_skills(self) -> None:
        self.skills.discover()
        for diagnostic in self.skills.diagnostics:
            logger.warning("Skill discovery: %s", diagnostic)

    def _register_tools(self) -> None:
        for tool in (
            ToolSpec(
                "read",
                "Read a page of a UTF-8 text file.",
                ReadArgs,
                partial(read_file, policy=self.policy),
                timeout_s=10,
                parallel_safe=True,
            ),
            ToolSpec(
                "write",
                "Create or replace a complete UTF-8 file.",
                WriteArgs,
                partial(change_file, policy=self.policy),
                timeout_s=15,
            ),
            ToolSpec(
                "edit",
                "Apply exact non-overlapping replacements to a text file.",
                EditArgs,
                partial(change_file, policy=self.policy),
                timeout_s=15,
            ),
            ToolSpec(
                "ls",
                "List a directory's direct children.",
                ListArgs,
                partial(list_directory, policy=self.policy),
                timeout_s=SEARCH_TIMEOUT,
                parallel_safe=True,
            ),
            ToolSpec(
                "search",
                "Search text in a file or directory.",
                SearchArgs,
                partial(search_files, policy=self.policy),
                timeout_s=SEARCH_TIMEOUT,
                parallel_safe=True,
            ),
            ToolSpec(
                "bash",
                "Run Bash in the workspace. Set run_in_background for a long-running process and "
                "save the job ID for background_status or background_kill. Keep children in Bash's process group "
                "and wait for them if using & internally. Timeout applies to foreground only.",
                BashArgs,
                partial(run_bash, workspace=self.workspace, background=self.background, logs=self._logs),
                timeout_s=BASH_MAX_SECONDS + BASH_CLEANUP_SECONDS,
            ),
            ToolSpec(
                "background_status",
                "Get job status, exit code and recent stdout and stderr by job ID.",
                BackgroundStatusArgs,
                partial(background_status, background=self.background),
                timeout_s=BACKGROUND_WAIT_SECONDS + 2,
                parallel_safe=True,
            ),
            ToolSpec(
                "background_kill",
                "Stop a background job belonging to the current workspace by job ID.",
                BackgroundJobArgs,
                partial(background_kill, background=self.background),
            ),
        ):
            self.tools.register(tool)

    def system_prompt(self, tools: ToolRegistry) -> str:
        return coding_prompt(self.workspace, tools, self.skills, self.extra_instructions)

    async def close(self) -> None:
        try:
            await self.background.close()
        finally:
            await self._logs.close()
