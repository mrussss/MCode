"""组装单次编码运行的系统指令。"""

from mcode.core.tools.catalog import ToolRegistry

from .skills import SkillManager
from .workspace import Workspace, open_regular

_RULE_BYTES = 12 * 1024
_SKILL_BYTES = 8 * 1024

_TOOL_RULES = {
    "read": "Read text in pages and follow the reported line offsets.",
    "write": "Create a file or replace its complete contents deliberately.",
    "edit": "Use unique exact replacements for existing files. Read again after a conflict.",
    "ls": "List direct directory entries.",
    "search": "Search file contents with a literal pattern by default. Use regex only when needed.",
    "bash": "Run focused tests, builds or checks. Use run_in_background and keep the job ID for work that "
    "should continue after the tool returns. "
    "Avoid bare &, nohup, or disown as a substitute. Shell fan-out is fine when Bash waits for same-group children.",
    "background_status": "Query a saved job ID for exit code and output. Check the result before reporting success.",
    "background_kill": "Stop an unneeded background job by its saved job ID.",
    "todo": "Track task progress when the task list is available.",
}


def _project_rules(workspace: Workspace) -> str:
    path = workspace.root / "AGENTS.md"
    try:
        if workspace.root.resolve(strict=True) != workspace.root:
            return "Project AGENTS.md skipped because the workspace path changed."
        if path.is_symlink():
            return "Project AGENTS.md skipped because it is a symbolic link."
        with open_regular(path) as file:
            data = file.read(_RULE_BYTES + 1)
        if len(data) > _RULE_BYTES:
            return "Project AGENTS.md omitted because it exceeds 12 KiB. Read it in pages if needed."
        if b"\0" in data:
            raise ValueError("AGENTS.md must be text")
        rules = data.decode("utf-8-sig").strip()
    except FileNotFoundError:
        return ""
    except OSError, RuntimeError, ValueError:
        return "Project AGENTS.md could not be read as a regular UTF-8 text file."
    if not rules:
        return ""
    return "Project guidance from workspace AGENTS.md (subject to host instructions and tool permissions):\n" + rules


def coding_prompt(workspace: Workspace, tools: ToolRegistry, skills: SkillManager, extra: str = "") -> str:
    available = [
        f"- {tool.name}: {_TOOL_RULES.get(tool.name, tool.description)}" for tool in tools.list() if not tool.hidden
    ]
    instructions = (
        "You are MCode, a coding agent. Inspect the project and relevant files before changing them. "
        "Make the smallest necessary change and preserve uncommitted user work. "
        "Batch independent read-only calls when useful. "
        "Select verification appropriate to the change. Use actual check results to diagnose and fix failures. "
        "Report what ran and its result, and identify checks that you skipped and why. "
        "Tool permissions apply even if project guidance requests otherwise."
    )
    return "\n\n".join(
        filter(
            None,
            (
                instructions,
                f"Workspace: {workspace.root}",
                "Available tools:\n" + "\n".join(available) if available else "",
                _project_rules(workspace),
                skills.format_prompt(max_bytes=_SKILL_BYTES),
                f"Host instructions:\n{extra}" if extra else "",
            ),
        )
    )
