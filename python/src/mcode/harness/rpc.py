"""Line-delimited JSON-RPC adapter for the terminal client."""

import asyncio
import json
import os
import re
import sys
from dataclasses import asdict
from pathlib import Path
from threading import Thread
from typing import Any, TextIO

from my_agent_llm import LLM, Config, Message, MessageContent
from my_agent_llm.providers.registry import PROVIDER_REGISTRY

from mcode.core.events import Event, MessageEnd, MessageStart
from mcode.core.tools.dispatcher import PermissionDecision

from .run import Harness

_EVENT_NAME = re.compile(r"(?<!^)(?=[A-Z])")


class DenyTools:
    """The terminal adapter has no configured runtime or permission policy."""

    async def authorize(self, tool, args, context, *, on_waiting):
        return PermissionDecision("deny", "No tool permission policy configured")


class RpcKernel:
    def __init__(self, output: TextIO) -> None:
        self._output = output
        self._workspace = str(Path.cwd())
        self._provider = os.environ.get("MCODE_PROVIDER", "openai")
        self._model = os.environ.get("MCODE_MODEL", "")
        self._harness: Harness | None = None
        self._prompt_task: asyncio.Task[None] | None = None
        self._messages: tuple[Message, ...] = ()

    def _write(self, record: dict) -> None:
        print(json.dumps({"jsonrpc": "2.0", **record}, ensure_ascii=False), file=self._output, flush=True)

    def _event(self, event: Event) -> None:
        payload = {"type": _EVENT_NAME.sub("_", type(event).__name__).lower(), **asdict(event)}
        if isinstance(event, MessageStart):
            payload["message"] = {"role": "assistant", "content": ""}
        if isinstance(event, MessageEnd):
            payload["message"] = {"role": "assistant", "content": event.text}
            payload["usage"] = dict(event.usage)
        self._write({"method": "event", "params": payload})

    def _get_harness(self) -> Harness:
        if self._harness is None:
            provider = self._provider
            prefix = provider.upper()
            if not self._model:
                raise ValueError("Configure a model with MCODE_MODEL or the client model option")
            llm = LLM(Config(
                provider=provider,
                model=self._model,
                api_key=os.environ.get("MCODE_API_KEY") or os.environ.get(f"{prefix}_API_KEY"),
                base_url=os.environ.get("MCODE_BASE_URL") or os.environ.get(f"{prefix}_BASE_URL"),
                max_retries=0,
            ))
            self._harness = Harness(llm, permission_gate=DenyTools(), observers=(self._event,))
        return self._harness

    @staticmethod
    def _content(value: Any) -> MessageContent:
        return Message(role="user", content=value).content

    async def _prompt(self, request_id: int | str, content: MessageContent) -> None:
        try:
            result = await self._get_harness().run(
                content, messages=self._messages, system_prompt=os.environ.get("MCODE_SYSTEM_PROMPT", ""),
            )
            self._messages = result.messages
            self._write({"id": request_id, "result": {
                "run_id": result.state.run_id,
                "status": result.state.status,
                "stop_reason": result.state.stop_reason,
                "error": result.state.error,
                "final_text": result.final_text,
            }})
        except Exception as error:
            self._write({"id": request_id, "error": {"code": -32000, "message": str(error)}})

    async def _shutdown(self) -> None:
        if self._harness:
            self._harness.abort("shutdown")
        if self._prompt_task is not None:
            await self._prompt_task

    async def handle(self, line: str) -> bool:
        request_id = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("Expected a JSON-RPC request object")
            request_id = request.get("id")
            method = request.get("method")
            params = request.get("params", {})
            if (request.get("jsonrpc") != "2.0" or not isinstance(method, str)
                    or not isinstance(params, dict) or type(request_id) not in (int, str)):
                raise ValueError("Invalid JSON-RPC request")
        except json.JSONDecodeError:
            self._write({"id": None, "error": {"code": -32700, "message": "Invalid JSON"}})
            return True
        except ValueError as error:
            self._write({"id": None, "error": {"code": -32600, "message": str(error)}})
            return True

        busy = self._prompt_task is not None and not self._prompt_task.done()
        try:
            match method:
                case "initialize":
                    if busy:
                        raise ValueError("A run is already active")
                    self._workspace = str(Path(params.get("workspace") or self._workspace).resolve())
                    model = params.get("model") or self._model
                    if not isinstance(model, str):
                        raise ValueError("Model must be a string")
                    if model != self._model:
                        self._model, self._harness = model, None
                    result = {
                        "status": "ok", "workspace": self._workspace, "model": self._model,
                        "messages": [message.model_dump() for message in self._messages],
                    }
                case "prompt":
                    content = self._content(params.get("message", params.get("text")))
                    if busy:
                        behavior = params.get("streamingBehavior")
                        if behavior not in ("steer", "followUp"):
                            raise ValueError("A run is already active")
                        result = {"queued": self._enqueue(content, behavior == "steer")}
                    else:
                        self._prompt_task = asyncio.create_task(self._prompt(request_id, content))
                        await asyncio.sleep(0)  # Publish the active harness before the next request.
                        return True
                case "steer" | "followup":
                    result = {"queued": self._enqueue(self._content(params.get("message")), method == "steer")}
                case "abort":
                    result = {"aborted": self._harness.abort() if self._harness else False}
                case "clear_queue":
                    if self._harness:
                        self._harness.clear_queue()
                    result = {}
                case "session_history":
                    result = {"messages": [message.model_dump() for message in self._messages]}
                case "model_switch":
                    if busy:
                        raise ValueError("Cannot switch models during an active run")
                    model = params.get("model")
                    provider = params.get("provider", self._provider)
                    if not isinstance(model, str) or not model or provider not in PROVIDER_REGISTRY:
                        raise ValueError("Invalid provider or model")
                    self._model, self._provider, self._harness = model, provider, None
                    result = {"model": model, "provider": provider}
                case "shutdown":
                    await self._shutdown()
                    result = {}
                case _:
                    self._write({"id": request_id, "error": {"code": -32601, "message": f"Unknown method: {method}"}})
                    return True
        except (ValueError, TypeError) as error:
            self._write({"id": request_id, "error": {"code": -32602, "message": str(error)}})
            return True

        self._write({"id": request_id, "result": result})
        return method != "shutdown"

    def _enqueue(self, content: MessageContent, steering: bool) -> bool:
        if self._harness is None:
            return False
        return self._harness.steer(content) if steering else self._harness.followup(content)

    async def serve(self, source: TextIO) -> None:
        loop = asyncio.get_running_loop()
        lines: asyncio.Queue[str | None] = asyncio.Queue()

        def read() -> None:
            try:
                remainder = b""
                while chunk := os.read(source.fileno(), 8192):
                    *complete, remainder = (remainder + chunk).split(b"\n")
                    for line in complete:
                        loop.call_soon_threadsafe(lines.put_nowait, line.decode("utf-8", errors="replace"))
                if remainder:
                    loop.call_soon_threadsafe(lines.put_nowait, remainder.decode("utf-8", errors="replace"))
            except (OSError, RuntimeError):
                pass
            finally:
                try:
                    loop.call_soon_threadsafe(lines.put_nowait, None)
                except RuntimeError:
                    pass

        # Windows asyncio does not support registering a stdin pipe.
        Thread(target=read, daemon=True, name="mcode-rpc-stdin").start()
        try:
            while (line := await lines.get()) is not None:
                if not await self.handle(line):
                    break
        finally:
            await self._shutdown()


if __name__ == "__main__":
    asyncio.run(RpcKernel(sys.stdout).serve(sys.stdin))
