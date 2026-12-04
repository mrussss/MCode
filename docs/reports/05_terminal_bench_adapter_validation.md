# Terminal-Bench 2.1 Adapter 完善与验收

本报告记录历史 Adapter 实验。当前正式范围和启动条件见 [封版验收](06_terminal_bench_release_acceptance.md)。

## 0. 实验摘要

恢复了八个工具、只读工具并行和后台任务管理，并将上下文压缩摘要请求纳入 Usage。89 个本地官方镜像通过了元数据与固定容器探针检查。模型执行范围限定在三个工程冒烟任务。

## 1. 背景与目标

此前 Adapter 串行执行全部工具，缺少后台任务接口，且 Usage 只统计主循环。本次验证工具行为、请求统计、镜像环境和真实模型的评测链路。

## 2. 范围

- 镜像核验以官方 2.1 固定版本的 89 项清单为准。探针覆盖基础文件操作和进程工具。
- 模型冒烟涉及 `schemelike-metacircular-eval`、`kv-store-grpc` 和 `write-compressor`。全量数据集还含有漏洞利用类任务，现有任务运行限制继续生效。
- 复用官方镜像、任务定义与 Verifier。费用由用户按实际账单核算。

## 3. 环境

MCode 基线为 `15d6c3b`，Harbor 0.27.0，Python 3.15.2，Docker Engine 29.8.1，Linux amd64。模型配置沿用 `deepseek/deepseek-flash`、high 思考力度、主循环流式、上下文窗口 1,000,000、最大输出 65,536、Trial 并发 1。摘要沿用现有非流式调用和独立输出预算。

## 4. 设计与变更

- `tools.py` 将 read、ls、search 和 background_status 声明为可并行。Dispatcher 沿用原有的批次写屏障，含写工具的批次串行，结果按请求顺序提交。
- `background.py` 为每个 Trial 分配独立作业目录，复用本地 BackgroundRunner 的 16 个运行任务、128 个记录以及每路 4 KiB 输出尾部限制。后台 Bash 和输出由容器管理。取消或适配器异常时尝试回收活动进程组，正常结束的服务由 Verifier 继承，最终由 Harbor 清理容器。
- `harness/run.py` 在现有摘要模型请求入口记录请求开始、终态、时长与 Provider Usage。 `core/loop.py` 保留已经收到但该轮被丢弃的 Usage。 `trace.py` 保留主循环和摘要事件，`metrics.py` 输出两个分项和总量。
- 只有 Usage 完整且 Trace 对账成功时才回填 Harbor 总量。缺失请求保留空值和缺失计数，已知部分保留小计。摘要路径没有 SDK 或 Harness 重试，多个摘要分块各计一次请求。

## 5. 镜像与工具结果

- 官方清单 89 个镜像均存在，均为 `linux/amd64`，本地均有 RepoDigest、镜像 ID 和非空层列表。Digest 来自本地 Docker 元数据，固定数据集的任务定义提供镜像标签。 [逐镜像证据](artifacts/05_terminal_bench_image_inventory.json)
- 89/89 通过隔离探针。探针覆盖基础依赖、读取、写入、文本替换、重命名、超时与新会话创建。使用独立临时文件系统，未调用任务脚本、模型或 Verifier。89 个镜像均走固定字符串搜索回退，正则搜索需要镜像提供 `rg`。
- 三道工程任务镜像的真实 Harbor 工具探针 3/3 通过。两个只读命令在容器内互相等待对方写入启动标记，确认同时执行。慢读与快列表仍按请求顺序交付。混合批次中的前读、编辑、后读分别返回预期版本。
- 三个探针均验证了八工具、后台运行中 stdout 和 stderr、Trial 间 ID 隔离、主动终止与前台超时。前后容器和网络 ID 清单一致。

## 6. Usage 与回归

离线 HTTP 模拟验证两个主请求、一个摘要请求按独立事件计数，汇总输入 31、缓存命中 7、输出 10，且正确回填 Harbor。模拟数值是测试断言所用的数据。SDK 超时修复后 Python 完整回归 246 项通过，TUI 4 项通过。工作区后续合入并行的上下文评测变更后，重新运行完整测试，Python 257 项、TUI 4 项均通过。

