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
RESOURCES_PATH = PYTHON_ROOT / "src/mcode/evaluation/terminal_bench/task_resources.json"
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
# The published list prices are CNY 0.04 / 2.00 / 8.00 per million tokens.
# They are converted here at 7.07 CNY/USD and rounded to three decimals.
# Peak rates are used so the estimate is conservative.
BAILIAN_CNY_TARIFF = {"cached_input": 0.04, "input": 2.0, "output": 8.0}
BAILIAN_USD_CNY_RATE = 7.07
BAILIAN_PRICE_AS_OF = "2026-12-05"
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
    tariff_source: str | None = None
    tariff_note: str | None = None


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


def load_task_resources(path: Path = RESOURCES_PATH) -> dict[str, dict[str, Any]]:
    """Load the reviewed per-task memory, storage and CPU requirements."""
    doc = _load_json(path, default={})
    tasks = doc.get("tasks") if isinstance(doc, dict) else None
    if not isinstance(tasks, dict):
        raise RunnerError(f"Could not read task resources from {path}")
    return {
        str(name): entry for name, entry in tasks.items()
        if isinstance(entry, dict)
    }


def resource_requirement(
    tasks: list[str], resources: dict[str, dict[str, Any]], concurrency: int,
) -> tuple[int, int]:
    """Return (memory_mb, storage_mb) for the selected tasks and concurrency."""
    missing = sorted(set(tasks) - set(resources))
    if missing:
        raise RunnerError(f"No resource metadata for tasks: {missing}")
    for name in tasks:
        entry = resources[name]
        for field in ("memory_mb", "storage_mb", "cpus"):
            value = entry.get(field)
            if type(value) is not int or value <= 0:
                raise RunnerError(f"Invalid {field} for task {name!r}: {value!r}")
    memory = sorted(resources[name]["memory_mb"] for name in tasks)
    storage = sorted(resources[name]["storage_mb"] for name in tasks)
    if concurrency < 1:
        raise RunnerError("--concurrency must be at least 1")
    # Up to N trials may run at once; summing the N largest is conservative.
    memory_required = sum(memory[-concurrency:]) if concurrency < len(memory) else sum(memory)
    storage_required = sum(storage[-concurrency:]) if concurrency < len(storage) else sum(storage)
    return memory_required, storage_required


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


def _is_bailian_beijing_endpoint(base_url: str) -> bool:
    """Match only the documented Beijing endpoints used by the built-in price."""
    host = (urlsplit(base_url).hostname or "").lower()
    return host == "dashscope.aliyuncs.com" or ".cn-beijing." in host


