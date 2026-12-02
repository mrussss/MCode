"""Discover and open Session logs by canonical UUID."""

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


def decode_records(records: list[dict]) -> list[SessionRecord]:
    decoded = []
    for index, raw in enumerate(records, 1):
        version = raw.get("schema_version")
        if type(version) is not int or version != 1:
            raise SessionSchemaVersionError(f"Unsupported session schema at record {index}")
        required = {"record_id", "timestamp"}
        if raw.get("record_type") in ("MessageEntry", "CompactionEntry"):
            required.add("entry_id")
        if not required.issubset(raw):
            raise SessionCorruptionError(f"Missing identity fields at record {index}")
        try:
            decoded.append(RECORD.validate_python(raw))
        except ValidationError as error:
            raise SessionCorruptionError(f"Invalid session record {index}") from error
    return decoded


class SessionStore:
    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root) if root is not None else Path.home() / ".mcode" / "sessions"

    def _path(self, session_id: str) -> Path:
        try:
            canonical = str(UUID(session_id))
        except (ValueError, TypeError, AttributeError):
            raise SessionNotFoundError("Invalid session ID") from None
        if canonical != session_id:
            raise SessionNotFoundError("Invalid session ID")
        return self.root / (canonical + ".jsonl")

    async def create(self, title: str | None = None) -> Session:
        session_id = new_id()
        storage = JsonlSessionStorage(self._path(session_id), writer=True)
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
        storage = JsonlSessionStorage(path, writer=not read_only)
        try:
            tree = SessionTree(session_id, decode_records(await storage.read_all()))
            if not read_only:
                marker = await storage.recover_tail(session_id)
                if marker:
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
                sessions.append((await session.get_history()).info)
        return sorted(sessions, key=lambda info: info.updated_at, reverse=True)

    async def delete(self, session_id: str) -> None:
        path = self._path(session_id)
        if not path.is_file():
            raise SessionNotFoundError("Session does not exist")
        storage = JsonlSessionStorage(path, writer=True)
        try:
            path.unlink()
            sync_directory(self.root)
        except FileNotFoundError as error:
            raise SessionNotFoundError("Session does not exist") from error
        except OSError as error:
            raise SessionPersistenceError("Could not delete the session log") from error
        finally:
            await storage.close()
