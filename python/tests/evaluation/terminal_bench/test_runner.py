import json
from pathlib import Path

import pytest

from scripts.terminal_bench_runner import (
    BAILIAN_TARIFF,
    OFFICIAL_TARIFF,
    RunnerError,
    Tariff,
    aggregate,
    apply_route_env,
    build_job_config,
    load_catalog,
    resolve_route,
    select_tasks,
    write_reports,
)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")


def _trial(
    job: Path, name: str, *, reward: float | None, reward_valid: bool | None,
    non_cached: int = 0, cached: int = 0, output: int = 0, exception: str | None = None,
) -> None:
    trial = job / name
    result = {
        "task_name": f"terminal-bench/{name.split('__', 1)[0]}",
        "trial_name": name,
        "reward_valid": reward_valid,
        "started_at": "2026-12-04T10:00:00Z",
        "finished_at": "2026-12-04T10:01:40Z",
        "verifier_result": {"rewards": {"reward": reward}} if reward is not None else None,
        "exception_info": {"type": exception} if exception else None,
        "agent_result": {},
    }
    _write_json(trial / "result.json", result)
    _write_json(trial / "agent" / "mcode" / "metrics.json", {
        "run_status": "completed",
        "model_attempts": 3,
        "retries": 1,
        "usage_missing_attempts": 0,
        "usage_complete": True,
        "total_usage": {
            "prompt_tokens_non_cached": non_cached,
            "cache_read_tokens": cached,
            "completion_tokens": output,
        },
        "tools": {"tool_calls": 4},
    })


def test_load_catalog_covers_all_89_reviewed_tasks():
    config, catalog, scope = load_catalog()
    assert len(catalog) == len(scope) == 89
    assert not any("excluded" in entry for entry in scope.values())
    assert config["datasets"][0]["task_names"] == [f"terminal-bench/{name}" for name in catalog]


def test_select_tasks_all_named_and_limit():
    catalog = ["alpha", "beta", "gamma"]
    assert select_tasks(catalog, None, None) == catalog
    assert select_tasks(catalog, ["all"], None) == catalog
    assert select_tasks(catalog, ["gamma,alpha"], None) == ["alpha", "gamma"]
    assert select_tasks(catalog, ["terminal-bench/beta"], 1) == ["beta"]
    with pytest.raises(RunnerError, match="Unknown"):
        select_tasks(catalog, ["missing"], None)
    with pytest.raises(RunnerError, match="at least 1"):
        select_tasks(catalog, None, 0)


def test_official_route_is_exclusive_and_priced():
    route = resolve_route("deepseek", {"DEEPSEEK_API_KEY": "secret"}, {
        "cached_input": None, "input": None, "output": None,
    })
    assert route.model_label == "deepseek/deepseek-flash"
    assert route.tariff == OFFICIAL_TARIFF
    child = apply_route_env({"MCODE_WIRE_MODEL": "x", "MCODE_BASE_URL": "https://x.test"}, route)
    assert "MCODE_WIRE_MODEL" not in child and "MCODE_BASE_URL" not in child
    with pytest.raises(RunnerError, match="MCODE_WIRE_MODEL"):
        resolve_route("deepseek", {"DEEPSEEK_API_KEY": "s", "MCODE_WIRE_MODEL": "x"}, {
            "cached_input": None, "input": None, "output": None,
        })
    with pytest.raises(RunnerError, match="MCODE_BASE_URL"):
        resolve_route("deepseek", {"DEEPSEEK_API_KEY": "s", "MCODE_BASE_URL": "https://x.test"}, {
            "cached_input": None, "input": None, "output": None,
        })


def test_bailian_route_requires_https_and_uses_default_prices():
    with pytest.raises(RunnerError, match="HTTPS"):
        resolve_route("bailian", {
            "MCODE_BASE_URL": "http://x.test", "MCODE_API_KEY": "secret",
        }, {"cached_input": None, "input": None, "output": None})
    route = resolve_route("bailian", {
        "MCODE_BASE_URL": "https://provider.test/v1", "MCODE_API_KEY": "secret",
        "MCODE_WIRE_MODEL": "model-x",
    }, {"cached_input": None, "input": None, "output": None})
    assert route.model == "model-x"
    assert route.tariff == BAILIAN_TARIFF
    assert BAILIAN_TARIFF == Tariff(0.006, 0.283, 1.131)


def test_bailian_route_accepts_explicit_price_overrides():
    route = resolve_route("bailian", {
        "MCODE_BASE_URL": "https://provider.test/v1", "MCODE_API_KEY": "secret",
    }, {"cached_input": 0.1, "input": 0.2, "output": 0.3})
    assert route.tariff == Tariff(0.1, 0.2, 0.3)
    with pytest.raises(RunnerError, match="all three"):
        resolve_route("bailian", {
            "MCODE_BASE_URL": "https://provider.test/v1", "MCODE_API_KEY": "secret",
        }, {"cached_input": 0.1, "input": None, "output": 0.3})


def test_build_job_config_fixes_tasks_and_serial_execution():
    base = {
        "jobs_dir": "old", "n_attempts": 9, "n_concurrent_trials": 9,
        "retry": {"max_retries": 9}, "datasets": [{"name": "d", "task_names": ["a", "b"]}],
    }
    config = build_job_config(base, ["a"], Path("/tmp/jobs"), 1, 1)
    assert config["jobs_dir"] == "/tmp/jobs"
    assert config["n_attempts"] == 1 and config["n_concurrent_trials"] == 1
    assert config["retry"]["max_retries"] == 0
    assert config["datasets"][0]["task_names"] == ["terminal-bench/a"]
    assert base["datasets"][0]["task_names"] == ["a", "b"]


def test_aggregate_and_reports(tmp_path):
    job = tmp_path / "job"
    _trial(job, "alpha__one", reward=1.0, reward_valid=True, non_cached=1000, cached=2000, output=500)
    _trial(job, "beta__two", reward=0.0, reward_valid=True, non_cached=2000, cached=0, output=1000)
    _trial(job, "gamma__three", reward=None, reward_valid=None, exception="AgentTimeoutError")
    result = aggregate(job, OFFICIAL_TARIFF)
    assert (result["n_trials"], result["n_valid"], result["n_passed"], result["n_invalid"]) == (3, 2, 1, 1)
    assert result["pass_at_1"] == 0.5 and result["mean_reward"] == 0.5
    assert result["exception_types"] == {"AgentTimeoutError": 1}
    assert result["estimated_cost_usd"] == pytest.approx(0.002712)
    assert result["successful_estimated_cost_usd"] == pytest.approx(0.000912)
    assert result["estimated_cost_per_success_usd"] == pytest.approx(0.000912)

    manifest = {"job_name": "job", "provider": "deepseek", "model": "deepseek-flash", "git_sha": "abc", "git_dirty": False}
    write_reports(job, manifest, result)
    assert (job / "run_manifest.json").is_file()
    assert (job / "cost_summary.json").is_file()
    assert (job / "task_results.csv").read_text(encoding="utf-8").count("\n") == 4
    summary = (job / "summary.md").read_text(encoding="utf-8")
    assert "Pass@1: 0.5000" in summary and "AgentTimeoutError" in summary