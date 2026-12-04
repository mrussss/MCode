"""Run bounded coding tools through Harbor's container execution API."""

import asyncio
import base64
import codecs
import fnmatch
import json
import posixpath
import re
import shlex
from uuid import uuid4

from harbor.environments.base import BaseEnvironment

from mcode.coding.tools.inputs import (
    BASH_SECONDS, FILE_BYTES, TEXT_BYTES, BackgroundJobArgs, BashArgs, EditArgs, ListArgs, ReadArgs, SearchArgs, WriteArgs,
)
from mcode.core.tools.catalog import ToolRegistry, ToolResult, ToolSpec

from . import container_files as files
from .background import HarborBackgroundRunner

_BASH_OUTPUT = 7 * 1024
_SHARD_BYTES = 24 * 1024  # Exec uses argv, where a single argument cannot hold a 1 MiB payload.
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-Z\\-_])")


def _bounded(text: str, limit: int = TEXT_BYTES) -> str:
    raw = text.encode()
    footer = b"\n[output truncated]"
    if len(raw) > limit:
        return raw[:limit - len(footer)].decode(errors="ignore") + footer.decode()
    return text


def _plan_edit(raw: bytes, args: EditArgs) -> bytes:
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    normalized = text.replace("\r\n", "\n")
    if "\0" in text or "\r" in normalized or (newline == "\r\n" and "\n" in text.replace("\r\n", "")):
        raise ValueError("File is binary or has mixed or unsupported line endings")
    edits = []
    size = len(raw)
    for index, edit in enumerate(args.edits, 1):
        old = edit.old_text.replace("\r\n", "\n")
        new = edit.new_text.replace("\r\n", "\n")
        if "\r" in old or "\r" in new or "\0" in old or "\0" in new:
            raise ValueError(f"Edit {index} contains unsupported text")
        start = normalized.find(old)
        if start < 0 or normalized.find(old, start + 1) >= 0:
            raise ValueError(f"Edit {index} must match exactly once in the original file")
        edits.append((start, start + len(old), new))
        size += len(new.replace("\n", newline).encode()) - len(old.replace("\n", newline).encode())
    if size > FILE_BYTES:
        raise ValueError("Edited content exceeds 1 MiB")
    parts = []
    end = 0
    for start, stop, new in sorted(edits):
        if start < end:
            raise ValueError("Edits overlap in the original file")
        parts.extend((normalized[end:start], new))
        end = stop
    updated = "".join((*parts, normalized[end:])).replace("\n", newline).encode()
    if raw.startswith(codecs.BOM_UTF8):
        updated = codecs.BOM_UTF8 + updated
    return updated


