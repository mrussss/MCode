# Terminal-Bench 2.1 正式 Runner

`python/scripts/terminal_bench_runner.py` 是 Harbor 外层的轻量编排器，不重新实现 Harbor。它负责任务子集选择、单线路固定、启动前检查、Harbor 启动或恢复，以及结果、成本和 Markdown 汇总。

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
| `--attempts N` | 每题尝试次数，默认 1。 |
| `--jobs-dir PATH` | Harbor 结果根目录，默认 `~/mcode-terminal-bench-2.1/formal`。 |
| `--job-name NAME` | 指定 Job 名；默认 `tb21-<provider>-<UTC 时间>`。 |
| `--dry-run` | 只做启动前检查和计划输出，不启动 Harbor。 |
| `--resume [JOB_PATH]` | 恢复已有 Job。省略路径时配合 `--job-name` 使用。 |
| `--no-check-api` | 跳过模型端点连通性检查。 |
| `--quiet` | 隐藏 Harbor 单 Trial 进度。 |

启动前检查包括 Git SHA 与工作区状态、Docker 服务、可用内存、磁盘空间、89 项清单一致性和模型端点连通性。内存或磁盘不足记为警告；Docker、Git、清单或端点检查失败会阻止 Harbor 启动。

## 结果文件

每个 Job 目录由 Harbor 创建，Runner 写入：

| 文件 | 内容 |
| --- | --- |
| `run_manifest.json` | Git SHA、Runner/Harbor 版本、线路与模型、任务列表、并发与配置哈希、启动检查。 |
| `cost_summary.json` | 总量、Pass@1、每题明细、Token 小计、费用估算和缺失 Usage 计数。 |
| `task_results.csv` | 逐题结果，便于表格工具继续处理。 |
| `summary.md` | 面向人工阅读的中文汇总，包含成功、失败、异常分类和单题费用。 |

Harbor 自己的 `config.json`、`lock.json`、`result.json`、Trial 的 Verifier 日志和 `agent/mcode/` 下的 Trace、Session、metrics 保持原样，不覆盖。

## 费用口径

费用只做估算，不代表供应商实际账单。Runner 从 `agent/mcode/metrics.json` 读取 `total_usage`，按每百万 Token 的缓存输入、非缓存输入和输出价格计算。官方 DeepSeek 线路默认使用仓库既有的峰值价：缓存输入 `0.006`、非缓存输入 `0.3`、输出 `1.2` USD/百万 Token。

百炼线路内置 `deepseek-v4.1-flash-1017` 在北京地域（华北2）的峰值价：缓存输入 `0.006`、非缓存输入 `0.283`、输出 `1.131` USD/百万 Token。当前评测端点位于 `cn-beijing`，因此默认使用该价格；非高峰时段或其它地域的实际价格更低或不同。

价格表已覆盖两条线路，正常运行时无需额外传参。只有使用自定义模型、地域或价格口径时，才需要显式覆盖三项价格：

```bash
--cached-input-price 0.1 --input-price 0.2 --output-price 0.3
```

三个价格参数必须同时给出；缺项会被拒绝，避免混用默认真实价格和自定义价格。

Usage 缺失的模型请求会累计到 `usage_missing_attempts`，并在 `usage_complete` 中保留不完整标记。此时 Token 和费用只是已知小计，不能视为完整成本。对账仍以供应商账单为准。

## 恢复

Harbor Job 中断后，使用原 Job 目录恢复：

```bash
PYTHONPATH=src uv run --locked --group eval \
  python scripts/terminal_bench_runner.py --provider bailian \
  --resume ~/mcode-terminal-bench-2.1/formal/tb21-bailian-20261204T120000Z
```

恢复完成后 Runner 重新聚合结果并覆盖四个汇总文件。`--resume` 要求目录中存在 Harbor 的 `config.json`。

## 测试

```bash
cd python
PYTHONPATH=src uv run --locked --group eval pytest tests/evaluation/terminal_bench/test_runner.py -q
```