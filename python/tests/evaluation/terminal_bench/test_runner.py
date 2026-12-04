import json
import subprocess
from pathlib import Path

import pytest

from scripts import terminal_bench_runner as runner
from scripts.terminal_bench_runner import (
    BAILIAN_TARIFF,
    OFFICIAL_TARIFF,
    RunnerError,
    Tariff,
    _model_list_check,
    aggregate,
    apply_route_env,
    build_job_config,
    load_catalog,
    load_task_resources,
    main,
    merge_resume_manifest,
    persist_manifest,
    resolve_route,
    resource_requirement,
    select_tasks,
    validate_resume_manifest,
    write_reports,
)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")


def _trial(
    job: Path, name: str, *, reward: float | None, reward_valid: bool | None,
    non_cached: int = 0, cached: int = 0, output: int = 0, exception: str | None = None,
    usage_complete: bool | None = True, started_at: str = "2026-12-04T10:00:00Z",
) -> None:
    trial = job / name
    result = {
        "task_name": f"terminal-bench/{name.split('__', 1)[0]}",
        "trial_name": name,
        "reward_valid": reward_valid,
        "started_at": started_at,
        "finished_at": "2026-12-04T10:01:40Z",
        "verifier_result": {"rewards": {"reward": reward}} if reward is not None else None,
        "exception_info": {"type": exception} if exception else None,
        "agent_result": {},
    }
    _write_json(trial / "result.json", result)
    metrics = {
        "run_status": "completed",
        "model_attempts": 3,
        "retries": 1,
        "usage_missing_attempts": 0 if usage_complete is True else 2,
        "total_usage": {
            "prompt_tokens_non_cached": non_cached,
            "cache_read_tokens": cached,
            "completion_tokens": output,
        },
        "tools": {"tool_calls": 4},
    }
    if usage_complete is not None:
        metrics["usage_complete"] = usage_complete
    _write_json(trial / "agent" / "mcode" / "metrics.json", metrics)


def test_load_catalog_covers_all_89_reviewed_tasks():
    config, catalog, scope = load_catalog()
    assert len(catalog) == len(scope) == 89
    assert not any("excluded" in entry for entry in scope.values())
    assert config["datasets"][0]["task_names"] == [f"terminal-bench/{name}" for name in catalog]


def test_task_resources_cover_all_tasks_and_scale_with_concurrency():
    _config, catalog, _scope = load_catalog()
    resources = load_task_resources()
    assert set(resources) == set(catalog)
    memory, storage = resource_requirement(["torch-tensor-parallelism"], resources, 1)
    assert (memory, storage) == (8192, 10240)
    memory, _storage = resource_requirement(["torch-tensor-parallelism", "kv-store-grpc"], resources, 2)
    assert memory == 8192 + 2048
    with pytest.raises(RunnerError, match="No resource metadata"):
        resource_requirement(["missing"], resources, 1)
    with pytest.raises(RunnerError, match="Invalid memory_mb"):
        resource_requirement(
            ["alpha"], {"alpha": {"memory_mb": 0, "storage_mb": 1, "cpus": 1}}, 1,
        )


def test_api_model_list_requires_the_requested_model():
    ok, detail = _model_list_check({"data": []}, "deepseek-flash", 200)
    assert not ok and "empty" in detail
    ok, detail = _model_list_check({"data": [{"id": "other"}]}, "deepseek-flash", 200)
    assert not ok and "not listed" in detail
    ok, detail = _model_list_check({"data": [{"id": "models/deepseek-flash"}]}, "deepseek-flash", 200)
    assert ok and "listed" in detail


