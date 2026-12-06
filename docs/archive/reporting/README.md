# MCode 实验报告

| 编号 | 报告 | 范围 |
| --- | --- | --- |
| 01 | [Agent Runtime 综合可靠性测试](../runtime/reliability.md) | 工具并发、取消与回收、崩溃恢复、Run 持久化 |
| 02 | [Terminal-Bench 2.1 阶段一评测环境准备](../terminal-bench/environment.md) | Harbor、Docker / WSL、Oracle 五题及 Verifier 结果 |
| 03 | [Terminal-Bench 2.1 模型与统计兼容性检查](../terminal-bench/model-trace.md) | DeepSeek 请求配置、RunTracer 与 Usage 计量 |
| 04 | [Terminal-Bench 2.1 Harbor Adapter 开发验收](../terminal-bench/adapter-acceptance.md) | 宿主机接入、容器工具、会话与指标 |
| 05 | [Terminal-Bench 2.1 Adapter 完善与验收](../terminal-bench/adapter-validation.md) | 镜像核验、并行工具、后台任务、Usage 与真实冒烟 |
| 07 | [Terminal-Bench 2.1 正式评测](../../terminal-bench/results/README.md) | 89 题、113 次运行，正式 Pass@1 为 77/89（86.52%），附逐题证据与评分复核 |

新增报告采用 `NN_topic.md` 命名，编号按递增顺序分配，主题用简短英文小写和下划线表达。报告正文用中文，保留原有英文技术术语，并沿用 [统一报告模板](REPORT_TEMPLATE.md) 的 0–9 节。

- 记录生产代码的 Git Commit、执行环境、重复次数、独立核验方式和统计分母。
- 按计划轮次计算通过率。计划包括通过、失败、跳过、未执行和超时。单独保存失败及其诊断信息，复跑结果另记。
- 区分测试现场直接核验的原始数据和仓库留存的证据摘要，为两者提供相应的复现方式及文件链接。对照、性能试验和公开 Benchmark 有各自的通过条件和采样方式。
- 机器可读证据放在 `artifacts/` 下，以报告编号开头。保留必要记录、参数和失败输出即可。
