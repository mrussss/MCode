"""Harbor 宿主侧 Agent，复用 MCode 的运行和会话生命周期。"""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.environments.docker.docker import DockerEnvironment
from harbor.models.agent.context import AgentContext

from mcode.core.retry import AutoRetryPolicy
from mcode.core.tools.dispatcher import PermissionDecision
from mcode.harness.run import Harness
from mcode.harness.trace import RunTracer
from mcode.session.store import SessionStore
from my_agent_llm import LLM, Config

from .metrics import collect_metrics, populate_usage
from .prompt import benchmark_prompt
from .tools import HarborToolRegistry

_MODEL = "deepseek/deepseek-flash"
_OUTPUT_TOKENS = 65_536
_SDK_TIMEOUT_SECONDS = 120
_TASK_SCOPE = json.loads(Path(__file__).with_name("task_scope.json").read_text(encoding="utf-8"))["tasks"]
_RETRY_POLICY = AutoRetryPolicy(max_retries=3, base_delay_ms=2000, max_delay_ms=60000, jitter=0.2)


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
        """宿主配置仅用于宿主，避免 Harbor 注入容器命令。"""
        return {}

    async def setup(self, environment: BaseEnvironment) -> None:
        pass

    def _config(self) -> tuple[Config, int]:
        wire_model = os.environ.get("MCODE_WIRE_MODEL")
        model = self.model_name or os.environ.get("MCODE_MODEL") or _MODEL
        base_url = os.environ.get("MCODE_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL") or None
        api_key = os.environ.get("MCODE_API_KEY")
        if wire_model:
            route = urlsplit(os.environ.get("MCODE_BASE_URL", ""))
            if (
                route.scheme != "https"
                or not route.hostname
                or route.username
                or route.password
                or route.query
                or route.fragment
                or not api_key
                or not api_key.strip()
            ):
                raise ValueError("Set an HTTPS MCODE_BASE_URL and a host MCODE_API_KEY for MCODE_WIRE_MODEL")
            if wire_model.split() != [wire_model]:
                raise ValueError("MCODE_WIRE_MODEL must be an exact model ID")
            if model not in (_MODEL, "deepseek-flash", wire_model, f"deepseek/{wire_model}"):
                raise ValueError("The Harbor model does not match the configured route")
        else:
            if model not in (_MODEL, "deepseek-flash"):
                raise ValueError(f"Expected {_MODEL}")
            api_key = api_key or os.environ.get("DEEPSEEK_API_KEY")
        if not api_key or not api_key.strip():
            raise ValueError("Set MCODE_API_KEY or DEEPSEEK_API_KEY in the Harbor host environment")
        window = int(os.environ.get("MCODE_CONTEXT_WINDOW") or "1000000")
        if window - int(window * 0.05) <= _OUTPUT_TOKENS:
            raise ValueError("MCODE_CONTEXT_WINDOW cannot accommodate the output reserve")
        return Config(
            provider="deepseek",
            model=wire_model or "deepseek-flash",
            api_key=api_key,
            base_url=base_url,
            reasoning_effort="high",
            max_tokens=_OUTPUT_TOKENS,
            max_retries=0,
            timeout=_SDK_TIMEOUT_SECONDS,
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
            pinned = _TASK_SCOPE.get(task)
            if pinned is None or "excluded" in pinned:
                raise ValueError(f"Task is outside the reviewed Terminal-Bench 2.1 scope: {task}")
            if (
                not isinstance(environment, DockerEnvironment)
                or pinned["instruction_sha256"] != hashlib.sha256(instruction.encode()).hexdigest()
                or pinned["image"] != environment.task_env_config.docker_image
            ):
                raise ValueError("Expected the pinned Terminal-Bench 2.1 Docker task, instruction and image")
            config, window = self._config()
            model = f"{config.provider}/{config.model}"
            result = await environment.exec("pwd", timeout_sec=8)
            cwd = (result.stdout or "").rstrip("\n")
            if result.return_code or not cwd.startswith("/") or "\n" in cwd:
                raise RuntimeError("Could not determine the container working directory")
            tools = HarborToolRegistry(environment, cwd)
            deadline = os.environ.get("MCODE_HARBOR_RUN_DEADLINE_SECONDS")
            harness = Harness(
                LLM(config),
                permission_gate=SandboxPermissionGate(),
                tools=tools,
                context_window=window,
                max_output_tokens=_OUTPUT_TOKENS,
                retry_policy=_RETRY_POLICY,
                model=config.model,
                provider_name=config.provider,
                run_deadline_s=float(deadline) if deadline else None,
            )

            def observe(event):
                if state := harness.state:
                    tracer.observe(event, run_id=state.run_id, session_id=state.session_id, branch_id=state.branch_id)

            async with await SessionStore(root / "sessions").create(title=f"terminal-bench:{task}") as session:
                session_id = session.session_id
                running = asyncio.create_task(
                    harness.run(
                        prompt=instruction,
                        session=session,
                        system_prompt=benchmark_prompt(cwd),
                        on_event=observe,
                    )
                )
                try:
                    run = await asyncio.shield(running)
                except asyncio.CancelledError:
                    # 保持事件交付，让 Harness 记录取消和已取得的 Usage。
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
                root,
                task_id=f"terminal-bench/{task}",
                model=model,
                state=harness.state if harness else None,
                session_id=session_id,
                adapter_error=error,
            )
            metrics["harbor_trial_id"] = str(self.context_id) if self.context_id else None
            metrics["harbor_agent_session_id"] = self.session_id
            (root / "final_output.txt").write_text(final_text, encoding="utf-8")
            (root / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")

    def populate_context_post_run(self, context: AgentContext) -> None:
        path = self.logs_dir / "mcode" / "metrics.json"
        if path.is_file():
            populate_usage(context, json.loads(path.read_text(encoding="utf-8")))
