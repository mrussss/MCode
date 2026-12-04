"""Terminal-Bench 2.1 formal evaluation runner.

The runner does not reimplement Harbor. It selects a reviewed task subset,
fixes one model route for the whole job, starts or resumes Harbor, and turns
Harbor's job/trial artifacts into a manifest, per-task CSV, cost estimate and
Markdown summary.

Costs are estimates from a local tariff table. They are never presented as the
provider's actual bill.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

PYTHON_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PYTHON_ROOT.parent
DEFAULT_CONFIG = PYTHON_ROOT / "terminal-bench-2.1.yaml"
SCOPE_PATH = PYTHON_ROOT / "src/mcode/evaluation/terminal_bench/task_scope.json"
DEFAULT_JOBS_DIR = Path("~/mcode-terminal-bench-2.1/formal").expanduser()
OFFICIAL_BASE_URL = "https://api.deepseek.com"
BAILIAN_DEFAULT_MODEL = "deepseek-v4.1-flash-1017"
JOB_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class RunnerError(RuntimeError):
    """A configuration or preflight problem that must stop the run."""


@dataclass(frozen=True)
class Tariff:
    """USD per million tokens."""

    cached_input: float
    input: float
    output: float

    def estimate(self, non_cached: int | None, cached: int | None, output: int | None) -> float | None:
        values = (non_cached, cached, output)
        if any(type(value) is not int or value < 0 for value in values):
            return None
        return (
            non_cached * self.input
            + cached * self.cached_input
            + output * self.output
        ) / 1_000_000


# The official DeepSeek tariff used by the existing context-evaluation tooling.
# Peak rates are used so the estimate is conservative.
OFFICIAL_TARIFF = Tariff(cached_input=0.006, input=0.3, output=1.2)

# Bailian's published peak rates for deepseek-v4.1-flash-1017 in the Beijing
# region (华北2), which is the region of the configured evaluation endpoint.
# Peak rates are used so the estimate is conservative.
BAILIAN_TARIFF = Tariff(cached_input=0.006, input=0.283, output=1.131)


@dataclass(frozen=True)
class Route:
    provider: str
    model: str
    model_label: str
    base_url: str
    api_key: str
    env_overrides: dict[str, str | None]
    tariff: Tariff | None


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    critical: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "critical": self.critical, "detail": self.detail}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise RunnerError(f"Could not read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RunnerError(f"Expected a mapping in {path}")
    return data


def _load_json(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_catalog(config_path: Path = DEFAULT_CONFIG, scope_path: Path = SCOPE_PATH) -> tuple[dict[str, Any], list[str], dict[str, Any]]:
    """Load the Harbor config, the reviewed task order and the pinned scope."""
    config = _load_yaml(config_path)
    scope_doc = _load_json(scope_path, default={})
    scope = scope_doc.get("tasks") if isinstance(scope_doc, dict) else None
    if not isinstance(scope, dict):
        raise RunnerError(f"Could not read task scope from {scope_path}")
    datasets = config.get("datasets")
    if not isinstance(datasets, list) or len(datasets) != 1 or not isinstance(datasets[0], dict):
        raise RunnerError("Harbor config must contain exactly one dataset")
    raw_names = datasets[0].get("task_names")
    if not isinstance(raw_names, list) or not raw_names:
        raise RunnerError("Harbor config dataset has no task_names")
    names = [str(name).split("/", 1)[1] if str(name).startswith("terminal-bench/") else str(name) for name in raw_names]
    if len(names) != len(set(names)):
        raise RunnerError("Harbor config contains duplicate task names")
    if set(names) != set(scope):
        missing = sorted(set(scope) - set(names))
        extra = sorted(set(names) - set(scope))
        raise RunnerError(f"Harbor config and task scope differ; missing={missing}, extra={extra}")
    if any("excluded" in entry for entry in scope.values()):
        raise RunnerError("Task scope still contains excluded tasks")
    return config, names, scope


def tasks_from_job_config(config: dict[str, Any]) -> list[str]:
    datasets = config.get("datasets")
    if not isinstance(datasets, list) or not datasets or not isinstance(datasets[0], dict):
        raise RunnerError("Resume job config has no dataset")
    raw_names = datasets[0].get("task_names")
    if not isinstance(raw_names, list) or not raw_names:
        raise RunnerError("Resume job config has no task_names")
    return [
        str(name).split("/", 1)[1] if str(name).startswith("terminal-bench/") else str(name)
        for name in raw_names
    ]


def select_tasks(catalog: list[str], requested: list[str] | None, limit: int | None) -> list[str]:
    """Select tasks in catalog order; reject unknown names."""
    catalog_set = set(catalog)
    if not requested or any(value.strip().lower() == "all" for value in requested):
        selected = list(catalog)
    else:
        wanted: set[str] = set()
        for item in requested:
            for raw in item.split(","):
                name = raw.strip()
                if not name:
                    continue
                name = name.split("/", 1)[1] if name.startswith("terminal-bench/") else name
                if name not in catalog_set:
                    raise RunnerError(f"Unknown Terminal-Bench task: {name}")
                wanted.add(name)
        selected = [name for name in catalog if name in wanted]
    if limit is not None:
        if limit < 1:
            raise RunnerError("--limit must be at least 1")
        selected = selected[:limit]
    if not selected:
        raise RunnerError("No tasks selected")
    return selected


def _validate_https_endpoint(value: str) -> str:
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise RunnerError("MCODE_BASE_URL must be a plain HTTPS endpoint without credentials, query or fragment")
    return value.rstrip("/")


def resolve_route(provider: str, environ: dict[str, str], price_args: dict[str, float | None]) -> Route:
    """Resolve exactly one provider route from the host environment."""
    overrides: dict[str, str | None] = {}
    if provider == "deepseek":
        if environ.get("MCODE_WIRE_MODEL"):
            raise RunnerError("Unset MCODE_WIRE_MODEL before starting the DeepSeek route")
        if environ.get("MCODE_BASE_URL"):
            raise RunnerError("Unset MCODE_BASE_URL before starting the DeepSeek route")
        api_key = environ.get("DEEPSEEK_API_KEY") or environ.get("MCODE_API_KEY") or ""
        if not api_key.strip():
            raise RunnerError("Set MCODE_API_KEY or DEEPSEEK_API_KEY for the DeepSeek route")
        base_url = (environ.get("DEEPSEEK_BASE_URL") or OFFICIAL_BASE_URL).rstrip("/")
        model = "deepseek-flash"
        overrides.update({"MCODE_WIRE_MODEL": None, "MCODE_BASE_URL": None, "MCODE_API_KEY": api_key})
        tariff = OFFICIAL_TARIFF
    elif provider == "bailian":
        base_url = environ.get("MCODE_BASE_URL", "")
        if not base_url:
            raise RunnerError("Set MCODE_BASE_URL for the Bailian route")
        base_url = _validate_https_endpoint(base_url)
        api_key = environ.get("MCODE_API_KEY", "")
        if not api_key.strip():
            raise RunnerError("Set MCODE_API_KEY for the Bailian route")
        model = environ.get("MCODE_WIRE_MODEL") or BAILIAN_DEFAULT_MODEL
        if model.split() != [model]:
            raise RunnerError("MCODE_WIRE_MODEL must be an exact model ID")
        overrides.update({
            "MCODE_WIRE_MODEL": model, "MCODE_BASE_URL": base_url, "MCODE_API_KEY": api_key,
        })
        tariff = BAILIAN_TARIFF
    else:
        raise RunnerError(f"Unknown provider: {provider}")

    values = (price_args.get("cached_input"), price_args.get("input"), price_args.get("output"))
    supplied = [value for value in values if value is not None]
    if supplied:
        if len(supplied) != 3:
            raise RunnerError("Set all three of --cached-input-price, --input-price and --output-price")
        if any(value < 0 for value in supplied):
            raise RunnerError("Token prices cannot be negative")
        tariff = Tariff(*supplied)
    return Route(
        provider=provider, model=model, model_label=f"deepseek/{model}",
        base_url=base_url, api_key=api_key, env_overrides=overrides, tariff=tariff,
    )


def apply_route_env(environ: dict[str, str], route: Route) -> dict[str, str]:
    child = dict(environ)
    for key, value in route.env_overrides.items():
        if value is None:
            child.pop(key, None)
        else:
            child[key] = value
    return child


def build_job_config(
    base: dict[str, Any], tasks: list[str], jobs_dir: Path, concurrency: int, attempts: int,
) -> dict[str, Any]:
    config = json.loads(json.dumps(base))
    config["jobs_dir"] = str(jobs_dir)
    config["n_attempts"] = attempts
    config["n_concurrent_trials"] = concurrency
    retry = config.setdefault("retry", {})
    if isinstance(retry, dict):
        retry["max_retries"] = 0
    config["datasets"][0]["task_names"] = [f"terminal-bench/{name}" for name in tasks]
    return config


def _git_state(repo: Path) -> tuple[str, bool]:
    try:
        sha = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True, timeout=20,
        ).stdout.strip()
        dirty = bool(subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            check=True, capture_output=True, text=True, timeout=20,
        ).stdout.strip())
        return sha, dirty
    except (OSError, subprocess.SubprocessError) as exc:
        return f"unavailable: {exc}", True


def _memory_available_gib() -> float | None:
    try:
        fields = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition(":")
            fields[key] = int(value.split()[0]) if value.split() else 0
        return fields.get("MemAvailable", 0) / 1024 / 1024
    except (OSError, ValueError):
        return None


def _check_api(route: Route) -> Check:
    try:
        import httpx
        with httpx.Client(timeout=20, follow_redirects=True) as client:
            response = client.get(
                f"{route.base_url}/models",
                headers={"Authorization": f"Bearer {route.api_key}"},
            )
            response.raise_for_status()
            payload = response.json()
        models = payload.get("data", []) if isinstance(payload, dict) else []
        return Check("api_connectivity", True, f"HTTP {response.status_code}, {len(models)} model(s)")
    except Exception as exc:  # noqa: BLE001 - report the transport failure without leaking credentials
        return Check("api_connectivity", False, f"{type(exc).__name__}: {exc}")


def preflight(
    *, repo: Path, jobs_dir: Path, tasks: list[str], catalog: list[str], route: Route,
    check_api: bool,
) -> list[Check]:
    checks: list[Check] = []
    sha, dirty = _git_state(repo)
    checks.append(Check("git_sha", not sha.startswith("unavailable"), sha, critical=True))
    checks.append(Check("git_clean", not dirty, "dirty working tree" if dirty else "clean", critical=False))

    docker = shutil.which("docker")
    if not docker:
        checks.append(Check("docker", False, "docker executable not found"))
    else:
        try:
            result = subprocess.run(
                [docker, "version", "--format", "{{.Server.Version}}"],
                capture_output=True, text=True, timeout=30,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            checks.append(Check("docker", False, f"{type(exc).__name__}: {exc}"))
        else:
            ok = result.returncode == 0
            checks.append(Check("docker", ok, (result.stdout or result.stderr).strip()[:200]))

    memory = _memory_available_gib()
    checks.append(Check(
        "memory", memory is None or memory >= 2.0,
        "unknown" if memory is None else f"{memory:.2f} GiB available", critical=False,
    ))
    try:
        free = shutil.disk_usage(jobs_dir).free / 1024**3
    except OSError as exc:
        free = None
        detail = str(exc)
    else:
        detail = f"{free:.1f} GiB free"
    checks.append(Check("disk", free is None or free >= 10.0, detail, critical=False))

    checks.append(Check(
        "task_scope", len(catalog) == 89 and len(tasks) == len(set(tasks)),
        f"{len(tasks)} selected / {len(catalog)} reviewed",
    ))
    checks.append(Check(
        "model_route", True,
        f"{route.provider} -> {route.model_label} via {urlsplit(route.base_url).hostname}",
    ))
    if check_api:
        checks.append(_check_api(route))
    return checks


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _duration_seconds(start: Any, end: Any, fallback_ms: Any = None) -> float | None:
    first, last = _parse_time(start), _parse_time(end)
    if first and last:
        return max(0.0, (last - first).total_seconds())
    if type(fallback_ms) in (int, float) and fallback_ms >= 0:
        return fallback_ms / 1000
    return None


def _trial_metrics(trial_dir: Path) -> dict[str, Any]:
    direct = trial_dir / "agent" / "mcode" / "metrics.json"
    if direct.is_file():
        return _load_json(direct, default={}) or {}
    for candidate in trial_dir.glob("agent/*/metrics.json"):
        return _load_json(candidate, default={}) or {}
    return {}


def _reward(result: dict[str, Any]) -> tuple[float | None, bool | None]:
    verifier = result.get("verifier_result")
    rewards = verifier.get("rewards") if isinstance(verifier, dict) else None
    value = rewards.get("reward") if isinstance(rewards, dict) else None
    reward = float(value) if type(value) in (int, float) else None
    valid = result.get("reward_valid")
    return reward, valid if isinstance(valid, bool) else None


def _exception_type(result: dict[str, Any]) -> str | None:
    info = result.get("exception_info")
    if not isinstance(info, dict):
        return None
    return info.get("type") or info.get("exception_type") or info.get("name")


def _usage_tokens(metrics: dict[str, Any], agent_result: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
    usage = metrics.get("total_usage")
    if isinstance(usage, dict):
        non_cached = usage.get("prompt_tokens_non_cached")
        cached = usage.get("cache_read_tokens")
        output = usage.get("completion_tokens")
        if all(type(value) is int and value >= 0 for value in (non_cached, cached, output)):
            return non_cached, cached, output
    total_input = agent_result.get("n_input_tokens")
    cached = agent_result.get("n_cache_tokens")
    output = agent_result.get("n_output_tokens")
    if type(total_input) is int and type(cached) is int and type(output) is int:
        return max(0, total_input - cached), cached, output
    return None, None, None


def trial_row(trial_dir: Path, tariff: Tariff | None) -> dict[str, Any]:
    result = _load_json(trial_dir / "result.json", default={}) or {}
    metrics = _trial_metrics(trial_dir)
    agent_result = result.get("agent_result") if isinstance(result.get("agent_result"), dict) else {}
    reward, reward_valid = _reward(result)
    non_cached, cached, output = _usage_tokens(metrics, agent_result)
    tools = metrics.get("tools") if isinstance(metrics.get("tools"), dict) else {}
    duration = _duration_seconds(
        result.get("started_at"), result.get("finished_at"), metrics.get("duration_ms"),
    )
    cost = tariff.estimate(non_cached, cached, output) if tariff else None
    return {
        "task": result.get("task_name") or trial_dir.name.split("__", 1)[0],
        "trial": result.get("trial_name") or trial_dir.name,
        "reward": reward,
        "reward_valid": reward_valid,
        "passed": bool(reward is not None and reward_valid is not False and reward >= 1.0),
        "exception_type": _exception_type(result),
        "duration_seconds": duration,
        "run_status": metrics.get("run_status"),
        "model_attempts": metrics.get("model_attempts"),
        "retries": metrics.get("retries"),
        "tool_calls": tools.get("tool_calls"),
        "input_tokens_non_cached": non_cached,
        "cache_read_tokens": cached,
        "output_tokens": output,
        "usage_missing_attempts": metrics.get("usage_missing_attempts"),
        "usage_complete": metrics.get("usage_complete"),
        "estimated_cost_usd": cost,
        "trial_dir": str(trial_dir),
    }


def _sum_optional(values: list[Any]) -> int | float | None:
    numbers = [value for value in values if type(value) in (int, float)]
    return sum(numbers) if numbers else None


def aggregate(job_path: Path, tariff: Tariff | None) -> dict[str, Any]:
    trial_dirs = sorted(path.parent for path in job_path.glob("*/result.json") if path.parent != job_path)
    rows = [trial_row(path, tariff) for path in trial_dirs]
    valid = [row for row in rows if row["reward"] is not None and row["reward_valid"] is not False]
    passed = [row for row in valid if row["passed"]]
    exceptions = Counter(row["exception_type"] for row in rows if row["exception_type"])
    missing_usage = sum(
        row["usage_missing_attempts"] for row in rows if type(row["usage_missing_attempts"]) is int
    )
    total_cost = _sum_optional([row["estimated_cost_usd"] for row in rows])
    success_cost = _sum_optional([row["estimated_cost_usd"] for row in passed])
    token_totals = {
        key: _sum_optional([row[key] for row in rows])
        for key in ("input_tokens_non_cached", "cache_read_tokens", "output_tokens")
    }
    return {
        "schema_version": 1,
        "generated_at": _utc_now(),
        "job_path": str(job_path),
        "n_trials": len(rows),
        "n_valid": len(valid),
        "n_passed": len(passed),
        "n_failed": len(valid) - len(passed),
        "n_invalid": len(rows) - len(valid),
        "n_usage_incomplete": sum(row["usage_complete"] is False for row in rows),
        "pass_at_1": len(passed) / len(valid) if valid else None,
        "mean_reward": _sum_optional([row["reward"] for row in valid]) / len(valid) if valid else None,
        "exception_types": dict(exceptions),
        "token_totals": token_totals,
        "usage_missing_attempts": missing_usage,
        "cost_kind": "estimate",
        "estimated_cost_usd": total_cost,
        "successful_estimated_cost_usd": success_cost,
        "estimated_cost_per_success_usd": success_cost / len(passed) if passed and success_cost is not None else None,
        "actual_cost_usd": None,
        "tariff_usd_per_million": (
            {"cached_input": tariff.cached_input, "input": tariff.input, "output": tariff.output}
            if tariff else None
        ),
        "cost_note": "Estimated from local token prices, not provider billing.",
        "tasks": rows,
    }


CSV_FIELDS = [
    "task", "trial", "passed", "reward", "reward_valid", "exception_type", "run_status",
    "duration_seconds", "model_attempts", "retries", "tool_calls",
    "input_tokens_non_cached", "cache_read_tokens", "output_tokens",
    "usage_missing_attempts", "usage_complete", "estimated_cost_usd", "trial_dir",
]


def write_reports(job_path: Path, manifest: dict[str, Any], aggregate_result: dict[str, Any]) -> None:
    job_path.mkdir(parents=True, exist_ok=True)
    (job_path / "run_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8",
    )
    (job_path / "cost_summary.json").write_text(
        json.dumps(aggregate_result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8",
    )
    with (job_path / "task_results.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(aggregate_result["tasks"])
    (job_path / "summary.md").write_text(render_summary(manifest, aggregate_result), encoding="utf-8")


def _format(value: Any, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _format_int(value: Any) -> str:
    return f"{value:,}" if type(value) is int else "n/a"


def render_summary(manifest: dict[str, Any], result: dict[str, Any]) -> str:
    tariff = result.get("tariff_usd_per_million")
    tokens = result.get("token_totals") or {}
    lines = [
        "# Terminal-Bench 2.1 评测汇总",
        "",
        f"- Job: `{manifest.get('job_name')}`",
        f"- 线路: `{manifest.get('provider')}` / `{manifest.get('model')}`",
        f"- Git: `{manifest.get('git_sha')}`" + ("（工作区有改动）" if manifest.get("git_dirty") else ""),
        f"- 任务数: {result.get('n_trials')}",
        f"- 有效 Trial: {result.get('n_valid')}，通过: {result.get('n_passed')}，未通过: {result.get('n_failed')}，无效: {result.get('n_invalid')}",
        f"- Pass@1: {_format(result.get('pass_at_1'), 4)}",
        f"- 平均 Reward: {_format(result.get('mean_reward'), 4)}",
        f"- Token：非缓存输入 {_format_int(tokens.get('input_tokens_non_cached'))}，缓存输入 {_format_int(tokens.get('cache_read_tokens'))}，输出 {_format_int(tokens.get('output_tokens'))}",
        f"- 估算总费用: {_format(result.get('estimated_cost_usd'), 4)} USD",
        f"- 成功任务估算费用: {_format(result.get('successful_estimated_cost_usd'), 4)} USD",
        f"- 每次成功估算成本: {_format(result.get('estimated_cost_per_success_usd'), 4)} USD",
        f"- 缺失 Usage 的模型请求: {result.get('usage_missing_attempts')}",
        f"- Usage 不完整 Trial: {result.get('n_usage_incomplete')}",
        "",
    ]
    if tariff:
        lines.append(
            f"费用按每百万 Token 估算：缓存输入 {tariff['cached_input']}、非缓存输入 {tariff['input']}、"
            f"输出 {tariff['output']} USD。该金额不是供应商实际账单。"
        )
    else:
        lines.append("未提供该线路的 Token 价格，费用保持为空；请用 `--input-price` 等参数补齐后再汇总。")
    lines.append("")
    exceptions = result.get("exception_types") or {}
    if exceptions:
        lines.append("## 异常分类")
        lines.append("")
        for name, count in sorted(exceptions.items()):
            lines.append(f"- `{name}`: {count}")
        lines.append("")
    lines.append("## 任务结果")
    lines.append("")
    lines.append("| 任务 | Reward | 耗时(s) | 模型请求 | 重试 | 工具调用 | 估算费用 |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in result["tasks"]:
        lines.append(
            f"| `{row['task']}` | {_format(row['reward'], 3)} | {_format(row['duration_seconds'], 1)} | "
            f"{_format(row['model_attempts'])} | {_format(row['retries'])} | {_format(row['tool_calls'])} | "
            f"{_format(row['estimated_cost_usd'], 4)} |"
        )
    lines.append("")
    return "\n".join(lines)


def _harbor_command() -> str:
    candidate = Path(sys.executable).with_name("harbor")
    return str(candidate) if candidate.is_file() else (shutil.which("harbor") or "harbor")


def _harbor_version() -> str:
    try:
        return version("harbor")
    except PackageNotFoundError:
        return "unknown"


def build_manifest(
    *, route: Route, tasks: list[str], job_name: str, job_path: Path, config_path: Path,
    config: dict[str, Any], concurrency: int, attempts: int, checks: list[Check], dry_run: bool,
    resume: bool,
) -> dict[str, Any]:
    sha, dirty = _git_state(REPO_ROOT)
    return {
        "schema_version": 1,
        "generated_at": _utc_now(),
        "runner_sha256": _sha256(Path(__file__)),
        "harbor_version": _harbor_version(),
        "git_sha": sha,
        "git_dirty": dirty,
        "dry_run": dry_run,
        "resume": resume,
        "provider": route.provider,
        "model": route.model,
        "model_label": route.model_label,
        "base_url": route.base_url,
        "credential_present": bool(route.api_key),
        "job_name": job_name,
        "job_path": str(job_path),
        "config_path": str(config_path),
        "config_sha256": _sha256(config_path) if config_path.is_file() else None,
        "dataset": config["datasets"][0].get("name"),
        "dataset_ref": config["datasets"][0].get("ref"),
        "tasks": tasks,
        "n_tasks": len(tasks),
        "concurrency": concurrency,
        "n_attempts": attempts,
        "checks": [check.as_dict() for check in checks],
    }


def _print_checks(checks: list[Check]) -> None:
    for check in checks:
        state = "OK" if check.ok else ("WARN" if not check.critical else "FAIL")
        print(f"[{state:4}] {check.name}: {check.detail}")


def _write_runner_config(path: Path, config: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(config, sort_keys=False, allow_unicode=True, width=120),
        encoding="utf-8",
    )


def _find_resume_path(explicit: str | bool, jobs_dir: Path, job_name: str | None) -> Path:
    if isinstance(explicit, str) and explicit:
        path = Path(explicit).expanduser()
    elif job_name:
        path = jobs_dir / job_name
    else:
        raise RunnerError("--resume needs a job path or --job-name")
    if not (path / "config.json").is_file():
        raise RunnerError(f"Not a Harbor job directory: {path}")
    return path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True, choices=("deepseek", "bailian"), help="fixed model route for this job")
    parser.add_argument("--tasks", action="append", default=None, metavar="NAMES", help="comma-separated task names, or all")
    parser.add_argument("--limit", type=int, default=None, help="run only the first N selected tasks")
    parser.add_argument("--concurrency", type=int, default=1, help="concurrent Harbor trials (default: 1)")
    parser.add_argument("--attempts", type=int, default=1, help="attempts per trial (default: 1)")
    parser.add_argument("--jobs-dir", type=Path, default=DEFAULT_JOBS_DIR, help="Harbor jobs directory")
    parser.add_argument("--job-name", default=None, help="job name (default: timestamp)")
    parser.add_argument("--resume", nargs="?", const=True, default=False, metavar="JOB_PATH", help="resume an existing job")
    parser.add_argument("--dry-run", action="store_true", help="run preflight and print the plan without starting Harbor")
    parser.add_argument("--check-api", action=argparse.BooleanOptionalAction, default=True, help="check model endpoint connectivity")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="base Harbor YAML")
    parser.add_argument("--cached-input-price", type=float, default=None, help="USD per million cached input tokens")
    parser.add_argument("--input-price", type=float, default=None, help="USD per million non-cached input tokens")
    parser.add_argument("--output-price", type=float, default=None, help="USD per million output tokens")
    parser.add_argument("--quiet", action="store_true", help="suppress Harbor trial progress")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.concurrency < 1:
            raise RunnerError("--concurrency must be at least 1")
        if args.attempts < 1:
            raise RunnerError("--attempts must be at least 1")
        catalog_config, catalog, _scope = load_catalog(args.config)
        route = resolve_route(args.provider, dict(os.environ), {
            "cached_input": args.cached_input_price,
            "input": args.input_price,
            "output": args.output_price,
        })
        jobs_dir = args.jobs_dir.expanduser().resolve()
        jobs_dir.mkdir(parents=True, exist_ok=True)

        resume = bool(args.resume)
        if resume:
            job_path = _find_resume_path(args.resume, jobs_dir, args.job_name)
            job_name = job_path.name
            config = _load_json(job_path / "config.json", default={})
            if not isinstance(config, dict):
                raise RunnerError(f"Could not read job config: {job_path / 'config.json'}")
            tasks = tasks_from_job_config(config)
            unknown = sorted(set(tasks) - set(catalog))
            if unknown:
                raise RunnerError(f"Resume job contains unknown tasks: {unknown}")
            concurrency = config.get("n_concurrent_trials", args.concurrency)
            attempts = config.get("n_attempts", args.attempts)
            if type(concurrency) is not int or concurrency < 1:
                concurrency = args.concurrency
            if type(attempts) is not int or attempts < 1:
                attempts = args.attempts
            config_path = job_path / "config.json"
            if args.jobs_dir == DEFAULT_JOBS_DIR:
                jobs_dir = job_path.parent
        else:
            tasks = select_tasks(catalog, args.tasks, args.limit)
            concurrency, attempts = args.concurrency, args.attempts
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            job_name = args.job_name or f"tb21-{route.provider}-{stamp}"
            if not JOB_NAME_RE.fullmatch(job_name):
                raise RunnerError("--job-name may only contain letters, digits, dot, underscore and dash")
            job_path = jobs_dir / job_name
            if job_path.exists():
                raise RunnerError(f"Job directory already exists: {job_path}")
            config = build_job_config(catalog_config, tasks, jobs_dir, concurrency, attempts)
            config_path = jobs_dir / ".runner" / f"{job_name}.yaml"
            _write_runner_config(config_path, config)

        checks = preflight(
            repo=REPO_ROOT, jobs_dir=jobs_dir, tasks=tasks, catalog=catalog, route=route,
            check_api=args.check_api,
        )
        _print_checks(checks)
        manifest = build_manifest(
            route=route, tasks=tasks, job_name=job_name, job_path=job_path, config_path=config_path,
            config=config, concurrency=concurrency, attempts=attempts, checks=checks,
            dry_run=args.dry_run, resume=resume,
        )

        failed = [check for check in checks if not check.ok and check.critical]
        if args.dry_run:
            preview = jobs_dir / ".runner" / f"{job_name}.manifest.json"
            preview.parent.mkdir(parents=True, exist_ok=True)
            preview.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"\nDry run: {len(tasks)} task(s), job would be {job_path}")
            print(f"Manifest: {preview}")
            return 1 if failed else 0
        if failed:
            raise RunnerError("Preflight failed; Harbor was not started")

        child_env = apply_route_env(dict(os.environ), route)
        harbor = _harbor_command()
        if resume:
            command = [harbor, "jobs", "resume", "--job-path", str(job_path), "--yes"]
        else:
            command = [
                harbor, "run", "--config", str(config_path), "--job-name", job_name,
                "--jobs-dir", str(jobs_dir), "--yes",
            ]
            if args.quiet:
                command.append("--quiet")
        print(f"\nRunning: {' '.join(command)}", flush=True)
        completed = subprocess.run(command, cwd=PYTHON_ROOT, env=child_env).returncode

        result = aggregate(job_path, route.tariff)
        write_reports(job_path, manifest, result)
        print(f"\nHarbor exit code: {completed}")
        print(f"Pass@1: {_format(result['pass_at_1'], 4)} ({result['n_passed']}/{result['n_valid']})")
        print(f"Estimated cost: {_format(result['estimated_cost_usd'], 4)} USD")
        print(f"Reports: {job_path}")
        return completed
    except RunnerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())