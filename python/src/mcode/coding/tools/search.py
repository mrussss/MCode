"""有界目录浏览和文本搜索。"""

import asyncio
import fnmatch
import heapq
import os
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path
from time import monotonic

from mcode.core.cancellation import RunCancelled
from mcode.core.tools.catalog import ToolExecutionContext, ToolResult

from ..permissions import CodingPolicy
from ..workspace import open_regular
from .inputs import TEXT_BYTES, ListArgs, SearchArgs
from .process import foreground

_IGNORED = (".git", "node_modules", ".venv", "__pycache__")
_SEARCH_SECONDS = 15
SEARCH_TIMEOUT = _SEARCH_SECONDS + 1
_MAX_FILE_BYTES = 16 * 1024 * 1024
_LINE_BYTES = 8192


def list_directory(args: ListArgs, context: ToolExecutionContext, policy: CodingPolicy) -> ToolResult:
    try:
        path = policy.target(args, context)
        deadline = monotonic() + _SEARCH_SECONDS

        def entries(directory: Iterator[os.DirEntry]) -> Iterator[tuple[str, str]]:
            for entry in directory:
                if context.cancellation_token.is_cancelled():
                    raise RunCancelled()
                if monotonic() >= deadline:
                    raise TimeoutError("Directory listing exceeded its time limit")
                if entry.is_symlink():
                    kind = "link"
                elif entry.is_dir(follow_symlinks=False):
                    kind = "dir"
                elif entry.is_file(follow_symlinks=False):
                    kind = "file"
                else:
                    kind = "special"
                yield entry.name, kind

        with os.scandir(path) as directory:
            smallest = heapq.nsmallest(args.limit + 1, entries(directory))
        results = _Matches(args.limit)
        for name, kind in smallest:
            if not results.add(f"{kind} {name!r}"):
                break
        return results.finish(f"Directory: {path}", "[empty directory]")
    except (OSError, RuntimeError, ValueError) as error:
        return ToolResult(f"List failed: {error}", True, "list_failed")


class _Matches:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.lines: list[str] = []
        self.remaining = TEXT_BYTES
        self.truncated = False

    def add(self, line: str) -> bool:
        size = len(line.encode("utf-8", errors="replace")) + 1
        if len(self.lines) >= self.limit or self.remaining < size:
            self.truncated = True
            return False
        self.lines.append(line)
        self.remaining -= size
        return True

    def finish(self, label: str, empty: str = "No matches.", *, note: str = "") -> ToolResult:
        suffix = note or ("[results truncated]" if self.truncated else "")
        return ToolResult("\n".join(filter(None, (label, "\n".join(self.lines) or empty, suffix))))


def _matches_glob(path: Path, glob: str) -> bool:
    return fnmatch.fnmatchcase(str(path) if "/" in glob else path.name, glob)


async def _rg(
    executable: str,
    path: Path,
    args: SearchArgs,
    context: ToolExecutionContext,
) -> ToolResult:
    argv = [
        executable,
        "--no-config",
        "--color=never",
        "--line-number",
        "--with-filename",
        "--no-heading",
        "--max-columns=1024",
        "--max-columns-preview",
        "--max-filesize=16M",
        "--threads=2",
    ]
    if not args.regex:
        argv.append("--fixed-strings")
    if args.glob and path.is_dir():
        argv.extend(("--glob", args.glob))
    for name in _IGNORED:
        argv.extend(("--glob", f"!{name}"))
    directory = path.is_dir()
    argv.extend(("--", args.pattern, "." if directory else path.name))
    results = _Matches(args.limit)
    label = f"Search: {path} (files up to 16 MiB)"
    binary_diagnostic = os.fsencode(path.name) + b": binary file matches (found "
    async with foreground(argv, str(path if directory else path.parent), context) as process:

        async def errors() -> str:
            tail = bytearray()
            while chunk := await process.stderr.read(8192):
                tail.extend(chunk)
                del tail[:-2048]
            return tail.decode("utf-8", errors="replace").strip()

        async with asyncio.TaskGroup() as group:
            stderr = group.create_task(errors())
            try:
                while raw := await process.stdout.readline():
                    if not directory and raw.startswith(binary_diagnostic):
                        continue
                    if not results.add(raw.rstrip(b"\n").decode("utf-8", errors="replace")):
                        stderr.cancel()
                        break
            except ValueError:
                stderr.cancel()
                results.truncated = True
        if results.truncated:
            return results.finish(label, "No complete matches returned.")
        code = await process.wait()
        detail = stderr.result()
        if code not in (0, 1):
            detail = detail or f"ripgrep exited with code {code}"
            partial = "\n".join(results.lines)
            return ToolResult(f"Search failed: {detail}\n{partial}", True, "search_failed")
    return results.finish(label, note=f"[ripgrep: {detail}]" if detail else "")


