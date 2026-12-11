"""供 Agent 显式调用的会话任务清单。"""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, TypeAdapter, field_validator, model_validator

from mcode.core.tools.catalog import ToolResult, ToolSpec
from mcode.session.jsonl import _private_open

type TaskStatus = Literal["pending", "in_progress", "completed"]


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    title: str
    description: str | None = None
    status: TaskStatus = "pending"

    @field_validator("title")
    @classmethod
    def nonempty_title(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Task title must not be empty")
        return value.strip()


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["create", "update", "list", "delete"]
    id: UUID | None = None
    title: str | None = None
    description: str | None = None
    status: TaskStatus | None = None

    @model_validator(mode="after")
    def validate_action(self) -> TaskInput:
        fields = self.model_fields_set - {"action"}
        changes = fields - {"id"}
        if self.title is not None:
            self.title = Task.nonempty_title(self.title)
        if ("title" in fields and self.title is None) or ("status" in fields and self.status is None):
            raise ValueError("Task title and status cannot be null")
        match self.action:
            case "create" if self.title is None or "id" in fields:
                raise ValueError("Create requires a title and generates an ID")
            case "list" if fields:
                raise ValueError("List does not take task fields")
            case "update" if self.id is None or not changes:
                raise ValueError("Update requires an ID and at least one changed field")
            case "delete" if self.id is None or changes:
                raise ValueError("Delete requires only a task ID")
        return self


_TASKS = TypeAdapter(list[Task])


class TaskStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> list[Task]:
        try:
            with open(self.path, "rb", opener=_private_open) as file:
                if os.name == "posix":
                    os.fchmod(file.fileno(), 0o600)
                data = file.read()
        except FileNotFoundError:
            return []
        tasks = _TASKS.validate_json(data)
        if len({task.id for task in tasks}) != len(tasks):
            raise ValueError("Duplicate task IDs")
        return tasks

    def _write(self, tasks: list[Task]) -> None:
        temp = None
        try:
            with NamedTemporaryFile(dir=self.path.parent, prefix=".tasks-", delete=False) as file:
                temp = Path(file.name)
                file.write(_TASKS.dump_json(tasks))
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, self.path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def apply(self, request: TaskInput) -> ToolResult:
        try:
            tasks = self._read()
        except OSError, ValueError:
            return ToolResult("The task list could not be read.", True, "task_read_error")
        if request.action == "list":
            return ToolResult(_TASKS.dump_json(tasks).decode())

        if request.action == "create":
            assert request.title is not None
            tasks.append(
                Task(
                    id=uuid4(),
                    title=request.title,
                    description=request.description,
                    status=request.status or "pending",
                )
            )
        else:
            index = next((index for index, task in enumerate(tasks) if task.id == request.id), None)
            if index is None:
                return ToolResult("Task does not exist.", True, "task_not_found")
            if request.action == "delete":
                tasks.pop(index)
            else:
                tasks[index] = tasks[index].model_copy(
                    update=request.model_dump(
                        exclude={"id", "action"},
                        exclude_unset=True,
                    )
                )
        try:
            self._write(tasks)
        except OSError:
            return ToolResult("The task list could not be saved.", True, "task_write_error")
        return ToolResult(_TASKS.dump_json(tasks).decode())


def task_tool(path: Path) -> ToolSpec[TaskInput]:
    store = TaskStore(path)

    async def handle(args: TaskInput, context) -> ToolResult:
        # 小型快照同步替换，写入与返回之间没有取消点。
        return store.apply(args)

    return ToolSpec(
        "todo",
        "Manage this session's checklist: create, update, list, or delete tasks. "
        "Use for multi-step work and update task status as it progresses.",
        TaskInput,
        handle,
    )
