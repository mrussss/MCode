"""编码工具和提示词共享的工作目录。"""

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO


@dataclass(frozen=True, slots=True, init=False)
class Workspace:
    root: Path

    def __init__(self, root: str | Path | None = None) -> None:
        try:
            path = Path.cwd() if root is None else Path(root).expanduser()
            path = path.resolve(strict=True)
            if not path.is_dir():
                raise NotADirectoryError(path)
        except (OSError, RuntimeError, ValueError) as error:
            raise ValueError(f"Invalid workspace directory: {root!s}") from error
        object.__setattr__(self, "root", path)

    def resolve(self, path: str | Path) -> Path:
        return (self.root / path).resolve()

    def contains(self, path: str | Path) -> bool:
        return self.resolve(path).is_relative_to(self.root)


@contextmanager
def open_regular(path: Path) -> Iterator[BinaryIO]:
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"Expected a regular file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError(f"Expected a regular file: {path}")
        yield file
