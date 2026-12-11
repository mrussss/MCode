# MCode Terminal-Bench 2.1 正式评测

评测使用 MCode `24ec62e`、DeepSeek V4.1 Flash（阿里云百炼北京路由）、Harbor 0.27.0 和 Docker。固定数据集覆盖 89 道题，共保留 113 次有效运行。

| 评分口径 | 结果 |
| --- | ---: |
| 原始首轮 | 69/89（77.53%） |
| **正式 Pass@1（按环境修复规则复核）** | **77/89（86.52%）** |
| 全部恢复后 | 87/89（97.75%） |

正式口径以 89 道题为分母，每题只计一个结果。原运行因环境故障失效时，替代运行须在原 Agent 时限内完成，并取得有效 Verifier 判定。进一步扩时、依赖修复和定向补测的结果计入全部恢复。[评分依据](results/SCORING_AND_REPRODUCTION.md)

| 查阅内容 | 入口 |
| --- | --- |
| 逐题结果、判定和运行记录 | [逐题证据索引](results/summary.md) · [指标 CSV](results/task_report_metrics.csv) |
| 耗时、Usage、费用及故障恢复 | [最终报告](results/FINAL_REPORT.md) · [运行复盘](results/OPERATIONS_RETROSPECTIVE.md) |
| 批次配置与所用版本 | [运行清单](results/run_manifest.json) · [Job 归档](results/jobs/) |

## 离线核验

从项目根目录运行下列命令。校验脚本需要已安装 PyYAML 的 Python 环境。

```bash
(
  cd docs/terminal-bench/results
  sha256sum --quiet -c SHA256SUMS && python3 verify.py
)
```

脚本从归档重新计算 89 道题、113 次运行的结果，并核对逐题判定、耗时、Usage 和费用。

## 公开成本对标

按运行次数摊分已知推理费用，MCode 的归档数据为 `10.12 USD ÷ 113 ≈ 0.0896 USD/trial`。2026-09-03 提交的 Codex + GPT-6 Astra（high）官方条目为 87.4%，其推理费用为 `773.50 USD ÷ 445 ≈ 1.7382 USD/trial`。两者相除约为 **1/19.4**。 [MCode 费用与 Usage](results/FINAL_REPORT.md#模型与工具用量) · [Harbor Hub 官方条目](https://hub.harborframework.com/orgs/terminal-bench/datasets/terminal-bench-2-1/6/leaderboards/main/entries/03ff7953-4955-4fc5-9ddd-911cab72d7f1)

MCode 的分母包含恢复运行，且其中 10 次 Usage 不完整。两次评测使用各自的模型、价格和评分规则。另有按每题只计一次的费用口径 (7.06 USD ÷ 89)，见归档报告。 [逐题费用口径](results/FINAL_REPORT.md#每题只计一次费用)

## 重跑评测

复现本次结果时，按归档记录使用受测提交、模型、任务配置和批次设置。[本次评测复现步骤](results/SCORING_AND_REPRODUCTION.md#重新发起评测)

启动新的评测或恢复已有 Job 时，使用当前项目的 Runner。[Runner 指南](runner.md)

## 评测准备与验证

| 检查 | 已保留的结论 |
| --- | --- |
| Harbor、Docker 和 Verifier | Oracle 冒烟 5/5，覆盖容器启动、执行、评分和结果落盘。[环境验收](../archive/terminal-bench/environment.md) |
| 模型线路和统计 | 验证了 DeepSeek 兼容请求、Trace 与 Usage 对账，后续验收保留了 Usage 缺失及 120 秒超时配置的复验记录。[模型与统计](../archive/terminal-bench/model-trace.md) · [Usage 复验](../archive/terminal-bench/adapter-validation.md#6-usage-与回归) |
| Harbor Adapter | 分阶段验证了宿主接入、容器工具、并行、后台任务与回收，并核验了 89 个官方镜像的元数据与隔离探针。[接入验收](../archive/terminal-bench/adapter-acceptance.md) · [工具与镜像验收](../archive/terminal-bench/adapter-validation.md#5-镜像与工具结果) |
| 正式范围 | 固定 89 项任务及其包版本、指令和镜像。两条 Runner 线路使用同一范围，正式成绩来自上文记录的百炼线路。[封版复核](../archive/terminal-bench/release-acceptance.md#89-项配置复核) · [归档评测配置](results/config/terminal-bench-2.1.yaml) |
