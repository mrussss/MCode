# TB2.1 Recovery Run Setup

Date: 2026-12-05 (UTC)
Base commit: 24ec62e45f02ff7275465f902df904f8291e07cd (repo clean; no core changes)
Route: Alibaba Bailian Beijing, deepseek-v4.1-flash-1017, context 1,000,000, output 65,536
Runner: Harbor 0.27.0, official Verifier, Pass@1, 1 attempt, retry 0

## Why full reruns for E tasks

Harbor `trial regrade` can replay only tasks with a separately declared verifier
environment and recorded verifier artifacts. All affected tasks use
`VerifierEnvironmentMode.SHARED` and declare no artifacts. The original
containers no longer exist and no `/app` snapshot was recorded. Verifier-only
replay is therefore impossible with Harbor 0.27.0. Per the approved fallback,
the three pure VerifierTimeout tasks are rerun end-to-end with expanded limits.

## Jobs (launched after current fallback job reaches a terminal state)

Order and concurrency:

1. `d-query-optimize`, c1, original limits 900/1800
2. `a-compile`, c1, agent 10800, verifier 7200
3. `a-torch-tensor`, c1, agent 10800, verifier 3600
4. `e-torch-pipeline`, c1, agent 2700, verifier 3600
5. `e-verifier-triple`, c3, tasks:
   - mteb-retrieve: 5400/5400
   - pytorch-model-recovery: 2700/3600
   - pytorch-model-cli: 2700/3600

The three 2 GB E tasks are run concurrently, matching their original low-memory
concurrency-3 execution. The 8 GB and 4 GB jobs run alone.

## Input repairs

- compile-compcert: only `tests/test.sh` changed. `uv` is downloaded directly
  from GitHub over HTTP/1.1 with retries and installed to `/usr/local/bin`,
  replacing the failing HTTP/2 installer path. Verifier tests and semantics are
  unchanged. Diff: `compile-verifier-uv.diff`.
- query-optimize: original instruction is preserved in the Harbor cache and
  copied unchanged except for trimming leading/trailing whitespace. Original
  SHA256 `473e12d...`, normalized SHA256 `805bd063...`; normalized text equals
  `original.strip()`. Only the isolated runtime scope hash was updated.
  `agent.py` is unchanged. Evidence: `query-optimize-instruction.txt` and
  `query-optimize-task-scope.diff`.
- Timeout changes are confined to local task copies. Diff: `recovery-timeouts.diff`.

## Scripts

- `ops/run_recovery_jobs.py` waits for the current job and launches the five
  recovery jobs sequentially. It never retries a failed task automatically.
- `ops/start_recovery.sh` loads the private Bailian env, sets the 1M context,
  prepends the isolated runtime, and starts the orchestrator.
- `ops/recovery_configs/*.yaml` hold per-group Harbor configs with local task
  paths, retry 0, one attempt, and official Verifier.
- tmux session: `tb21-recovery`. Console log: `ops/logs/recovery_console.log`.

## Evidence preservation

All original trial/job directories are left untouched. Each recovery job gets a
new unique job directory under `formal/`. The orchestrator appends job paths and
final stats to `ops/recovery_evidence/recovery-jobs-run.txt`.