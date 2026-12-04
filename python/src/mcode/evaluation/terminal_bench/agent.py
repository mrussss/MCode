"""Host-side Harbor agent using MCode's existing run and session lifecycle."""

import asyncio
import hashlib
import json
import os

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.environments.docker.docker import DockerEnvironment
from harbor.models.agent.context import AgentContext

from mcode.core.tools.dispatcher import PermissionDecision
from mcode.harness.run import Harness
from mcode.harness.trace import RunTracer
from mcode.session.store import SessionStore
from my_agent_llm import Config, LLM

from .metrics import collect_metrics, populate_usage
from .prompt import benchmark_prompt
from .tools import HarborToolRegistry

_MODEL = "deepseek/deepseek-flash"
_OUTPUT_TOKENS = 65_536
_SDK_TIMEOUT_SECONDS = 120
_SMOKE_INSTRUCTIONS = {
    "schemelike-metacircular-eval": "3af5f9567b62f93683db7518ec6fcb609f83796258aa02166b5a7091c5b69031",
    "kv-store-grpc": "f4b3facc199d5b1c78db6e603ffa29ec1b93a77ff7d291e1a92b42e6bf582bed",
    "write-compressor": "c4fc3e73e44deeac95f1cd4a34a2d87e853b22ceec2b2824767f5f087b470bb2",
}


class SandboxPermissionGate:
    async def authorize(self, tool, args, context, *, on_waiting) -> PermissionDecision:
        return PermissionDecision("allow")


class MCodeHarborAgent(BaseAgent):
    @staticmethod
    def name() -> str:
        return "mcode"

    def version(self) -> str:
        return "0.1.0"

    @property
    def extra_env(self) -> dict[str, str]:
        """Harbor otherwise injects these values into every container command."""
        return {}

    async def setup(self, environment: BaseEnvironment) -> None:
        pass

    def _config(self) -> tuple[Config, int]:
        model = self.model_name or os.environ.get("MCODE_MODEL") or _MODEL
        if model not in (_MODEL, "deepseek-flash"):
            raise ValueError(f"Expected {_MODEL}")
        api_key = os.environ.get("MCODE_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
        if not api_key or not api_key.strip():
            raise ValueError("Set MCODE_API_KEY or DEEPSEEK_API_KEY in the Harbor host environment")
        window = int(os.environ.get("MCODE_CONTEXT_WINDOW") or "1000000")
        if window - int(window * .05) <= _OUTPUT_TOKENS:
            raise ValueError("MCODE_CONTEXT_WINDOW cannot accommodate the output reserve")
        return Config(
            provider="deepseek", model="deepseek-flash", api_key=api_key,
            base_url=os.environ.get("MCODE_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL") or None,
            reasoning_effort="high", max_tokens=_OUTPUT_TOKENS, max_retries=0, timeout=_SDK_TIMEOUT_SECONDS,
        ), window

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        root = self.logs_dir / "mcode"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        tracer = RunTracer(root / "traces")
        session_id = None
        harness = None
        tools = None
        model = None
        error = None
        final_text = ""
        task = environment.environment_name
        try:
            if (
                not isinstance(environment, DockerEnvironment)
                or _SMOKE_INSTRUCTIONS.get(task) != hashlib.sha256(instruction.encode()).hexdigest()
                or environment.task_env_config.docker_image != f"alexgshaw/{task}:20251031"
            ):
                raise ValueError("The adapter is scoped to the three pinned Docker smoke tasks")
            config, window = self._config()
            model = _MODEL
            result = await environment.exec("pwd", timeout_sec=8)
            cwd = (result.stdout or "").rstrip("\n")
            if result.return_code or not cwd.startswith("/") or "\n" in cwd:
                raise RuntimeError("Could not determine the container working directory")
            tools = HarborToolRegistry(environment, cwd)
            harness = Harness(
                LLM(config), permission_gate=SandboxPermissionGate(), tools=tools,
                context_window=window, max_output_tokens=_OUTPUT_TOKENS,
                model=config.model, provider_name=config.provider,
            )

            def observe(event):
                if state := harness.state:
                    tracer.observe(event, run_id=state.run_id, session_id=state.session_id, branch_id=state.branch_id)

            async with await SessionStore(root / "sessions").create(title=f"terminal-bench:{task}") as session:
                session_id = session.session_id
                running = asyncio.create_task(harness.run(
                    prompt=instruction, session=session, system_prompt=benchmark_prompt(cwd), on_event=observe,
                ))
                try:
                    run = await asyncio.shield(running)
                except asyncio.CancelledError:
                    # Keep Harness event delivery open while its own token stops the run.
                    if not harness.abort("external") and not running.done():
                        running.cancel()
                    while not running.done():
                        try:
                            await asyncio.shield(running)
                        except asyncio.CancelledError:
                            continue
                        except Exception:
                            break
                    if not running.cancelled():
                        running.exception()
                    raise
                final_text = run.final_text
        except asyncio.CancelledError:
            error = "CancelledError"
            raise
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            if tools is not None and (error or (harness.state and harness.state.status == "cancelled")):
                try:
                    await tools.background.abort()
                except Exception:
                    self.logger.exception("Could not stop trial background jobs before environment teardown")
            tracer.close()
            metrics = collect_metrics(
                root, task_id=f"terminal-bench/{task}", model=model,
                state=harness.state if harness else None, session_id=session_id, adapter_error=error,
            )
            metrics["harbor_trial_id"] = str(self.context_id) if self.context_id else None
            metrics["harbor_agent_session_id"] = self.session_id
            (root / "final_output.txt").write_text(final_text, encoding="utf-8")
            (root / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")

    def populate_context_post_run(self, context: AgentContext) -> None:
        path = self.logs_dir / "mcode" / "metrics.json"
        if path.is_file():
            populate_usage(context, json.loads(path.read_text(encoding="utf-8")))