def test_resume_manifest_preserves_identity_and_appends_history():
    route = resolve_route("deepseek", {"DEEPSEEK_API_KEY": "secret"}, {
        "cached_input": None, "input": None, "output": None,
    })
    original = {
        "created_at": "2026-12-04T10:00:00Z",
        "provider": "deepseek", "model": "deepseek-flash",
        "model_label": "deepseek/deepseek-flash", "base_url": "https://api.deepseek.com",
        "git_sha": "old-sha", "tasks": ["alpha"], "n_tasks": 1, "resume_history": [],
        "harbor_exit_code": 1, "run_finished_at": "2026-12-04T10:02:00Z",
    }
    current = {
        "provider": "deepseek", "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com", "git_sha": "new-sha", "tasks": ["alpha"],
    }
    validate_resume_manifest(original, route, ["alpha"], None)
    merged = merge_resume_manifest(original, current, [])
    assert merged["git_sha"] == "old-sha"
    assert merged["created_at"] == original["created_at"]
    assert merged["resume_count"] == 1
    assert merged["resume_history"][0]["git_sha"] == "new-sha"
    assert merged["resume_history"][0]["previous_harbor_exit_code"] == 1

    with pytest.raises(RunnerError, match="provider"):
        validate_resume_manifest({**original, "provider": "bailian"}, route, ["alpha"], None)
    with pytest.raises(RunnerError, match="model"):
        validate_resume_manifest({**original, "model": "other-model"}, route, ["alpha"], None)
    with pytest.raises(RunnerError, match="base_url"):
        validate_resume_manifest({**original, "base_url": "https://other.test"}, route, ["alpha"], None)
    with pytest.raises(RunnerError, match="task list"):
        validate_resume_manifest(original, route, ["beta"], None)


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


def test_bailian_route_requires_https_and_binds_default_price_to_beijing():
    with pytest.raises(RunnerError, match="HTTPS"):
        resolve_route("bailian", {
            "MCODE_BASE_URL": "http://x.test", "MCODE_API_KEY": "secret",
        }, {"cached_input": None, "input": None, "output": None})
    route = resolve_route("bailian", {
        "MCODE_BASE_URL": "https://ws-test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        "MCODE_API_KEY": "secret",
    }, {"cached_input": None, "input": None, "output": None})
    assert route.model == "deepseek-v4.1-flash-1017"
    assert route.tariff == BAILIAN_TARIFF
    assert route.tariff_source == "builtin"
    assert BAILIAN_TARIFF == Tariff(0.006, 0.283, 1.131)
    with pytest.raises(RunnerError, match="No built-in price"):
        resolve_route("bailian", {
            "MCODE_BASE_URL": "https://provider.test/v1", "MCODE_API_KEY": "secret",
            "MCODE_WIRE_MODEL": "model-x",
        }, {"cached_input": None, "input": None, "output": None})
    with pytest.raises(RunnerError, match="No built-in price"):
        resolve_route("bailian", {
            "MCODE_BASE_URL": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
            "MCODE_API_KEY": "secret",
        }, {"cached_input": None, "input": None, "output": None})


def test_bailian_route_accepts_explicit_price_overrides():
    route = resolve_route("bailian", {
        "MCODE_BASE_URL": "https://provider.test/v1", "MCODE_API_KEY": "secret",
        "MCODE_WIRE_MODEL": "model-x",
    }, {"cached_input": 0.1, "input": 0.2, "output": 0.3})
    assert route.tariff == Tariff(0.1, 0.2, 0.3)
    assert route.tariff_source == "override"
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


def test_incomplete_usage_marks_cost_as_lower_bound(tmp_path):
    job = tmp_path / "job"
    _trial(job, "alpha__one", reward=1.0, reward_valid=True, non_cached=1000, cached=2000, output=500)
    _trial(
        job, "beta__two", reward=1.0, reward_valid=True,
        non_cached=2000, cached=0, output=1000, usage_complete=False,
    )
    result = aggregate(job, OFFICIAL_TARIFF)
    assert result["n_usage_complete"] == 1
    assert result["n_usage_incomplete"] == 1
    assert result["cost_status"] == "lower_bound"
    assert result["cost_complete"] is False
    assert result["estimated_cost_usd"] is None
    assert result["known_cost_subtotal_usd"] == pytest.approx(0.002712)
    assert result["successful_estimated_cost_usd"] is None
    assert result["estimated_cost_per_success_usd"] is None
    assert result["known_cost_per_success_subtotal_usd"] == pytest.approx(0.001356)


