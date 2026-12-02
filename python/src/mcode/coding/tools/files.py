"""有界文本读取与原子文件修改。"""

import asyncio
import codecs
import os
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path

from mcode.core.cancellation import RunCancelled
from mcode.core.tools.catalog import ToolExecutionContext, ToolResult

from ..permissions import CodingPolicy
from ..workspace import open_regular
from .inputs import FILE_BYTES, TEXT_BYTES, EditArgs, ReadArgs, WriteArgs

_READ_SCAN_BYTES = 16 * 1024 * 1024


def _text(data: bytes, *, complete: bool = True, allow_bom: bool = True) -> str:
    if b"\0" in data:
        raise ValueError("Expected UTF-8 text; found binary data")
    encoding = "utf-8-sig" if allow_bom else "utf-8"
    return codecs.getincrementaldecoder(encoding)().decode(data, final=complete)


def read_file(args: ReadArgs, context: ToolExecutionContext, policy: CodingPolicy) -> ToolResult:
    try:
        path = policy.target(args, context)
        with open_regular(path) as file:
            scanned = 0
            line = 1
            while line < args.offset:
                if context.cancellation_token.is_cancelled():
                    raise RunCancelled()
                chunk = file.readline(8192)
                if not chunk:
                    raise ValueError(f"Line offset {args.offset} is beyond the end of the file")
                scanned += len(chunk)
                if scanned > _READ_SCAN_BYTES:
                    raise ValueError("Requested offset exceeds the 16 MiB scan limit")
                if b"\0" in chunk:
                    raise ValueError("Expected UTF-8 text; found binary data")
                if chunk.endswith(b"\n"):
                    line += 1

            parts = []
            remaining = TEXT_BYTES
            partial = False
            for _ in range(args.limit):
                chunk = file.readline(remaining + 1)
                if not chunk:
                    break
                if len(chunk) > remaining:
                    if parts:
                        break  # Leave this line for a fresh page with its full byte budget.
                    parts.append(chunk[:remaining])
                    partial = True
                    break
                parts.append(chunk)
                remaining -= len(chunk)
            else:
                chunk = file.read(1)
        if not parts:
            if args.offset > 1:
                raise ValueError(f"Line offset {args.offset} is beyond the end of the file")
            return ToolResult(f"{path}\n[empty file]")
        last = args.offset + len(parts) - 1
        if partial:
            note = f" [line {last} partially shown; remaining bytes on that line omitted; next offset {last + 1} if present]"
        elif chunk:
            note = f" [more lines; next offset {last + 1}]"
        else:
            note = ""
        content = _text(b"".join(parts), complete=not partial, allow_bom=args.offset == 1)
        return ToolResult(f"{path} (lines {args.offset}–{last}){note}\n{content}")
    except (OSError, RuntimeError, ValueError) as error:
        return ToolResult(f"Read failed: {error}", True, "read_failed")


