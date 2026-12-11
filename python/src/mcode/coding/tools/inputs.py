"""编码工具的输入和资源上限。"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

TEXT_BYTES = 44 * 1024
FILE_BYTES = 1024 * 1024
BASH_SECONDS = 120
BASH_MAX_SECONDS = 600
BASH_CLEANUP_SECONDS = 15
BACKGROUND_START_SECONDS = 12
BACKGROUND_WAIT_SECONDS = 20

type PathInput = Annotated[str, StringConstraints(min_length=1, max_length=4096, pattern=r"^[^\x00]+$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PathArgs(Input):
    path: PathInput


class ReadArgs(PathArgs):
    offset: int = Field(1, ge=1, le=1_000_000)
    limit: int = Field(2000, ge=1, le=2000)


class WriteArgs(PathArgs):
    content: str = Field(max_length=FILE_BYTES)


class Replacement(Input):
    old_text: str = Field(min_length=1, max_length=FILE_BYTES)
    new_text: str = Field(max_length=FILE_BYTES)


class EditArgs(PathArgs):
    edits: list[Replacement] = Field(min_length=1, max_length=64)


class ListArgs(PathArgs):
    path: PathInput = "."
    limit: int = Field(200, ge=1, le=2000)


class SearchArgs(PathArgs):
    path: PathInput = "."
    pattern: str = Field(min_length=1, max_length=1024, pattern=r"^[^\x00\r\n]+$")
    glob: str | None = Field(None, min_length=1, max_length=512, pattern=r"^[^!\x00][^\x00]*$")
    limit: int = Field(100, ge=1, le=2000)
    regex: bool = False


class BashArgs(Input):
    command: str = Field(min_length=1, max_length=8192, pattern=r"^[^\x00]+$")
    timeout: int = Field(BASH_SECONDS, ge=1, le=BASH_MAX_SECONDS, description="Foreground run time limit in seconds.")
    run_in_background: bool = Field(
        False, description="Return a managed job ID and keep Bash running in its process group."
    )


class BackgroundJobArgs(Input):
    job_id: str = Field(pattern=r"^bg_[0-9a-f]{32}$")


class BackgroundStatusArgs(BackgroundJobArgs):
    wait_seconds: int = Field(
        0,
        ge=0,
        le=BACKGROUND_WAIT_SECONDS,
        description="Wait up to this many seconds for the job to finish.",
    )
