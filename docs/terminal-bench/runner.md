# Terminal-Bench 2.1 Runner 指南

`python/scripts/terminal_bench_runner.py` 是 Harbor 外层的轻量编排器，不重新实现 Harbor。它负责任务子集选择、单线路固定、启动前检查、Harbor 启动或恢复，以及结果、成本和 Markdown 汇总。

本指南用于启动新评测或恢复已有 Job。已有成绩的离线核验和原批次复现入口见[正式评测](README.md)。

## 使用方式

官方 DeepSeek 线路：

```bash
cd python
unset MCODE_WIRE_MODEL MCODE_BASE_URL
export DEEPSEEK_API_KEY=...
PYTHONPATH=src uv run --locked --group eval \
  python scripts/terminal_bench_runner.py --provider deepseek
```

百炼备用线路：

```bash
cd python
export MCODE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
export MCODE_API_KEY=...
export MCODE_WIRE_MODEL=deepseek-v4.1-flash-1017
PYTHONPATH=src uv run --locked --group eval \
  python scripts/terminal_bench_runner.py --provider bailian
```

单次 Job 只使用一条线路。Runner 会拒绝同时带有官方线路和备用线路特征的环境，避免运行中自动切换。任务范围始终来自 `task_scope.json`，两条线路都覆盖全部 89 项已复审任务。

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--provider deepseek\|bailian` | 必填。固定本次 Job 的模型线路。 |
| `--tasks all` | 默认。运行全部 89 项。 |
| `--tasks a,b,c` | 只运行指定任务；可重复传入，名称可带或不带 `terminal-bench/` 前缀。 |
| `--limit N` | 在所选任务中取前 N 项。 |
| `--concurrency N` | Harbor Trial 并发数，默认 1。 |
| `--attempts N` | 每题尝试次数。正式评测只接受 `1`；多尝试会使 Pass@1 口径失效，因此非 1 值会被拒绝。 |
| `--jobs-dir PATH` | Harbor 结果根目录，默认 `~/mcode-terminal-bench-2.1/formal`。 |
| `--job-name NAME` | 指定 Job 名；默认 `tb21-<provider>-<UTC 时间>`。 |
| `--dry-run` | 只做启动前检查和计划输出，不启动 Harbor。 |
| `--resume [JOB_PATH]` | 恢复已有 Job。省略路径时配合 `--job-name` 使用。 |
| `--no-check-api` | 跳过模型端点连通性检查。 |
| `--quiet` | 隐藏 Harbor 单 Trial 进度。 |

启动前检查包括 Git SHA 与工作区状态、Docker 服务及其可用内存、宿主可用内存与 Swap、磁盘空间、89 项清单一致性、所选任务的资源需求和模型端点连通性。资源需求来自 `task_resources.json` 中每题的 `memory_mb`、`storage_mb` 和 `cpus`：内存取并发数最大的若干题之和再加 1 GiB 安全余量，磁盘加 5 GiB。Docker 内存或磁盘不足、资源未知、Git 异常、清单不一致或端点不可用都会阻止 Harbor 启动；宿主可用内存加 Swap 不足只记警告，但无法读取时视为失败。端点检查不再只看 HTTP 200，而是要求模型列表非空且包含本次线路使用的模型 ID；`--no-check-api` 只用于明确跳过该检查。

## 结果文件

每个 Job 目录由 Harbor 创建，Runner 写入：

| 文件 | 内容 |
| --- | --- |
| `run_manifest.json` | Git SHA、Runner/Harbor 版本、线路与模型、端点、任务列表、并发与配置哈希、启动检查、价格来源与恢复历史。首次运行在 Harbor 启动前先写入 `<jobs-dir>/.runner/<job>.manifest.json`；Job 目录建立后再写入 Job 内。 |
| `cost_summary.json` | 总量、按首 Trial 计算的 Pass@1、每题明细、完整 Usage 与已知小计、费用状态和缺失 Usage 计数。 |
| `task_results.csv` | 逐题结果，便于表格工具继续处理。 |
| `summary.md` | 面向人工阅读的中文汇总，包含成功、失败、异常分类和单题费用。 |

Harbor 自己的 `config.json`、`lock.json`、`result.json`、Trial 的 Verifier 日志和 `agent/mcode/` 下的 Trace、Session、metrics 保持原样，不覆盖。

## 费用口径

费用只做估算，不代表供应商实际账单。Runner 从 `agent/mcode/metrics.json` 读取 `total_usage`，按每百万 Token 的缓存输入、非缓存输入和输出价格计算。官方 DeepSeek 线路默认使用仓库既有的峰值价：缓存输入 `0.006`、非缓存输入 `0.3`、输出 `1.2` USD/百万 Token。

百炼线路的内置价格只绑定 `deepseek-v4.1-flash-1017` 和北京地域端点：缓存输入 `0.006`、非缓存输入 `0.283`、输出 `1.131` USD/百万 Token。人民币目录价为缓存输入 `0.04`、非缓存输入 `2`、输出 `8` 元/百万 Token，按 `1 USD = 7.07 CNY` 换算，价格日期为 `2026-12-05`。Manifest 同时记录人民币目录价、汇率、日期和价格来源。当前评测端点位于 `cn-beijing`，因此使用该默认价格；非高峰时段、其它地域或其它模型的默认价格并不适用，必须显式覆盖。

官方 DeepSeek 默认价也只绑定 `https://api.deepseek.com`。只有使用自定义模型、地域、端点或价格口径时，才需要显式覆盖三项价格：

```bash
--cached-input-price 0.1 --input-price 0.2 --output-price 0.3
```

三个价格参数必须同时给出；缺项会被拒绝，避免混用默认真实价格和自定义价格。

Usage 缺失的模型请求会累计到 `usage_missing_attempts`，并在 `usage_complete` 中保留不完整标记。此时 `estimated_cost_usd` 和成功任务费用为 `null`，Runner 单独给出 `known_cost_subtotal_usd`、`complete_usage_cost_usd` 等字段，并标记 `cost_status: lower_bound`。已知小计只是下界，不能视为完整成本；只有全部 Trial 的 Usage 完整时才输出完整估算总价和单成功成本。对账仍以供应商账单为准。

Runner 生成的单个 Job 汇总按每题最早的 Trial 计算 Pass@1，正式评测强制 `--attempts 1`。本次归档还按记录的环境修复规则计算正式成绩，并单列全部恢复结果。[归档评分政策](results/pass_at_1_policy.json)

## 恢复

Harbor Job 中断后，从项目根目录进入 `python/`，指定原 Job 目录恢复。

```bash
cd python
PYTHONPATH=src uv run --locked --group eval \
  python scripts/terminal_bench_runner.py --provider bailian \
  --resume ~/mcode-terminal-bench-2.1/formal/tb21-bailian-20261204T120000Z
```

`--resume` 要求目录中存在 Harbor 的 `config.json`，并且必须能读到首次运行写入 `run_manifest.json` 或 `<jobs-dir>/.runner/<job>.manifest.json` 的原始 Manifest。原始 Manifest 记录线路、模型、端点、Git SHA 和配置哈希；恢复时若 `--provider` 对应的线路、模型、端点或任务列表与原始记录不一致，Runner 会在启动 Harbor 前拒绝。恢复不会覆盖原始身份信息，而是在 `resume_history` 中追加一条记录，包含恢复时间、当次 Git SHA、工作区状态、Runner 哈希和校验结果。恢复完成后 Runner 重新聚合结果并覆盖四个汇总文件。

## 测试

```bash
cd python
PYTHONPATH=src uv run --locked --group eval pytest tests/evaluation/terminal_bench/test_runner.py -q
```