def _default_tariff(provider: str, base_url: str, model: str) -> tuple[Tariff | None, str | None, str | None]:
    """Return a tariff only when the model and endpoint match its price table."""
    if provider == "deepseek" and base_url.rstrip("/") == OFFICIAL_BASE_URL:
        return OFFICIAL_TARIFF, "builtin", "DeepSeek official peak price in USD per million tokens."
    if (
        provider == "bailian"
        and model == BAILIAN_DEFAULT_MODEL
        and _is_bailian_beijing_endpoint(base_url)
    ):
        return (
            BAILIAN_TARIFF,
            "builtin",
            "Bailian Beijing peak list price: CNY 0.04 / 2.00 / 8.00 per million tokens, "
            f"converted at {BAILIAN_USD_CNY_RATE} CNY/USD on {BAILIAN_PRICE_AS_OF}.",
        )
    return None, None, None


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
    else:
        raise RunnerError(f"Unknown provider: {provider}")

    tariff, tariff_source, tariff_note = _default_tariff(provider, base_url, model)
    values = (price_args.get("cached_input"), price_args.get("input"), price_args.get("output"))
    supplied = [value for value in values if value is not None]
    if supplied:
        if len(supplied) != 3:
            raise RunnerError("Set all three of --cached-input-price, --input-price and --output-price")
        if any(value < 0 for value in supplied):
            raise RunnerError("Token prices cannot be negative")
        tariff = Tariff(*supplied)
        tariff_source = "override"
        tariff_note = "Explicit USD per million token prices supplied on the command line."
    if tariff is None:
        raise RunnerError(
            "No built-in price matches this model and endpoint; set all three of "
            "--cached-input-price, --input-price and --output-price"
        )
    return Route(
        provider=provider, model=model, model_label=f"deepseek/{model}",
        base_url=base_url, api_key=api_key, env_overrides=overrides, tariff=tariff,
        tariff_source=tariff_source, tariff_note=tariff_note,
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


def _memory_info() -> dict[str, float | None]:
    try:
        fields = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition(":")
            fields[key] = int(value.split()[0]) if value.split() else 0
        return {
            "total_gib": fields.get("MemTotal", 0) / 1024 / 1024,
            "available_gib": fields.get("MemAvailable", 0) / 1024 / 1024,
            "swap_free_gib": fields.get("SwapFree", 0) / 1024 / 1024,
        }
    except (OSError, ValueError):
        return {"total_gib": None, "available_gib": None, "swap_free_gib": None}


def _docker_memory_gib(docker: str) -> float | None:
    try:
        result = subprocess.run(
            [docker, "info", "--format", "{{.MemTotal}}"],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            return None
        return int(result.stdout.strip()) / 1024**3
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _model_list_check(payload: Any, model: str, status_code: int) -> tuple[bool, str]:
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        return False, f"HTTP {status_code}, model list is empty"
    model_ids = {
        str(item.get("id", "")).removeprefix("models/")
        for item in items if isinstance(item, dict) and item.get("id")
    }
    if model not in model_ids:
        return False, f"HTTP {status_code}, requested model {model!r} is not listed"
    return True, f"HTTP {status_code}, model {model!r} listed among {len(model_ids)} model(s)"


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
        ok, detail = _model_list_check(payload, route.model, response.status_code)
        return Check("api_connectivity", ok, detail)
    except Exception as exc:  # noqa: BLE001 - report the transport failure without leaking credentials
        return Check("api_connectivity", False, f"{type(exc).__name__}: {exc}")


def preflight(
    *, repo: Path, jobs_dir: Path, tasks: list[str], catalog: list[str], route: Route,
    resources: dict[str, dict[str, Any]], concurrency: int, check_api: bool,
) -> list[Check]:
    checks: list[Check] = []
    sha, dirty = _git_state(repo)
    checks.append(Check("git_sha", not sha.startswith("unavailable"), sha, critical=True))
    checks.append(Check("git_clean", not dirty, "dirty working tree" if dirty else "clean", critical=False))

    memory_mb, storage_mb = resource_requirement(tasks, resources, concurrency)
    memory_required = memory_mb / 1024 + 1.0
    storage_required = storage_mb / 1024 + 5.0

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
        docker_memory = _docker_memory_gib(docker)
        checks.append(Check(
            "docker_memory",
            docker_memory is not None and docker_memory >= memory_required,
            "unknown" if docker_memory is None else (
                f"{docker_memory:.2f} GiB total, {memory_required:.2f} GiB required "
                "by selected tasks plus 1 GiB margin"
            ),
            critical=True,
        ))

    memory = _memory_info()
    available = memory["available_gib"]
    swap_free = memory["swap_free_gib"]
    if available is None or swap_free is None:
        checks.append(Check("memory", False, "available memory is unknown", critical=True))
    else:
        usable = available + swap_free
        checks.append(Check(
            "memory",
            usable >= memory_required,
            f"{usable:.2f} GiB available including swap, {memory_required:.2f} GiB required "
            "by selected tasks plus 1 GiB margin",
            critical=False,
        ))
    try:
        free = shutil.disk_usage(jobs_dir).free / 1024**3
    except OSError as exc:
        free = None
        detail = str(exc)
    else:
        detail = f"{free:.1f} GiB free, {storage_required:.1f} GiB required plus 5 GiB margin"
    checks.append(Check(
        "disk", free is not None and free >= storage_required, detail,
        critical=True,
    ))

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
    usage_complete = metrics.get("usage_complete")
    usage_complete = usage_complete if isinstance(usage_complete, bool) else None
    cost = tariff.estimate(non_cached, cached, output) if tariff else None
    if cost is None:
        cost_kind = "unavailable"
    elif usage_complete is True:
        cost_kind = "complete"
    else:
        cost_kind = "lower_bound"
    return {
        "task": result.get("task_name") or trial_dir.name.split("__", 1)[0],
        "trial": result.get("trial_name") or trial_dir.name,
        "started_at": result.get("started_at"),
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
        "usage_complete": usage_complete,
        "cost_kind": cost_kind,
        "cost_is_lower_bound": cost_kind == "lower_bound",
        "estimated_cost_usd": cost,
        "trial_dir": str(trial_dir),
    }


def _sum_optional(values: list[Any]) -> int | float | None:
    numbers = [value for value in values if type(value) in (int, float)]
    return sum(numbers) if numbers else None


def _first_trial_per_task(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the earliest trial per task so Pass@1 is not diluted by extra attempts."""
    first: dict[str, dict[str, Any]] = {}
    ordered = sorted(
        rows,
        key=lambda row: (str(row["task"]), str(row.get("started_at") or ""), str(row["trial"])),
    )
    for row in ordered:
        first.setdefault(str(row["task"]), row)
    return sorted(first.values(), key=lambda row: str(row["task"]))


def aggregate(job_path: Path, tariff: Tariff | None) -> dict[str, Any]:
    trial_dirs = sorted(path.parent for path in job_path.glob("*/result.json") if path.parent != job_path)
    rows = [trial_row(path, tariff) for path in trial_dirs]
    first_rows = _first_trial_per_task(rows)
    valid = [row for row in rows if row["reward"] is not None and row["reward_valid"] is not False]
    passed = [row for row in valid if row["passed"]]
    valid_first = [
        row for row in first_rows
        if row["reward"] is not None and row["reward_valid"] is not False
    ]
    passed_first = [row for row in valid_first if row["passed"]]
    exceptions = Counter(row["exception_type"] for row in rows if row["exception_type"])
    missing_usage = sum(
        row["usage_missing_attempts"] for row in rows if type(row["usage_missing_attempts"]) is int
    )

    complete_rows = [row for row in rows if row["cost_kind"] == "complete"]
    complete_passed = [row for row in passed if row["cost_kind"] == "complete"]
    all_complete = bool(rows) and len(complete_rows) == len(rows)
    all_passed_complete = bool(passed) and len(complete_passed) == len(passed)
    known_cost = _sum_optional([row["estimated_cost_usd"] for row in rows])
    complete_cost = _sum_optional([row["estimated_cost_usd"] for row in complete_rows])
    known_success_cost = _sum_optional([row["estimated_cost_usd"] for row in passed])
    complete_success_cost = _sum_optional([row["estimated_cost_usd"] for row in complete_passed])
    if known_cost is None:
        cost_status = "unavailable"
    elif all_complete:
        cost_status = "complete"
    else:
        cost_status = "lower_bound"

    token_totals = {
        key: _sum_optional([row[key] for row in rows])
        for key in ("input_tokens_non_cached", "cache_read_tokens", "output_tokens")
    }
    return {
        "schema_version": 2,
        "generated_at": _utc_now(),
        "job_path": str(job_path),
        "n_trials": len(rows),
        "n_tasks": len(first_rows),
        "n_duplicate_trials": len(rows) - len(first_rows),
        "n_valid": len(valid),
        "n_passed": len(passed),
        "n_failed": len(valid) - len(passed),
        "n_invalid": len(rows) - len(valid),
        "n_valid_first": len(valid_first),
        "n_passed_first": len(passed_first),
        "n_usage_complete": sum(row["usage_complete"] is True for row in rows),
        "n_usage_incomplete": sum(row["usage_complete"] is False for row in rows),
        "n_usage_unknown": sum(row["usage_complete"] is None for row in rows),
        "pass_at_1": len(passed_first) / len(valid_first) if valid_first else None,
        "pass_at_1_basis": "first trial per task",
        "mean_reward": (
            _sum_optional([row["reward"] for row in valid_first]) / len(valid_first)
            if valid_first else None
        ),
        "exception_types": dict(exceptions),
        "token_totals": token_totals,
        "usage_missing_attempts": missing_usage,
        "cost_kind": "estimate",
        "cost_status": cost_status,
        "cost_complete": all_complete,
        "estimated_cost_usd": complete_cost if all_complete else None,
        "known_cost_subtotal_usd": known_cost,
        "complete_usage_cost_usd": complete_cost,
        "successful_estimated_cost_usd": complete_success_cost if all_passed_complete else None,
        "successful_known_cost_subtotal_usd": known_success_cost,
        "complete_usage_successful_cost_usd": complete_success_cost,
        "estimated_cost_per_success_usd": (
            complete_success_cost / len(passed) if all_passed_complete and complete_success_cost is not None else None
        ),
        "known_cost_per_success_subtotal_usd": (
            known_success_cost / len(passed) if passed and known_success_cost is not None else None
        ),
        "actual_cost_usd": None,
        "tariff_usd_per_million": (
            {"cached_input": tariff.cached_input, "input": tariff.input, "output": tariff.output}
            if tariff else None
        ),
        "cost_note": (
            "Estimated from local token prices, not provider billing. "
            "estimated_cost_usd is null unless every trial has complete Usage; "
            "known_cost_subtotal_usd is a lower bound when Usage is incomplete."
        ),
        "tasks": rows,
    }


CSV_FIELDS = [
    "task", "trial", "started_at", "passed", "reward", "reward_valid", "exception_type", "run_status",
    "duration_seconds", "model_attempts", "retries", "tool_calls",
    "input_tokens_non_cached", "cache_read_tokens", "output_tokens",
    "usage_missing_attempts", "usage_complete", "cost_kind", "cost_is_lower_bound",
    "estimated_cost_usd", "trial_dir",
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
        f"- Trial 数: {result.get('n_trials')}，按首次 Trial 计的任务数: {result.get('n_tasks')}，重复 Trial: {result.get('n_duplicate_trials')}",
        f"- 有效 Trial: {result.get('n_valid')}，通过: {result.get('n_passed')}，未通过: {result.get('n_failed')}，无效: {result.get('n_invalid')}",
        f"- 首 Trial 有效: {result.get('n_valid_first')}，首 Trial 通过: {result.get('n_passed_first')}",
        f"- Pass@1: {_format(result.get('pass_at_1'), 4)}（每题首次 Trial）",
        f"- 平均 Reward: {_format(result.get('mean_reward'), 4)}",
        f"- Token：非缓存输入 {_format_int(tokens.get('input_tokens_non_cached'))}，缓存输入 {_format_int(tokens.get('cache_read_tokens'))}，输出 {_format_int(tokens.get('output_tokens'))}",
        f"- 估算总费用（Usage 完整）: {_format(result.get('estimated_cost_usd'), 4)} USD",
        f"- 已知费用小计（可能为下界）: {_format(result.get('known_cost_subtotal_usd'), 4)} USD",
        f"- 成功任务估算费用（Usage 完整）: {_format(result.get('successful_estimated_cost_usd'), 4)} USD",
        f"- 成功任务已知费用小计: {_format(result.get('successful_known_cost_subtotal_usd'), 4)} USD",
        f"- 每次成功估算成本（Usage 完整）: {_format(result.get('estimated_cost_per_success_usd'), 4)} USD",
        f"- 每次成功已知成本小计: {_format(result.get('known_cost_per_success_subtotal_usd'), 4)} USD",
        f"- 费用口径: {result.get('cost_status')}",
        f"- 缺失 Usage 的模型请求: {result.get('usage_missing_attempts')}",
        f"- Usage 完整 / 不完整 / 未知 Trial: {result.get('n_usage_complete')} / {result.get('n_usage_incomplete')} / {result.get('n_usage_unknown')}",
        "",
    ]
    if result.get("cost_status") != "complete":
        lines.append(
            "警告：并非所有 Trial 都有完整 Usage，`estimated_cost_usd` 等完整费用字段保持为空；"
            "已知费用小计只是下界，不能当作完整成本。"
        )
        lines.append("")
    if tariff:
        lines.append(
            f"费用按每百万 Token 估算：缓存输入 {tariff['cached_input']}、非缓存输入 {tariff['input']}、"
            f"输出 {tariff['output']} USD。该金额不是供应商实际账单。"
        )
        if manifest.get("tariff_source"):
            lines.append(f"价格来源: {manifest.get('tariff_source')}。{manifest.get('tariff_note') or ''}")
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
    lines.append("| 任务 | Reward | 耗时(s) | 模型请求 | 重试 | 工具调用 | 费用 |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in result["tasks"]:
        cost = _format(row["estimated_cost_usd"], 4)
        if row.get("cost_is_lower_bound"):
            cost += "（下界）"
        lines.append(
            f"| `{row['task']}` | {_format(row['reward'], 3)} | {_format(row['duration_seconds'], 1)} | "
            f"{_format(row['model_attempts'])} | {_format(row['retries'])} | {_format(row['tool_calls'])} | "
            f"{cost} |"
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
    generated_at = _utc_now()
    return {
        "schema_version": 2,
        "created_at": generated_at,
        "generated_at": generated_at,
        "updated_at": generated_at,
        "runner_sha256": _sha256(Path(__file__)),
        "harbor_version": _harbor_version(),
        "git_sha": sha,
        "git_dirty": dirty,
        "dry_run": dry_run,
        "resume": resume,
        "resume_count": 0,
        "resume_history": [],
        "provider": route.provider,
        "model": route.model,
        "model_label": route.model_label,
        "base_url": route.base_url,
        "credential_present": bool(route.api_key),
        "tariff_source": route.tariff_source,
        "tariff_note": route.tariff_note,
        "tariff_usd_per_million": (
            {"cached_input": route.tariff.cached_input, "input": route.tariff.input, "output": route.tariff.output}
            if route.tariff else None
        ),
        "tariff_cny_per_million": (
            dict(BAILIAN_CNY_TARIFF)
            if route.provider == "bailian" and route.tariff_source == "builtin" else None
        ),
        "usd_cny_rate": BAILIAN_USD_CNY_RATE if route.provider == "bailian" else None,
        "price_as_of": BAILIAN_PRICE_AS_OF if route.provider == "bailian" else None,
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


IMMUTABLE_MANIFEST_FIELDS = (
    "provider", "model", "model_label", "base_url", "git_sha", "config_sha256",
    "dataset", "dataset_ref", "tasks", "n_tasks", "job_name", "job_path",
)


def _original_manifest(job_path: Path, jobs_dir: Path) -> tuple[dict[str, Any] | None, Path | None]:
    candidates = [
        job_path / "run_manifest.json",
        jobs_dir / ".runner" / f"{job_path.name}.manifest.json",
    ]
    for path in candidates:
        data = _load_json(path, default=None)
        if isinstance(data, dict):
            return data, path
    return None, None


def validate_resume_manifest(
    original: dict[str, Any], route: Route, tasks: list[str], source: Path | None,
) -> None:
    """Refuse to resume a job with a different model route or task set."""
    label = f" ({source})" if source else ""
    provider = original.get("provider")
    model = original.get("model")
    base_url = original.get("base_url")
    if not provider or not model or not base_url:
        raise RunnerError(f"Resume manifest has no route identity{label}; refusing to guess the original route")
    if provider != route.provider:
        raise RunnerError(
            f"Resume route mismatch{label}: original provider={provider}, requested provider={route.provider}"
        )
    if model != route.model:
        raise RunnerError(
            f"Resume route mismatch{label}: original model={model}, requested model={route.model}"
        )
    if base_url.rstrip("/") != route.base_url.rstrip("/"):
        raise RunnerError(
            f"Resume route mismatch{label}: original base_url={base_url}, requested base_url={route.base_url}"
        )
    original_tasks = original.get("tasks")
    if not isinstance(original_tasks, list) or original_tasks != tasks:
        raise RunnerError(f"Resume task list differs from the original manifest{label}")


def merge_resume_manifest(
    original: dict[str, Any], current: dict[str, Any], checks: list[Check],
) -> dict[str, Any]:
    """Preserve initial identity and append exactly one recovery record."""
    manifest = dict(current)
    for field in IMMUTABLE_MANIFEST_FIELDS:
        if field in original:
            manifest[field] = original[field]
    created_at = original.get("created_at") or original.get("generated_at")
    if created_at:
        manifest["created_at"] = created_at
        manifest["generated_at"] = created_at
    history = original.get("resume_history")
    history = list(history) if isinstance(history, list) else []
    entry = {
        "at": _utc_now(),
        "provider": current.get("provider"),
        "model": current.get("model"),
        "base_url": current.get("base_url"),
        "git_sha": current.get("git_sha"),
        "git_dirty": current.get("git_dirty"),
        "runner_sha256": current.get("runner_sha256"),
        "previous_harbor_exit_code": original.get("harbor_exit_code"),
        "previous_run_finished_at": original.get("run_finished_at"),
        "checks": [check.as_dict() for check in checks],
    }
    history.append(entry)
    manifest["resume"] = True
    manifest["resume_count"] = len(history)
    manifest["resume_history"] = history
    manifest["updated_at"] = _utc_now()
    return manifest


def persist_manifest(
    manifest: dict[str, Any], job_path: Path, jobs_dir: Path, *, write_job: bool,
    runner_filename: str | None = None,
) -> Path:
    """Persist a manifest before and after Harbor so an interruption stays auditable."""
    runner_path = jobs_dir / ".runner" / (runner_filename or f"{job_path.name}.manifest.json")
    runner_path.parent.mkdir(parents=True, exist_ok=True)
    runner_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8",
    )
    if write_job:
        job_path.mkdir(parents=True, exist_ok=True)
        (job_path / "run_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        return job_path / "run_manifest.json"
    return runner_path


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
    parser.add_argument("--attempts", type=int, default=1, help="formal Pass@1 requires 1")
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
        if args.attempts != 1:
            raise RunnerError("Formal Pass@1 requires --attempts 1; multiple attempts are not supported")
        catalog_config, catalog, _scope = load_catalog(args.config)
        resources = load_task_resources()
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
            if args.jobs_dir == DEFAULT_JOBS_DIR:
                jobs_dir = job_path.parent
            original, original_source = _original_manifest(job_path, jobs_dir)
            if original is None:
                raise RunnerError(
                    f"Resume requires the original run_manifest.json; none found for {job_path}"
                )
            config = _load_json(job_path / "config.json", default={})
            if not isinstance(config, dict):
                raise RunnerError(f"Could not read job config: {job_path / 'config.json'}")
            tasks = tasks_from_job_config(config)
            unknown = sorted(set(tasks) - set(catalog))
            if unknown:
                raise RunnerError(f"Resume job contains unknown tasks: {unknown}")
            validate_resume_manifest(original, route, tasks, original_source)
            concurrency = config.get("n_concurrent_trials", args.concurrency)
            if type(concurrency) is not int or concurrency < 1:
                concurrency = args.concurrency
            config_attempts = config.get("n_attempts", 1)
            if config_attempts != 1:
                raise RunnerError(
                    "Cannot resume a job with n_attempts != 1; formal Pass@1 requires one attempt per task"
                )
            attempts = 1
            config_path = job_path / "config.json"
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
            resources=resources, concurrency=concurrency, check_api=args.check_api,
        )
        _print_checks(checks)
        manifest = build_manifest(
            route=route, tasks=tasks, job_name=job_name, job_path=job_path, config_path=config_path,
            config=config, concurrency=concurrency, attempts=attempts, checks=checks,
            dry_run=args.dry_run, resume=resume,
        )
        if resume and not args.dry_run:
            manifest = merge_resume_manifest(original, manifest, checks)

        failed = [check for check in checks if not check.ok and check.critical]
        if args.dry_run:
            preview_name = f"{job_name}.resume-preview.json" if resume else None
            preview = persist_manifest(
                manifest, job_path, jobs_dir, write_job=False, runner_filename=preview_name,
            )
            print(f"\nDry run: {len(tasks)} task(s), job would be {job_path}")
            print(f"Manifest: {preview}")
            return 1 if failed else 0
        if failed:
            raise RunnerError("Preflight failed; Harbor was not started")

        # Persist the immutable route and task identity before Harbor starts.
        # A new job's directory belongs to Harbor, so the pre-run copy lives in .runner.
        persist_manifest(manifest, job_path, jobs_dir, write_job=resume)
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

        manifest["harbor_exit_code"] = completed
        manifest["run_finished_at"] = _utc_now()
        manifest["updated_at"] = manifest["run_finished_at"]
        result = aggregate(job_path, route.tariff)
        write_reports(job_path, manifest, result)
        persist_manifest(manifest, job_path, jobs_dir, write_job=True)
        print(f"\nHarbor exit code: {completed}")
        print(f"Pass@1: {_format(result['pass_at_1'], 4)} ({result['n_passed_first']}/{result['n_valid_first']})")
        print(f"Estimated cost (complete usage only): {_format(result['estimated_cost_usd'], 4)} USD")
        print(f"Known cost subtotal: {_format(result['known_cost_subtotal_usd'], 4)} USD")
        print(f"Reports: {job_path}")
        return completed
    except RunnerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())