def _literal_search(path: Path, args: SearchArgs, context: ToolExecutionContext) -> ToolResult:
    if args.regex:
        return ToolResult("Regular expression search requires ripgrep (rg)", True, "regex_unavailable")

    deadline = monotonic() + _SEARCH_SECONDS
    entries_left = 20_000
    bytes_left = 32 * 1024 * 1024
    skipped = 0
    skipped_lines = 0
    results = _Matches(args.limit)
    pattern = args.pattern.encode("utf-8")

    def check() -> None:
        if context.cancellation_token.is_cancelled():
            raise RunCancelled()
        if monotonic() >= deadline or entries_left <= 0 or bytes_left <= 0:
            raise TimeoutError("Fallback search reached its time, entry or byte limit")

    def files(directory: Path, depth: int) -> Iterator[Path]:
        nonlocal entries_left, skipped
        if depth >= 64:
            skipped += 1
            return
        try:
            with os.scandir(directory) as children:
                for entry in children:
                    check()
                    entries_left -= 1
                    if entry.name.startswith(".") or entry.name in _IGNORED:
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        yield from files(Path(entry.path), depth + 1)
                    elif entry.is_file(follow_symlinks=False):
                        yield Path(entry.path)
        except TimeoutError:
            raise
        except OSError:
            skipped += 1

    def scan(candidate: Path, relative: Path) -> list[str]:
        nonlocal bytes_left, skipped_lines
        found = []
        remaining = TEXT_BYTES
        with open_regular(candidate) as file:
            if os.fstat(file.fileno()).st_size > _MAX_FILE_BYTES:
                raise ValueError("File exceeds the search size limit")
            line_no = 1
            continuation = False
            while raw := file.readline(_LINE_BYTES):
                check()
                bytes_left -= len(raw)
                if b"\0" in raw:
                    return []
                # 跳过超长行，继续检查文件是否含二进制内容。
                if not continuation and (raw.endswith(b"\n") or len(raw) < _LINE_BYTES):
                    if pattern in raw:
                        try:
                            line = raw.rstrip(b"\r\n").decode("utf-8")
                        except UnicodeError:
                            return []
                        match = f"{relative}:{line_no}:{line}"
                        if len(found) <= args.limit and remaining > 0:
                            found.append(match)
                            remaining -= len(match.encode("utf-8", errors="replace")) + 1
                oversized = len(raw) == _LINE_BYTES and not raw.endswith(b"\n")
                if oversized and not continuation:
                    skipped_lines += 1
                continuation = oversized
                if raw.endswith(b"\n"):
                    line_no += 1
        return found

    directory = path.is_dir()
    label = f"Search: {path} (standard library fallback)"
    notes = []
    try:
        for candidate in files(path, 0) if directory else (path,):
            check()
            relative = candidate.relative_to(path) if directory else Path(path.name)
            if args.glob and not _matches_glob(relative, args.glob):
                continue
            try:
                for match in scan(candidate, relative):
                    if not results.add(match):
                        break
            except ValueError, FileNotFoundError, PermissionError:
                skipped += 1
            if results.truncated:
                break
    except TimeoutError as error:
        notes.append(f"partial results: {error}")
    if skipped:
        notes.append(f"skipped {skipped} unreadable or out-of-range paths")
    if skipped_lines:
        notes.append(f"skipped {skipped_lines} lines exceeding the fallback line size")
    if results.truncated:
        notes.append("results truncated")
    return results.finish(
        label, "No matches found in the searched data.", note=f"[{'; '.join(notes)}]" if notes else ""
    )


async def search_files(args: SearchArgs, context: ToolExecutionContext, policy: CodingPolicy) -> ToolResult:
    try:
        path = policy.target(args, context)
        info = path.stat()
        if stat.S_ISREG(info.st_mode):
            if info.st_size > _MAX_FILE_BYTES:
                raise ValueError("File exceeds the 16 MiB search limit")
            if args.glob and not _matches_glob(Path(path.name), args.glob):
                return ToolResult(f"Search: {path}\nNo matches for the file glob.")
        elif not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Expected a regular file or directory: {path}")
        executable = shutil.which("rg")
        if executable is None:
            return await asyncio.to_thread(_literal_search, path, args, context)
        return await _rg(executable, path, args, context)
    except (OSError, RuntimeError, ValueError) as error:
        return ToolResult(f"Search failed: {error}", True, "search_failed")
