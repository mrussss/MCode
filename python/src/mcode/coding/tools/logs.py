"""持久化有界进程输出，日志路径受现有文件工具权限约束。"""

import asyncio
import os
import tempfile
from collections.abc import Callable
from pathlib import Path

from mcode.session.jsonl import private_directory, private_tool_directory

from .process import OutputCapture, _settle

_MAX_FILES = 128


class ProcessLogs:
    def __init__(self, session_directory: Callable[[], Path | None] | None = None) -> None:
        self._session_directory = session_directory
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self._lock = asyncio.Lock()

    async def save(self, capture: OutputCapture, *, persistent: bool = False) -> str | None:
        if not capture.truncated or not capture.raw:
            return None
        session = self._session_directory() if persistent and self._session_directory is not None else None
        try:
            async with self._lock:
                if session is None and self._temporary is None:
                    self._temporary = tempfile.TemporaryDirectory(prefix="mcode-process-")
                directory = (session / "process-logs") if session else Path(self._temporary.name)
                writing = asyncio.create_task(
                    asyncio.to_thread(self._write, directory.absolute(), session, bytes(capture.raw)),
                )
                try:
                    return await asyncio.shield(writing)
                except asyncio.CancelledError:
                    # 写入任务持有临时文件，清理目录前先等它退出。
                    await _settle(writing)
                    raise
        except OSError:
            return None

    @staticmethod
    def _write(directory: Path, session: Path | None, data: bytes) -> str | None:
        if session is not None:
            private_tool_directory(session)
            private_directory(directory, tighten=True)
        with os.scandir(directory) as files:
            if sum(entry.name.endswith(".log") or entry.name.startswith(".writing-") for entry in files) >= _MAX_FILES:
                return None
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".writing-", delete=False) as file:
            temporary = Path(file.name)
            try:
                file.write(data)
                file.close()
                path = directory / f"{temporary.name.removeprefix('.writing-')}.log"
                os.replace(temporary, path)
                return str(path)
            finally:
                temporary.unlink(missing_ok=True)

    async def close(self) -> None:
        async with self._lock:
            if self._temporary is not None:
                await asyncio.to_thread(self._temporary.cleanup)
                self._temporary = None