def _snapshot(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular file: {path}")
    return info


def _signature(info: os.stat_result | None) -> tuple[int, ...] | None:
    if info is None:
        return None
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _encode(text: str) -> bytes:
    if "\0" in text:
        raise ValueError("File content must be UTF-8 text without NUL characters")
    data = text.encode("utf-8")
    if len(data) > FILE_BYTES:
        raise ValueError("File content exceeds the 1 MiB limit")
    return data


def _plan_edit(path: Path, args: EditArgs) -> tuple[os.stat_result, bytes | None, str]:
    with open_regular(path) as file:
        before = os.fstat(file.fileno())
        data = file.read(FILE_BYTES + 1)
    if len(data) > FILE_BYTES:
        raise ValueError("File exceeds the 1 MiB edit limit")
    original = _text(data)
    newline = "\r\n" if "\r\n" in original else "\n"
    normalized = original.replace("\r\n", "\n")
    if "\r" in normalized or (newline == "\r\n" and "\n" in original.replace("\r\n", "")):
        raise ValueError("Mixed or unsupported newline style")

    spans = []
    size = len(normalized)
    for index, edit in enumerate(args.edits, 1):
        old = edit.old_text.replace("\r\n", "\n")
        new = edit.new_text.replace("\r\n", "\n")
        if "\r" in new or "\r" in old:
            raise ValueError(f"Edit {index} contains unsupported line endings")
        start = normalized.find(old)
        if start < 0 or normalized.find(old, start + 1) >= 0:
            reason = "not found" if start < 0 else "matched more than once"
            raise ValueError(f"Edit {index} {reason}. Re-read {path} and supply unique old_text.")
        spans.append((start, start + len(old), new))
        size += len(new) - len(old)
    if size > FILE_BYTES:
        raise ValueError("Edited content exceeds the 1 MiB limit")
    spans.sort()
    parts = []
    end = 0
    for start, stop, new in spans:
        if start < end:
            raise ValueError("Edits overlap. Re-read the file and supply non-overlapping replacements.")
        parts.extend((normalized[end:start], new))
        end = stop
    updated = "".join((*parts, normalized[end:])).replace("\n", newline)
    if data.startswith(codecs.BOM_UTF8):
        updated = "\ufeff" + updated
    encoded = _encode(updated)
    if encoded == data:
        return before, None, "File already contains the requested content"
    locations = []
    line = 1
    previous = 0
    for start, stop, new in spans:
        line += normalized.count("\n", previous, start)
        locations.append(f"line {line}: {stop - start} → {len(new)} characters")
        previous = start
    return before, encoded, f"Applied {len(spans)} replacement(s) ({'; '.join(locations)})"


def _discard(temporary: Path | None, created: list[Path]) -> None:
    try:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    finally:
        for directory in reversed(created):
            try:
                directory.rmdir()
            except OSError:
                pass  # Leave directories that another writer has populated.


def _stage(
    path: Path, data: bytes, before: os.stat_result | None, check_target: Callable[[], Path],
) -> tuple[Path, list[Path]]:
    created = []
    temporary = None
    try:
        check_target()
        parents = []
        parent = path.parent
        while not parent.exists():
            parents.append(parent)
            parent = parent.parent
        for directory in reversed(parents):
            try:
                directory.mkdir()
            except FileExistsError:
                if not directory.is_dir():
                    raise
            else:
                created.append(directory)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
            if before is not None:
                os.fchmod(file.fileno(), stat.S_IMODE(before.st_mode) & 0o777)
        return temporary, created
    except BaseException:
        _discard(temporary, created)
        raise


async def _commit(
    path: Path, data: bytes, before: os.stat_result | None,
    check_target: Callable[[], Path], context: ToolExecutionContext,
) -> None:
    if context.cancellation_token.is_cancelled():
        raise RunCancelled()
    stage = asyncio.create_task(asyncio.to_thread(_stage, path, data, before, check_target))
    try:
        temporary, created = await asyncio.shield(stage)
    except asyncio.CancelledError:
        # The thread owns temporary files and directories until staging finishes.
        while not stage.done():
            try:
                await asyncio.shield(stage)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not stage.cancelled() and stage.exception() is None:
            _discard(*stage.result())
        raise
    try:
        if check_target() != path or _signature(_snapshot(path)) != _signature(before):
            raise ValueError("File changed during the operation. Re-read it before retrying.")
        if context.cancellation_token.is_cancelled():
            raise RunCancelled()
        # No await between the final checks, the replacement and the successful result.
        os.replace(temporary, path)
    except BaseException:
        _discard(temporary, created)
        raise


async def change_file(args: WriteArgs | EditArgs, context: ToolExecutionContext, policy: CodingPolicy) -> ToolResult:
    def target() -> Path:
        return policy.target(args, context)

    try:
        path = target()
        if isinstance(args, EditArgs):
            before, data, summary = await asyncio.to_thread(_plan_edit, path, args)
            if data is None:
                if _signature(_snapshot(target())) != _signature(before):
                    raise ValueError("File changed during the operation. Re-read it before retrying.")
                return ToolResult(f"{summary}: {path}")
        else:
            before, data = _snapshot(path), _encode(args.content)
            summary = "Created" if before is None else "Overwrote"
        await _commit(path, data, before, target, context)
        return ToolResult(f"{summary}: {path} ({len(data)} bytes)")
    except (OSError, RuntimeError, ValueError) as error:
        return ToolResult(f"File change failed: {error}", True, "file_change_failed")