## 7. 命令与归档

工程冒烟复现命令如下。其余两道工程冒烟使用独立 Job，依次执行。

```bash
cd python
PYTHONPATH=src uv run --locked --group eval harbor run \
  -d 'terminal-bench/terminal-bench-2-1@sha256:7d7bdc1cbedad549fc1140404bd4dc45e5fd0ea7c4186773687d177ad3a0699a' \
  -i terminal-bench/schemelike-metacircular-eval \
  -a mcode.evaluation.terminal_bench.agent:MCodeHarborAgent \
  -m deepseek/deepseek-flash -e docker -n 1 --no-delete --jobs-dir /path/to/private/jobs
```

模型凭据由启动进程注入。Harbor 保存每个 Job 和 Trial 的 `result.json` 及 Verifier 输出。MCode 证据在 Trial 的 `agent/mcode/`，包括 Session、Trace、`metrics.json` 和 `final_output.txt`。

## 8. 真实模型结果

首轮使用真实 DeepSeek，三个官方 Verifier 均正常完成并提交有效奖励。模型端三题均以 `ProviderError` 结束。Harbor Trial 没有异常，Session 和 Trace 均已归档。

| Task | Verifier 奖励 | 模型请求 | 重试 | Usage 缺失 | 工具调用 | 已知 Token | Run |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| schemelike-metacircular-eval | 0.0 | 97 | 33 | 34 | 65 | 3,769,322 | 37 分 42 秒 |
| kv-store-grpc | 1.0 | 24 | 10 | 11 | 17 | 72,924 | 9 分 47 秒 |
| write-compressor | 0.0 | 11 | 6 | 7 | 5 | 106,724 | 7 分 59 秒 |

首轮 132 次请求中有 52 次缺失 Usage。已知部分为输入 3,847,714、缓存命中 3,800,576、输出 101,256，合计 3,948,970 Token。三题的 Trace 完整，对账结果一致。真实首轮未触发上下文压缩，摘要统计由独立回归覆盖。容器与网络清单相较运行前无新增。 [逐题 Run ID、Session ID 与统计](artifacts/05_terminal_bench_adapter_smoke.json)

52 次丢弃请求的耗时全部落在约 30 秒附近，符合原 SDK 超时。Adapter 将 SDK 超时从 30 秒调整到 120 秒。模型生成参数、Harbor Trial 超时和 Bash 超时沿用原配置。原始试验目录为 `~/mcode-terminal-bench-2.1/adapter-final.EM4UWC/jobs/`。

该批次的 120 秒复验先重跑了 `write-compressor`。Run 正常结束，官方有效奖励为 `1.0`，Harbor 试验异常为 0。模型请求 15 次、重试 0、Usage 缺失 0。实际输入 311,055、缓存命中 306,944、输出 29,021，合计 340,076 Token。两次耗时 51.35 秒和 43.40 秒的请求均正常提交。工具调用 14 次，13 次成功，1 次工具错误。Trace 完整，Harbor 回填的总量与指标一致。运行前后没有容器或网络增量。[压缩题复验证据](artifacts/05_terminal_bench_adapter_smoke.json)

在同一 SDK 超时配置下，Scheme 和 KV Store 后续也已各复验一次。两次 Trial 均来自提交 `3e891e2`，Harbor 无异常，Agent 正常完成，Trace 完整。本次收尾从现存结果补档。

| Task | Verifier 奖励 | 模型请求 | 重试 | Usage 缺失 | 工具调用 | 已知 Token | Trial 耗时 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `schemelike-metacircular-eval` | 1.0 | 73 | 2 | 2 | 77 | 7,781,513 | 41 分 14 秒 |
| `kv-store-grpc` | 1.0 | 10 | 0 | 0 | 10 | 45,284 | 55.789 秒 |

Scheme 的五次成功请求超过 30 秒，最长 93.79 秒。其已知 Token 为已收到 Usage 的小计。KV Store 的 Usage 完整。 [120 秒原始结果摘要](artifacts/05_terminal_bench_sdk120_rerun.json)

## 9. 正式评测就绪状态

三个工程任务有独立的冒烟入口。正式 89 题评测尚不具备启动条件，全量模型入口和启动命令不在本次交付范围内。
