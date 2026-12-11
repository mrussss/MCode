# MCode 文档导航

**[阅读 Terminal-Bench 2.1 最终报告](terminal-bench/results/FINAL_REPORT.md)**。正式 Pass@1 为 **77/89（86.52%）**。报告包含评分口径、逐题判定、失败与恢复分析、耗时和费用。

| 你要做什么 | 入口 |
| --- | --- |
| 上手安装和使用 MCode | [项目快速开始](../README.md#快速开始) |
| 核验评测成绩或查某道题 | [评测首页与离线核验](terminal-bench/README.md#离线核验) · [逐题证据](terminal-bench/results/summary.md) |
| 复现本次评测，或启动和恢复新任务 | [本次评测复现步骤](terminal-bench/results/SCORING_AND_REPRODUCTION.md#重新发起评测) · [Runner 指南](terminal-bench/runner.md) |
| 核验 12 项场景、120/120 轮运行时结果 | [运行时验证与基线](architecture/runtime.md#运行时可靠性验证) |
| 核验摘要事实召回 95.00% 和缓存命中 97.91% | [真实模型摘要实验](archive/context-management/real-model-evaluation.md) · [正式评测缓存统计](terminal-bench/results/FINAL_REPORT.md#输入-token-缓存命中率) |
| 理解会话、终端协议、工具审批和后台进程 | [运行时](architecture/runtime.md) · [配置与请求预算](architecture/runtime.md#配置与请求预算) |
| 查阅 Token 预算、上下文压缩及其验证结果 | [上下文管理](architecture/context-management.md) |
| 查阅历史阶段报告和原始证据 | [历史归档](archive/README.md) |
| 查阅第三方代码来源和许可 | [第三方声明](THIRD_PARTY_NOTICES.md) · [TUI 许可证](../tui/LICENSE) |

## 开发与评测工具

| 工具 | 用途 |
| --- | --- |
| [当前 Terminal-Bench Runner](terminal-bench/runner.md) | 使用 `python/terminal-bench-2.1.yaml` 发起、恢复或汇总新运行 |
| [正式归档复现](terminal-bench/results/SCORING_AND_REPRODUCTION.md) | 使用历史提交及归档 `config/terminal-bench-2.1.yaml` 复现评分口径 |
| [运行时脚本](../python/scripts/) | `runtime_reliability.py` 执行受控故障场景，`benchmark_session.py`、`benchmark_trace.py` 测量本地运行时 |
| [上下文脚本](../python/scripts/) | `benchmark_context.py`、`context_evaluation.py`、`replay_token_estimator.py` 和 `context_cache_usage_analysis.py` 提供离线基准及分析 |
| [历史上下文实验](archive/context-management/) | `context_evaluation_real.py` 用于真实模型实验，`context_evaluation_real_review.py` 用于复核结果。运行条件以对应归档为准 |
