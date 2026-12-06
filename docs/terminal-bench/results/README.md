# MCode Terminal-Bench 2.1 评测结果

本次评测使用 DeepSeek V4.1 Flash，经阿里云百炼北京路由覆盖 89 道题，共记录 113 次运行。完整分析见 [最终实验报告](FINAL_REPORT.md)。

| 指标 | 结果 |
| --- | ---: |
| [正式 Pass@1](FINAL_REPORT.md#2-整体结果) | **77/89（86.52%）** |
| [全部恢复通过率](FINAL_REPORT.md#2-整体结果) | 87/89（97.75%） |
| [输入 token 缓存命中率](FINAL_REPORT.md#输入-token-缓存命中率) | 97.91% |
| [每题只计一次的已知费用](FINAL_REPORT.md#每题只计一次费用) | 7.06 USD / 49.35 CNY |
| [全部运行的已知费用](FINAL_REPORT.md#模型与工具用量) | 10.12 USD / 70.65 CNY |

## 重要文件

| 文件 | 内容 |
| --- | --- |
| [FINAL_REPORT.md](FINAL_REPORT.md) | 整体分析、分阶段指标和 89 道题的明细 |
| [逐题证据索引](summary.md) | 点开任一题的判定，查看对应运行记录 |
| [逐题数据 CSV](task_report_metrics.csv) | 每题的成绩、耗时、token 和费用 |
| [运行清单](run_manifest.json) · [评分与复现](SCORING_AND_REPRODUCTION.md) | 评测版本、配置、评分规则和核验步骤 |