class HarborToolRegistry(ToolRegistry):
    def __init__(self, environment: BaseEnvironment, cwd: str) -> None:
        super().__init__()
        self.environment = environment
        self.cwd = cwd
        self.background = HarborBackgroundRunner(environment, cwd)
        for name, description, model, handler in (
            ("read", "Read a page of a UTF-8 container file.", ReadArgs, self._read),
            ("write", "Atomically write a UTF-8 file in the container.", WriteArgs, self._write),
            ("edit", "Apply exact non-overlapping replacements to a container file.", EditArgs, self._edit),
            ("ls", "List the container directory's direct children.", ListArgs, self._ls),
            ("search", "Search text in a container file or directory.", SearchArgs, self._search),
            ("background_status", "Read a trial background job status and output.", BackgroundJobArgs, self._background_status),
            ("background_kill", "Stop a trial background job.", BackgroundJobArgs, self._background_kill),
            ("bash", "Run Bash from the initial container directory.", BashArgs, self._bash),
        ):
            self.register(ToolSpec(name, description, model, handler, parallel_safe=name in {"read", "ls", "search", "background_status"}))

    def _path(self, path: str) -> str:
        if not path or "\0" in path:
            raise ValueError("Expected a nonempty container path")
        return "/" + posixpath.normpath(posixpath.join(self.cwd, path)).lstrip("/")

    async def _perl(self, body: str, *args: str, payload: bytes | None = None, binary: bool = False) -> bytes:
        command = shlex.join(["perl", "-e", files.COMMON + body, "--", *args])
        if binary:
            command = "set -o pipefail; " + command + " | base64 -w0"
        if payload is not None:
            encoded = base64.b64encode(payload).decode("ascii")
            command = f"set -o pipefail; printf '%s' {shlex.quote(encoded)} | base64 -d | {command}"
        operation = asyncio.create_task(self.environment.exec(command, cwd=self.cwd, timeout_sec=15))
        try:
            result = await asyncio.shield(operation)
        except asyncio.CancelledError:
            # Wait for any in-flight staging operation before its caller unlinks the stage.
            try:
                await asyncio.shield(operation)
            except (RuntimeError, TimeoutError):
                pass
            raise
        if result.return_code:
            message = (result.stderr or result.stdout or "Container command failed").strip()
            raise ValueError(_bounded(message, 2048))
        output = result.stdout or ""
        return base64.b64decode(output, validate=True) if binary else output.encode()

    async def _read(self, args: ReadArgs, _context) -> ToolResult:
        try:
            path = self._path(args.path)
            raw = await self._perl(files.READ, path, str(args.offset), str(args.limit), binary=True)
            header, data = raw.split(b"\n", 1)
            count, state = header.decode("ascii").split()
            if not int(count):
                return ToolResult(f"{path}\n[empty file]")
            last = args.offset + int(count) - 1
            notice = {
                "partial": f" [line partially shown; next offset {last + 1} if present]",
                "more": f" [more lines; next offset {last + 1}]",
            }.get(state, "")
            encoding = "utf-8-sig" if args.offset == 1 else "utf-8"
            content = codecs.getincrementaldecoder(encoding)().decode(data, final=state != "partial")
            return ToolResult(_bounded(f"{path} (lines {args.offset}–{last}){notice}\n{content}"))
        except (RuntimeError, ValueError) as exc:
            return ToolResult(f"Read failed: {exc}", True, "read_failed")

    async def _install(self, path: str, data: bytes, signature: str) -> None:
        if b"\0" in data or len(data) > FILE_BYTES:
            raise ValueError("Expected UTF-8 text without NUL, at most 1 MiB")
        stage = posixpath.join(posixpath.dirname(path), f".mcode-{uuid4().hex}.tmp")
        try:
            await self._perl(files.STAGE, stage)
            for start in range(0, len(data), _SHARD_BYTES):
                await self._perl(files.APPEND, stage, payload=data[start:start + _SHARD_BYTES])
            await self._perl(files.INSTALL, stage, path, signature)
        finally:
            try:
                await self._perl(files.CLEANUP, stage)
            except (RuntimeError, ValueError):
                # Harbor will discard the trial container even when command execution is unavailable.
                pass

    async def _write(self, args: WriteArgs, _context) -> ToolResult:
        try:
            path, data = self._path(args.path), args.content.encode()
            await self._install(path, data, "")
            return ToolResult(f"Wrote {len(data)} bytes to {path}")
        except (RuntimeError, ValueError) as exc:
            return ToolResult(f"Write failed: {exc}", True, "write_failed")

    async def _edit(self, args: EditArgs, _context) -> ToolResult:
        try:
            path = self._path(args.path)
            raw = await self._perl(files.SNAPSHOT, path, binary=True)
            signature, data = raw.split(b"\n", 1)
            updated = _plan_edit(data, args)
            if updated == data:
                return ToolResult(f"{path} already contains the requested content")
            await self._install(path, updated, signature.decode("ascii"))
            return ToolResult(f"Applied {len(args.edits)} edits to {path}")
        except (RuntimeError, ValueError) as exc:
            return ToolResult(f"Edit failed: {exc}", True, "edit_failed")

    async def _ls(self, args: ListArgs, _context) -> ToolResult:
        try:
            output = await self._perl(files.LIST, self._path(args.path), str(args.limit))
            return ToolResult(_bounded(output.decode()) if output else "[empty directory]")
        except (RuntimeError, ValueError) as exc:
            return ToolResult(f"List failed: {exc}", True, "list_failed")

    async def _search(self, args: SearchArgs, _context) -> ToolResult:
        try:
            glob = fnmatch.translate(args.glob) if args.glob else ""
            output = await self._perl(files.SEARCH, self._path(args.path), args.pattern, args.glob or "",
                                      glob, str(args.limit), str(int(args.regex)))
            return ToolResult(_bounded(output.decode()) if output else "[no matches]")
        except (RuntimeError, ValueError) as exc:
            return ToolResult(f"Search failed: {exc}", True, "search_failed")

    async def _background_status(self, args: BackgroundJobArgs, _context) -> ToolResult:
        return self._job_result(await self.background.status(args.job_id))

    async def _background_kill(self, args: BackgroundJobArgs, _context) -> ToolResult:
        return self._job_result(await self.background.cancel(args.job_id))

    @staticmethod
    def _job_result(snapshot: dict | None) -> ToolResult:
        if snapshot is None:
            return ToolResult("Background job not found in this trial.", True, "job_not_found")
        return ToolResult(json.dumps(snapshot, ensure_ascii=False))

    async def _bash(self, args: BashArgs, _context) -> ToolResult:
        if args.run_in_background:
            try:
                job_id = await self.background.start(args.command)
                return ToolResult(json.dumps({"job_id": job_id, "status": "running"}))
            except RuntimeError as error:
                return ToolResult(str(error), True, "bash_failed")
        directory = f"/tmp/mcode-bash-{uuid4().hex}"
        command = shlex.join(["bash", "-c", files.BASH, "bash", directory, str(args.timeout), args.command])
        task = asyncio.create_task(self.environment.exec(command, cwd=self.cwd, timeout_sec=args.timeout + 8))
        try:
            result = await asyncio.wait_for(asyncio.shield(task), timeout=args.timeout + 5)
            if result.return_code:
                message = (result.stderr or result.stdout or "Container Bash wrapper failed").strip()
                return ToolResult(_bounded(message, 2048), True, "bash_failed")
            status, stdout, stderr = json.loads(result.stdout or "")
        except TimeoutError:
            await self._stop_bash(directory, task)
            raise
        except asyncio.CancelledError:
            await self._stop_bash(directory, task)
            raise
        except (RuntimeError, ValueError) as exc:
            return ToolResult(f"Bash failed: {_bounded(str(exc), 2048)}", True, "bash_failed")
        if status is None:
            raise TimeoutError("Bash timed out")

        def render(encoded: str) -> str:
            data = base64.b64decode(encoded)
            value = _ANSI.sub("", data[-_BASH_OUTPUT:].decode(errors="replace")).replace("\r", "")
            return ("[earlier output truncated]\n" if len(data) > _BASH_OUTPUT else "") + value

        return ToolResult(f"Exit code: {status}\nstdout:\n{render(stdout)}\nstderr:\n{render(stderr)}",
                          status != 0, "nonzero_exit" if status else None)

    async def _stop_bash(self, directory: str, task: asyncio.Task) -> None:
        cleanup = shlex.join(["bash", "-c", files.STOP_BASH, "bash", directory])
        try:
            await self.environment.exec(cleanup, cwd=self.cwd, timeout_sec=5)
        except (RuntimeError, TimeoutError):
            pass
        try:
            await asyncio.shield(task)
        except (RuntimeError, TimeoutError):
            pass