def test_pass_at_1_uses_first_trial_per_task(tmp_path):
    job = tmp_path / "job"
    _trial(job, "alpha__first", reward=0.0, reward_valid=True, started_at="2026-12-04T10:00:00Z")
    _trial(job, "alpha__second", reward=1.0, reward_valid=True, started_at="2026-12-04T11:00:00Z")
    result = aggregate(job, OFFICIAL_TARIFF)
    assert result["n_trials"] == 2
    assert result["n_tasks"] == 1
    assert result["n_duplicate_trials"] == 1
    assert result["n_passed"] == 1
    assert (result["n_passed_first"], result["n_valid_first"]) == (0, 1)
    assert result["pass_at_1"] == 0.0


def _resume_job(tmp_path: Path, *, provider: str = "bailian") -> tuple[Path, Path, dict]:
    jobs = tmp_path / "jobs"
    job = jobs / "existing-job"
    config = {
        "n_attempts": 1,
        "n_concurrent_trials": 1,
        "datasets": [{"task_names": ["terminal-bench/kv-store-grpc"]}],
    }
    _write_json(job / "config.json", config)
    manifest = {
        "created_at": "2026-12-04T10:00:00Z",
        "provider": provider,
        "model": "deepseek-v4.1-flash-1017" if provider == "bailian" else "deepseek-flash",
        "model_label": "deepseek/deepseek-v4.1-flash-1017" if provider == "bailian" else "deepseek/deepseek-flash",
        "base_url": "https://ws-test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1" if provider == "bailian" else "https://api.deepseek.com",
        "git_sha": "original-sha",
        "tasks": ["kv-store-grpc"],
        "n_tasks": 1,
        "resume_history": [],
    }
    return jobs, job, manifest


def test_resume_rejects_a_different_route_before_preflight(tmp_path, monkeypatch, capsys):
    jobs, job, original = _resume_job(tmp_path, provider="bailian")
    _write_json(job / "run_manifest.json", original)
    before = (job / "run_manifest.json").read_text(encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret")
    monkeypatch.delenv("MCODE_BASE_URL", raising=False)
    monkeypatch.delenv("MCODE_WIRE_MODEL", raising=False)

    code = main([
        "--provider", "deepseek", "--resume", str(job), "--jobs-dir", str(jobs),
        "--no-check-api",
    ])

    assert code == 2
    assert "Resume route mismatch" in capsys.readouterr().err
    assert (job / "run_manifest.json").read_text(encoding="utf-8") == before


def test_resume_dry_run_does_not_overwrite_the_original_manifest(tmp_path, monkeypatch):
    jobs, job, original = _resume_job(tmp_path, provider="deepseek")
    runner_manifest = jobs / ".runner" / "existing-job.manifest.json"
    _write_json(runner_manifest, original)
    before = runner_manifest.read_text(encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret")
    monkeypatch.delenv("MCODE_BASE_URL", raising=False)
    monkeypatch.delenv("MCODE_WIRE_MODEL", raising=False)
    monkeypatch.setattr(runner, "preflight", lambda **_kwargs: [])
    monkeypatch.setattr(runner, "_git_state", lambda _repo: ("sha", False))

    code = main([
        "--provider", "deepseek", "--resume", str(job), "--jobs-dir", str(jobs),
        "--dry-run", "--no-check-api",
    ])

    assert code == 0
    assert runner_manifest.read_text(encoding="utf-8") == before
    assert (jobs / ".runner" / "existing-job.resume-preview.json").is_file()


def test_initial_manifest_is_persisted_before_harbor_starts(tmp_path, monkeypatch):
    jobs = tmp_path / "jobs"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret")
    monkeypatch.delenv("MCODE_BASE_URL", raising=False)
    monkeypatch.delenv("MCODE_WIRE_MODEL", raising=False)
    monkeypatch.setattr(runner, "preflight", lambda **_kwargs: [])
    monkeypatch.setattr(runner, "_git_state", lambda _repo: ("sha", False))
    seen: dict[str, bool] = {}

    def fake_run(command, **_kwargs):
        if "run" in command and "--job-name" in command:
            name = command[command.index("--job-name") + 1]
            seen["manifest"] = (jobs / ".runner" / f"{name}.manifest.json").is_file()
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    code = main([
        "--provider", "deepseek", "--tasks", "kv-store-grpc", "--job-name", "new-job",
        "--jobs-dir", str(jobs), "--no-check-api",
    ])

    assert code == 0
    assert seen == {"manifest": True}
    assert (jobs / "new-job" / "run_manifest.json").is_file()