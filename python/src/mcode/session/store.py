"""使用规范格式的 UUID 查找并打开会话日志。"""

from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from .errors import (
    SessionCorruptionError, SessionNotFoundError, SessionPersistenceError, SessionSchemaVersionError,
)
from .jsonl import JsonlSessionStorage, sync_directory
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
        self.root = Path(root) if root is not None else Path.home() / ".mcode" / "sessions"
        self._managed_root = root is None

    def _path(self, session_id: str) -> Path:
        if not _canonical_uuid(session_id):
            raise SessionNotFoundError("Invalid session ID")
        return self.root / (session_id + ".jsonl")

    def task_path(self, session_id: str) -> Path:
        return self._path(session_id).with_suffix(".tasks.json")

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
        if not path.is_file():
            raise SessionNotFoundError("Session does not exist")
        storage = JsonlSessionStorage(path, writer=not read_only, managed_root=self._managed_root)
        try:
            raw, tail = await storage.read_with_tail()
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
        sessions = []
        for path in self.root.glob("*.jsonl"):
            try:
                session = await self.open(path.stem, read_only=True)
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
            path.unlink()
            self.task_path(session_id).unlink(missing_ok=True)
            sync_directory(self.root)
        except FileNotFoundError as error:
            raise SessionNotFoundError("Session does not exist") from error
        except OSError as error:
            raise SessionPersistenceError("Could not delete the session log") from error
        finally:
            await storage.close()
