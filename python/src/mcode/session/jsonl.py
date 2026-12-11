"""提供独占写入和损坏尾部隔离的追加式 JSONL 存储。"""

import asyncio
import json
import os
import stat
from pathlib import Path

from filelock import FileLock, Timeout

from .errors import SessionBusyError, SessionCorruptionError, SessionNotFoundError, SessionPersistenceError
from .models import TailRecovered, new_id

type DamagedTail = tuple[int, bytes, str]


def private_directory(path: Path, *, tighten: bool = False, create: bool = True) -> None:
    if create:
        try:
            path.mkdir(mode=0o700, parents=True)
            tighten = True
        except FileExistsError:
            if not path.is_dir():
                raise
    if tighten and os.name == "posix":
        try:
            info = path.lstat()
        except FileNotFoundError:
            if not create:
                return
            raise
        if not stat.S_ISDIR(info.st_mode):
            raise OSError("Expected a managed session directory")
        if stat.S_IMODE(info.st_mode) != 0o700:
            path.chmod(0o700, follow_symlinks=False)


def private_tool_directory(path: Path) -> None:
    """仅保护项目管理的 tool-results 及会话子目录，保留自定义会话根的权限。"""
    private_directory(path.parent, tighten=True)
    private_directory(path, tighten=True)


def _private_open(path: str, flags: int) -> int:
    fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), 0o600)
    try:
        if os.name == "posix":
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError("Expected a regular session file without hard links")
            if flags & os.O_CREAT:
                _tighten_file(fd, info)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _tighten_file(fd: int, info: os.stat_result) -> None:
    if stat.S_IMODE(info.st_mode) != 0o600:
        os.fchmod(fd, 0o600)


def secure_existing_file(path: Path) -> None:
    fd = _private_open(os.fspath(path), os.O_RDONLY)
    try:
        _tighten_file(fd, os.fstat(fd))
    finally:
        os.close(fd)


def sync_directory(path: Path) -> None:
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class JsonlSessionStorage:
    def __init__(self, path: Path, *, writer: bool = False, managed_root: bool = False) -> None:
        self.path = path
        self._guard = asyncio.Lock()
        self._lease = None
        self._closed = False
        self._poisoned = False
        self._managed_root = managed_root
        if writer:
            lock_dir = path.parent / "locks"
            try:
                private_directory(path.parent, tighten=managed_root)
                if lock_dir.is_symlink():
                    raise OSError("Expected a real session lock directory")
                private_directory(lock_dir, tighten=managed_root)
                lock_mode = {"mode": 0o600} if os.name == "posix" else {}
                self._lease = FileLock(str(lock_dir / (path.stem + ".lock")), **lock_mode)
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
            with open(self.path, "xb", opener=_private_open) as file:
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
                with open(self.path, "r+b", opener=_private_open) as file:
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
        with open(self.path, "rb", opener=_private_open) as file:
            info = os.fstat(file.fileno())
            if os.name == "posix" and (self._managed_root or self._lease is not None):
                _tighten_file(file.fileno(), info)
            # 只读客户端以打开时可见的文件内容为快照。
            data = file.read(info.st_size)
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
                except ValueError, UnicodeError:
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
        """可写打开时，先验证完整记录的回放，再隔离损坏的尾部。"""
        async with self._guard:
            self._ensure_open()
            if self._lease is None:
                raise SessionPersistenceError("Session was opened read-only")
            try:
                offset, data, reason = tail
                quarantine = self.path.with_suffix(f".{new_id()}.corrupt")
                marker = TailRecovered(
                    session_id=session_id,
                    reason=reason,
                    offset=offset,
                    quarantine=quarantine.name,
                )
                with open(self.path, "r+b", opener=_private_open) as file:
                    file.seek(offset)
                    if file.read() != data:
                        raise SessionCorruptionError("Session log changed during tail recovery")
                    with open(quarantine, "xb", opener=_private_open) as backup:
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
