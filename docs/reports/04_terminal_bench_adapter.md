# Terminal-Bench 2.1 Harbor Adapter 开发验收

## 0. 实验摘要

实现了 MCode 的宿主机 Harbor Adapter，覆盖三个指定的工程冒烟任务。Adapter 直接运行 Harness，任务容器由 Harbor 调度。正式模型冒烟与正式评测的就绪状态见第 8 节。

## 1. 实验背景与目标

阶段一已使用 Oracle 验证 Harbor、Docker 和 Verifier。此次检查 MCode 能否通过相同运行器接收任务、操作容器并归档自身的 Session、Trace 和指标。

## 2. 实验范围与边界

- 冒烟范围为 `schemelike-metacircular-eval`、`kv-store-grpc`、`write-compressor`。Adapter 校验这三题的任务名、指令摘要和官方镜像标记。
- 工具仅通过 Harbor `environment.exec()` 访问任务环境。Docker 生命周期和官方判分保留在 Harbor。MCode Core、TUI、RPC 和 Session 数据结构沿用现有实现。
- 费用值保留为 `null`。SDK 由宿主机进程读取 `MCODE_API_KEY`，回退到 `DEEPSEEK_API_KEY`。Adapter 禁用 Harbor 给容器执行额外注入 Agent 环境变量。

## 3. 实验环境

Python 3.15.2，Pydantic 2.14.3，Harbor 0.27.0 通过 `eval` 依赖组安装。Python 版本约束保持原值。Docker Desktop 4.93.0、Engine 29.8.1、Ubuntu 22.04.5 LTS / WSL 2。Adapter 实现于基线 `21b395a` 之后的工作区。

## 4. 实验设计

- `agent.py` 继承 Harbor 的 `BaseAgent`，实现 `setup`、`run`、`populate_context_post_run`。Harbor 当前通过 `BaseAgent.model_name` 和 `logs_dir` 传递模型及日志位置，通过 Environment 传入任务名，通过 `context_id` 传入 Trial UUID。`AgentContext` 接收结果字段。
- `tools.py` 注册六个现有 MCode ToolSpec 并沿用五个输入模型。所有工具以容器初始目录为起点，保持串行。 `container_files.py` 保存容器侧的有界处理片段。
- `prompt.py` 生成评测专用 Prompt。`metrics.py` 校验 RunTracer JSONL 的顺序、尝试 ID、工具 ID 和工具状态合计。每个任务新建 Session 与 Run，Adapter 直接挂载 RunTracer，无需从 RPC 入口启用 `MCODE_TRACE`。
- 主请求使用 `deepseek/deepseek-flash`、`reasoning_effort=high`、`stream=true` 和 `max_tokens=65536`。上下文窗口默认 1,000,000，可用 `MCODE_CONTEXT_WINDOW` 设置。SDK 内置重试为 0，Harness 管理重试。 `high` 启用思考，Chat Completions 的 `store=false` 服务端语义待验证。

## 5. 实验结果

