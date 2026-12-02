"""Append-only JSONL with an exclusive writer lease and tail quarantine."""

import asyncio
import json
import os
from pathlib import Path

from filelock import FileLock, Timeout

from .errors import SessionBusyError, SessionCorruptionError, SessionNotFoundError, SessionPersistenceError
from .models import TailRecovered, new_id

type DamagedTail = tuple[int, bytes, str]


def sync_directory(path: Path) -> None:
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class JsonlSessionStorage:
    def __init__(self, path: Path, *, writer: bool = False) -> None:
        self.path = path
        self._guard = asyncio.Lock()
        self._lease = None
        self._closed = False
        self._poisoned = False
        if writer:
            lock_dir = path.parent / "locks"
            try:
                lock_dir.mkdir(parents=True, exist_ok=True)
                self._lease = FileLock(str(lock_dir / (path.stem + ".lock")))
                self._lease.acquire(timeout=0)
            except Timeout as error:
                raise SessionBusyError("Session already has a writer") from error
            except OSError as error:
                raise SessionPersistenceError("Could not acquire the session writer lock") from error

    @staticmethod
    def _encode(record: dict) -> bytes:
        return (json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()

    def create(self, record: dict) -> None:
        try:
            with self.path.open("xb") as file:
                file.write(self._encode(record))
                file.flush()
                os.fsync(file.fileno())
            sync_directory(self.path.parent)
        except (OSError, TypeError, ValueError) as error:
            raise SessionPersistenceError("Could not create the session log") from error

    async def append(self, record: dict) -> None:
        await self.append_batch([record])

    async def append_batch(self, records: list[dict]) -> None:
        if not records:
            return
        async with self._guard:
            self._ensure_open()
            if self._lease is None:
                raise SessionPersistenceError("Session was opened read-only")
            try:
                data = b"".join(map(self._encode, records))
                with self.path.open("r+b") as file:
                    start = file.seek(0, os.SEEK_END)
                    try:
                        file.write(data)
                        file.flush()
                        os.fsync(file.fileno())
                    except OSError:
                        try:
                            file.truncate(start)
                            file.flush()
                            os.fsync(file.fileno())
                        except OSError:
                            self._poisoned = True
                        raise
            except (OSError, TypeError, ValueError) as error:
                raise SessionPersistenceError("Could not persist the session log") from error

    def _ensure_open(self) -> None:
        if self._closed or self._poisoned:
            raise SessionPersistenceError("Session storage must be reopened")

    def _read(self) -> tuple[list[dict], DamagedTail | None]:
        with self.path.open("rb") as file:
            # A read-only client takes a snapshot of the prefix visible at open.
            data = file.read(os.fstat(file.fileno()).st_size)
        records = []
        offset = 0
        lines = data.splitlines(keepends=True)
        for index, line in enumerate(lines):
            reason = "Incomplete final line"
            if line.endswith(b"\n"):
                try:
                    record = json.loads(line)
                    if not isinstance(record, dict):
                        raise ValueError("Record must be an object")
                    records.append(record)
                    offset += len(line)
                    continue
                except (ValueError, UnicodeError):
                    reason = "Invalid JSON record"
            if index != len(lines) - 1 or not records:
                raise SessionCorruptionError(f"{reason} at byte {offset}")
            return records, (offset, line, reason)
        if not records:
            raise SessionCorruptionError("Session log has no header")
        return records, None

    async def read_all(self) -> list[dict]:
        records, _ = await self.read_with_tail()
        return records

    async def read_with_tail(self) -> tuple[list[dict], DamagedTail | None]:
        async with self._guard:
            self._ensure_open()
            try:
                return self._read()
            except FileNotFoundError as error:
                raise SessionNotFoundError("Session does not exist") from error
            except OSError as error:
                raise SessionPersistenceError("Could not read the session log") from error

    async def recover_tail(self, session_id: str, tail: DamagedTail) -> TailRecovered:
        """Isolate the suffix found by the writable open after its replay validates."""
        async with self._guard:
            self._ensure_open()
            if self._lease is None:
                raise SessionPersistenceError("Session was opened read-only")
            try:
                offset, data, reason = tail
                quarantine = self.path.with_suffix(f".{new_id()}.corrupt")
                marker = TailRecovered(
                    session_id=session_id, reason=reason, offset=offset, quarantine=quarantine.name,
                )
                with self.path.open("r+b") as file:
                    file.seek(offset)
                    if file.read() != data:
                        raise SessionCorruptionError("Session log changed during tail recovery")
                    with quarantine.open("xb") as backup:
                        backup.write(data)
                        backup.flush()
                        os.fsync(backup.fileno())
                    sync_directory(self.path.parent)
                    file.seek(offset)
                    file.write(self._encode(marker.model_dump(mode="json")))
                    file.truncate()
                    file.flush()
                    os.fsync(file.fileno())
                return marker
            except OSError as error:
                self._poisoned = True
                raise SessionPersistenceError("Could not quarantine the damaged log tail") from error

    async def close(self) -> None:
        async with self._guard:
            if not self._closed:
                self._closed = True
                if self._lease is not None:
                    self._lease.release()
