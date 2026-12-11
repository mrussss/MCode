"""使用规范格式的 UUID 查找并打开会话日志。"""

import os
import shutil
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from .errors import (
    SessionCorruptionError,
    SessionNotFoundError,
    SessionPersistenceError,
    SessionSchemaVersionError,
)
from .jsonl import JsonlSessionStorage, private_directory, secure_existing_file, sync_directory
from .manager import Session
from .models import RECORD, SessionCreated, SessionInfo, SessionRecord, new_id
from .recovery import interrupted_run
from .tree import SessionTree


def _canonical_uuid(value: object) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def decode_records(records: list[dict]) -> list[SessionRecord]:
    decoded = []
    for index, raw in enumerate(records, 1):
        version = raw.get("schema_version")
        if type(version) is not int or version != 1:
            raise SessionSchemaVersionError(f"Unsupported session schema at record {index}")
        identity = ["record_id", "session_id"]
        if raw.get("record_type") in ("MessageEntry", "CompactionEntry"):
            identity.append("entry_id")
        if "branch_id" in raw:
            identity.append("branch_id")
        if "timestamp" not in raw or not all(_canonical_uuid(raw.get(field)) for field in identity):
            raise SessionCorruptionError(f"Invalid identity fields at record {index}")
        try:
            decoded.append(RECORD.validate_python(raw))
        except ValidationError as error:
            raise SessionCorruptionError(f"Invalid session record {index}") from error
    return decoded


class SessionStore:
    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root).absolute() if root is not None else Path.home() / ".mcode" / "sessions"
        self._managed_root = root is None

    def _path(self, session_id: str) -> Path:
        if not _canonical_uuid(session_id):
            raise SessionNotFoundError("Invalid session ID")
        return self.root / (session_id + ".jsonl")

    def task_path(self, session_id: str) -> Path:
        return self._path(session_id).with_suffix(".tasks.json")

    def tool_results_path(self, session_id: str) -> Path:
        return self._path(session_id).parent / "tool-results" / session_id

    def _secure_read_paths(self, session_id: str | None = None) -> None:
        if not self._managed_root or os.name != "posix":
            return
        try:
            private_directory(self.root, tighten=True, create=False)
            private_directory(self.root / "locks", tighten=True, create=False)
            for path in self.root.glob(f"{session_id or '*'}.*.corrupt"):
                owner, dot, backup_id = path.stem.partition(".")
                if dot and _canonical_uuid(owner) and _canonical_uuid(backup_id):
                    secure_existing_file(path)
        except OSError as error:
            raise SessionPersistenceError("Could not restrict permissions on managed session files") from error

    async def create(self, title: str | None = None) -> Session:
        session_id = new_id()
        storage = JsonlSessionStorage(self._path(session_id), writer=True, managed_root=self._managed_root)
        try:
            header = SessionCreated(session_id=session_id, title=title or "Untitled", branch_id=new_id())
            storage.create(header.model_dump(mode="json"))
            return Session(storage, SessionTree(session_id, [header]))
        except BaseException:
            await storage.close()
            raise

    async def open(self, session_id: str, *, read_only: bool = False) -> Session:
        path = self._path(session_id)
        if read_only:
            self._secure_read_paths(session_id)
        return await self._open(path, read_only)

    async def _open(self, path: Path, read_only: bool) -> Session:
        # 默认托管的只读路径直接用安全描述符检查类型，避免将异常文件静默视为不存在。
        if not (read_only and self._managed_root and os.name == "posix") and not path.is_file():
            raise SessionNotFoundError("Session does not exist")
        storage = JsonlSessionStorage(path, writer=not read_only, managed_root=self._managed_root)
        try:
            raw, tail = await storage.read_with_tail()
            session_id = path.stem
            tree = SessionTree(session_id, decode_records(raw))
            if not read_only:
                if tail is not None:
                    marker = await storage.recover_tail(session_id, tail)
                    tree.check(marker)
                    tree.apply(marker)
                interrupted = interrupted_run(tree)
                if interrupted:
                    await storage.append(interrupted.model_dump(mode="json"))
                    tree.apply(interrupted)
            return Session(storage, tree)
        except BaseException:
            await storage.close()
            raise

    async def list(self) -> list[SessionInfo]:
        self._secure_read_paths()
        sessions = []
        for path in self.root.glob("*.jsonl"):
            if not _canonical_uuid(path.stem):
                continue
            try:
                session = await self._open(path, read_only=True)
            except SessionNotFoundError:
                continue
            async with session:
                sessions.append(await session.get_info())
        return sorted(sessions, key=lambda info: info.updated_at, reverse=True)

    async def delete(self, session_id: str) -> None:
        path = self._path(session_id)
        if not path.is_file():
            raise SessionNotFoundError("Session does not exist")
        storage = JsonlSessionStorage(path, writer=True, managed_root=self._managed_root)
        try:
            # rmtree 不跟随末级链接，仍需防止共享的派生目录被链接到外部。
            if (self.root / "tool-results").is_symlink():
                raise SessionPersistenceError("Expected a real tool-results directory")
            path.unlink()
            self.task_path(session_id).unlink(missing_ok=True)
            derived = self.tool_results_path(session_id)
            if derived.is_symlink():
                derived.unlink()
            elif derived.exists():
                shutil.rmtree(derived)
            sync_directory(self.root)
        except FileNotFoundError as error:
            raise SessionNotFoundError("Session does not exist") from error
        except OSError as error:
            raise SessionPersistenceError("Could not delete the session log") from error
        finally:
            await storage.close()