- 完整 Python 回归 231 项通过，其中新增 Adapter 用例 8 项。TUI 回归 4 项通过。Harbor CLI 对固定数据集版本和首题过滤的 dry-run 识别到 1 个 Trial。
- `read` 在容器侧以行数、字节数和 offset 扫描上限读取，并区分空文件、二进制、特殊文件及超出 EOF。
- `write` 分片发送 Base64，在同目录创建临时文件并原子 rename。 `edit` 按同一份原文匹配所有替换，拒绝空匹配、多重匹配或重叠，保留 UTF-8 BOM 和 LF / CRLF，执行文件版本复查。
- `ls` 稳定排序并标注类型。 `search` 优先使用容器内 `rg`，无 `rg` 时以有界的固定字符串搜索回退，显式拒绝正则模式。搜索过滤四个常用忽略目录，并跳过超过 16 MiB 的文件。
- `bash` 通过容器进程组执行，以独立尾部缓冲区捕获 stdout 与 stderr，区分原生非零退出和超时。取消时显式终止受控进程组。首版 Bash 输入不暴露后台参数，两项 BackgroundRunner 工具也未注册。
- 真实 Docker 探针复现了 Harbor 取消等待后容器进程仍在的行为，并验证显式清理确实终止容器进程。退出后的容器、网络检查和模型冒烟结果见第 8 节。
- 首题 `terminal-bench/schemelike-metacircular-eval` 在真实 Harbor 和 Docker 中使用本地模拟模型端点跑通。现有 DeepSeek Provider 发送 7 次主请求，六个工具全部成功，工具命令验证了容器内无宿主机模型凭据。请求捕获验证了 `reasoning_effort=high`、`stream=true`、`max_tokens=65536`、工具 ID 配对及前轮思考回传。
- 该试验 Run ID 为 `5872a0fc-3f17-4479-964c-a4567c12caf7`，Session ID 为 `da40ac06-099f-452d-ba80-89f211de8b24`。Run 耗时约 1.72 秒，完整 Harbor Job 约 5 分 7 秒。模拟 Usage 合计输入 84、缓存读取 14、输出 28，已回填 Harbor。Trace 和 Usage 在这次模拟中完整。 [结构化证据](artifacts/04_terminal_bench_adapter_smoke.json)
- 官方 Verifier 正常执行并保存有效奖励 `0.0`。模拟模型只操作独立的 `/tmp` 测试文件，未提交题目解答。Harbor 试验异常为 0，结束后新增残留容器和网络均为 0。

## 6. 结果分析

Harbor 0.27.0 会把 Compose 客户端的 stdout / stderr 合并，因此 Adapter 在容器侧先分开捕获，再通过结构化结果返回。对于 Bash 超时和取消，宿主保持 Harbor 命令等待，回收容器受控进程组后再等待原命令退出。取消 Harness 时调用其已有的 abort，并保留事件交付以便记录 Trace 尾部。

三种官方镜像都有 Perl 的最小安装和 GNU 工具。真实容器测试暴露了完整 Perl 模块在镜像中缺失的问题，目前使用由 `perl-base` 与 GNU 工具组成的路径。

## 7. 实验局限性

- Trace 的 Usage 由主请求真实响应计算。压缩摘要独立调用尚未进入统计。Usage 缺失或 Trace 不完整时保留已观测小计，Harbor 的总量字段留空。缓存读取使用 Provider 的归一化字段。
- 显式脱离进程组并重定向三个标准流的服务由环境生命周期回收。带交互或超出容器工具环境的命令不在首版保证范围内。
- 本地会话和 Trace 位于 Harbor Agent 日志目录的 `mcode/` 下。 `sessions/<session_id>.jsonl`、`traces/<run_id>.jsonl`、`metrics.json` 及 `final_output.txt` 是主要产物。

## 8. 实验结论

Adapter 接入、离线回归和 Docker 模拟链路通过。正式 DeepSeek 模型凭据当前未在宿主环境提供，真实模型首题冒烟和其余两题均未开始。当前尚不具备启动正式 89 题评测的条件。

## 9. 复现方式与证据索引

安装及离线回归。

```bash
cd python
uv sync --locked --group eval
uv run --locked --group eval pytest -q
```

在已经为 Harbor 宿主进程设置模型凭据的情况下，运行官方首题。

```bash
cd python
PYTHONPATH=src uv run --locked --group eval harbor run \
  -d 'terminal-bench/terminal-bench-2-1@sha256:7d7bdc1cbedad549fc1140404bd4dc45e5fd0ea7c4186773687d177ad3a0699a' \
  -i terminal-bench/schemelike-metacircular-eval \
  -a mcode.evaluation.terminal_bench.agent:MCodeHarborAgent \
  -m deepseek/deepseek-flash -e docker -n 1 --no-delete
```

[Oracle 环境验收](02_terminal_bench_phase1.md) · [模型与统计检查](03_terminal_bench_model_trace.md)

本机原始模拟试验产物位于 `/tmp/mcode-terminal-bench-adapter-PtHjno/jobs/mock-wire-corrected/schemelike-metacircular-eval__wEHVMjL/`。仓库留存结构化摘要。
