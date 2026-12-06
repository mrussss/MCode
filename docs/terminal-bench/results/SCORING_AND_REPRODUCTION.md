# MCode Terminal-Bench 2.1 评分与复现

[返回目录](README.md) · [最终实验报告](FINAL_REPORT.md)

## 评测环境

| 项目 | 配置 |
| --- | --- |
| 受测代码 | MCode commit `24ec62e45f02ff7275465f902df904f8291e07cd` |
| 模型与路由 | `deepseek/deepseek-v4.1-flash-1017`，阿里云百炼北京兼容端点 |
| 模型上下文与最大输出 | 1,000,000 / 65,536 token |
| 任务集 | `terminal-bench/terminal-bench-2-1`，固定版本共 89 题 |
| 执行与判分 | Harbor 0.27.0，Docker，任务 Verifier |
| 运行窗口 | 2026-12-04 16:46 至 2026-12-06 05:54 UTC，含恢复运行 |

数据集的完整 SHA-256、任务清单和固定配置见 [基线 YAML](config/terminal-bench-2.1.yaml)。每批的并发、重试和任务选择见 [运行清单](run_manifest.json) 与 [Job 配置](jobs/)。

## 判分与计时

| 运行情况 | 如何入分 |
| --- | --- |
| 任务完成且取得有效判定 | reward 为 1 记 Pass，为 0 记 Fail。每题只计一次。 |
| 环境故障使结果失效 | 依据日志确认故障并记录修复。替代 trial 须在原 Agent 时限内完成，并取得有效 Verifier 判定。 |
| Agent 超时或输出未通过断言 | 保留失败。后续单纯靠提高 Agent 时限获得的通过只用于恢复分析。 |
| 单次工具调用超时后恢复 | 按 Agent 和 Verifier 两个阶段的最终完成状态判定。 |

计时取 Harbor 记录的 Agent 阶段实际耗时，并与任务基线的 Agent 上限比较。Verifier 必须给出有效判定，依赖安装和 Verifier 运行时间单独记录。

## 证据复核方法

1. 先核对 Harbor 的 `result.json`，确认 Agent 和 Verifier 的状态、异常类型及时间戳。
2. 对环境故障检查异常记录、Verifier 启动日志或 Agent 指标，记录修复范围。
3. 对替代运行交叉核对 Harbor reward、`reward.txt`、CTRF 测试结果和原时间预算。变更输入时保留输入差异，便于确认修复范围。
4. 同一道题的原运行、评分所用 trial 和后续恢复结果都可在[逐题索引](summary.md)定位。机器可读规则和替代 trial 列在[评分政策](pass_at_1_policy.json)。

## 评分依据

### 环境修复与原时限核对

| 任务 | 失效依据 | 修复措施 | 证据和判定 |
| --- | --- | --- | --- |
| `qemu-startup` | Agent 已完成，Verifier 因 Debian 软件源返回 404 无法安装依赖。 | 改用固定快照源，恢复 curl 和 expect 安装。 | [Verifier 日志](trials/tb21-bailian-highfallback-20261205T100814Z/qemu-startup__txWDw2h/verifier/test-stdout.txt) · [修复补丁](envfix/patches/qemu-startup.diff) · [Pass](trials/tb21-envfix-stage1-20261206T031857Z/qemu-startup__cYvg3wY/verifier/ctrf.json) |
| `qemu-alpine-ssh` | Agent 超时，同时 Verifier 因 Debian 软件源返回 404 无法运行测试。 | 改用固定快照源。重跑的 Agent 用时低于原上限。 | [异常](trials/tb21-bailian-recovery-20261205T005944Z/qemu-alpine-ssh__82fbxSa/exception.txt)、[Verifier 日志](trials/tb21-bailian-recovery-20261205T005944Z/qemu-alpine-ssh__82fbxSa/verifier/test-stdout.txt) · [修复补丁](envfix/patches/qemu-alpine-ssh.diff) · [Pass](trials/tb21-envfix-stage2-20261206T044449Z/qemu-alpine-ssh__WCfgYXS/verifier/ctrf.json) |
| `compile-compcert` | 系统依赖安装受阻，Verifier 下载 uv 时遇到 HTTP/2 错误。 | 预装编译工具链，修复 uv 下载。 | [异常](trials/tb21-bailian-highfallback-20261205T100814Z/compile-compcert__jTBzhoh/exception.txt)、[日志片段](trials/tb21-bailian-highfallback-20261205T100814Z/compile-compcert__jTBzhoh/verifier/test-stdout-excerpt.txt) · [镜像补丁](recovery/recovery-dockerfiles.diff)、[uv 修复](recovery/compile-verifier-uv.diff) · [Pass](trials/tb21-recover-a-compile-20261205T165908Z/compile-compcert__dpgkgRa/verifier/ctrf.json) |
| `pytorch-model-recovery` | Agent 已完成，Verifier 在准备 PyTorch 依赖时超时。 | 改用 CPU wheel，重新执行 Verifier。 | [运行记录](trials/tb21-bailian-low2g-20261205T035340Z/pytorch-model-recovery__6XnH2kU/result.json)、[异常](trials/tb21-bailian-low2g-20261205T035340Z/pytorch-model-recovery__6XnH2kU/exception.txt) · [恢复配置](recovery/configs/e-fix.yaml) · [Pass](trials/tb21-e-fix-20261205T193706Z/pytorch-model-recovery__cYGhvai/verifier/ctrf.json) |
| `pytorch-model-cli` | Agent 已完成，Verifier 未能在依赖准备阶段后给分。 | 预装依赖后完成评判，CLI 预测测试仍失败。 | [运行记录](trials/tb21-bailian-low3g-20261205T043151Z/pytorch-model-cli__bRfQ5gS/result.json)、[异常](trials/tb21-bailian-low3g-20261205T043151Z/pytorch-model-cli__bRfQ5gS/exception.txt) · [日志片段](trials/tb21-recover-e-verifier-triple-20261205T180600Z/pytorch-model-cli__ppdW62j/verifier/test-stdout-excerpt.txt)、[镜像补丁](recovery/recovery-dockerfiles.diff)、[恢复配置](recovery/configs/e-fix.yaml) · [Fail](trials/tb21-e-fix-20261205T193706Z/pytorch-model-cli__3JzpHsb/verifier/ctrf.json) |
| `mteb-retrieve` | Agent 已完成，Verifier 在给分前超时。 | 完成依赖准备后，Verifier 的两项测试均通过。 | [运行记录](trials/tb21-bailian-low3g-20261205T043151Z/mteb-retrieve__oEbHvwH/result.json)、[异常](trials/tb21-bailian-low3g-20261205T043151Z/mteb-retrieve__oEbHvwH/exception.txt) · [预算差异](recovery/recovery-timeouts.diff)、[准备与测试日志](trials/tb21-recover-e-verifier-triple-20261205T180600Z/mteb-retrieve__W38vZ4J/verifier/setup-and-test-excerpt.txt) · [Pass](trials/tb21-recover-e-verifier-triple-20261205T180600Z/mteb-retrieve__W38vZ4J/verifier/ctrf.json) |
| `query-optimize` | Adapter 在 Agent 执行前因输入校验阻断任务。 | 仅规范化首尾空白并同步校验哈希。 | [异常](trials/tb21-bailian-low3g-20261205T043151Z/query-optimize__aRgRywB/exception.txt) · [输入差异](recovery/query-optimize-instruction.txt)、[校验修复](recovery/query-optimize-task-scope.diff) · [Pass](trials/tb21-recover-d-query-optimize-20261205T163645Z/query-optimize__DwfxXxZ/verifier/ctrf.json) |
| `sam-cell-seg` | Provider 读取错误中断 Agent，Verifier 同时缺少 MobileSAM 权重。 | 为权重下载增加备用来源、重试和文件大小检查。 | [Agent 指标](trials/tb21-bailian-high4g-20261205T094031Z/sam-cell-seg__XC53aXb/agent/mcode/metrics.json)、[下载错误](trials/tb21-bailian-high4g-20261205T094031Z/sam-cell-seg__XC53aXb/verifier/weight-download-error.txt) · [修复补丁](envfix/patches/sam-cell-seg.diff) · [Pass](trials/tb21-envfix-stage3-20261206T045426Z/sam-cell-seg__SgPJtzk/verifier/ctrf.json) |
| `torch-tensor-parallelism` | Agent 首跑超时，恢复时又遇到 Verifier 的 CUDA 依赖下载超时。 | Verifier 改用 CPU wheel，重跑通过。 | [首跑异常](trials/tb21-bailian-formal-20261204T164606Z/torch-tensor-parallelism__wvbmwzZ/exception.txt) · [依赖下载日志](trials/tb21-recover-a-torch-tensor-20261205T172249Z/torch-tensor-parallelism__4KTjfb6/verifier/test-stdout.txt) · [修复补丁](recovery/verifier-cpu-torch.diff) · [Pass](trials/tb21-recoverfix-torch-tensor-parallelism-20261205T191602Z/torch-tensor-parallelism__MgKLNPW/verifier/ctrf.json) |

下面的耗时为修复后实际测量值，单位为秒。CTRF 记录实际测试时间，Harbor 记录完整的 Agent 和 Verifier 阶段。

| 任务 | 原 Agent 上限 | 实测 Agent / 完整 Verifier | 运行证据 |
| --- | ---: | ---: | --- |
| `qemu-startup` | 900 | 285 / 182 | [计时记录](trials/tb21-envfix-stage1-20261206T031857Z/qemu-startup__cYvg3wY/result.json) |
| `qemu-alpine-ssh` | 900 | 387 / 175 | [计时记录](trials/tb21-envfix-stage2-20261206T044449Z/qemu-alpine-ssh__WCfgYXS/result.json) |
| `compile-compcert` | 2,400 | 1,313 / 81 | [计时记录](trials/tb21-recover-a-compile-20261205T165908Z/compile-compcert__dpgkgRa/result.json) |
| `pytorch-model-recovery` | 900 | 101 / 227 | [计时记录](trials/tb21-e-fix-20261205T193706Z/pytorch-model-recovery__cYGhvai/result.json) |
| `pytorch-model-cli` | 900 | 274 / 264 | [计时记录](trials/tb21-e-fix-20261205T193706Z/pytorch-model-cli__3JzpHsb/result.json) |
| `mteb-retrieve` | 1,800 | 274 / 3,636 | [计时记录](trials/tb21-recover-e-verifier-triple-20261205T180600Z/mteb-retrieve__W38vZ4J/result.json) |
| `query-optimize` | 900 | 509 / 445 | [计时记录](trials/tb21-recover-d-query-optimize-20261205T163645Z/query-optimize__DwfxXxZ/result.json) |
| `sam-cell-seg` | 7,200 | 3,301 / 314 | [计时记录](trials/tb21-envfix-stage3-20261206T045426Z/sam-cell-seg__SgPJtzk/result.json) |
| `torch-tensor-parallelism` | 900 | 845 / 214 | [计时记录](trials/tb21-recoverfix-torch-tensor-parallelism-20261205T191602Z/torch-tensor-parallelism__MgKLNPW/result.json) |

### 定向补测与有效失败

- `qemu-startup` 和 `qemu-alpine-ssh` 共用固定 Debian 快照源修复。两个 Verifier 都通过。后者的首轮同时出现 Agent 超时，修复后的 Agent 用时约 387 秒，原上限为 900 秒。
- `extract-moves-from-video` 的首次 Verifier 实际执行了两项测试，失败前 Agent 已超时。随后的一次扩时运行才遇到证书和 uv 启动故障，修复后通过，计入恢复分析。[最初 Agent 超时记录](trials/tb21-bailian-low3g-20261205T043151Z/extract-moves-from-video__zGPoNx3/exception.txt) · [证书修复](envfix/patches/extract-moves-from-video.diff) · [补测结果](trials/tb21-envfix-stage1-20261206T031857Z/extract-moves-from-video__rg5jg4e/verifier/ctrf.json)
- `sam-cell-seg` 修复权重下载后，9 项测试全部通过。修复前的 Provider 异常和下载错误分别保留在 Agent 指标和 Verifier 日志中。
- `pytorch-model-cli` 修复依赖后，6 项测试通过 5 项。CLI 预测输出仍出现 14 个错误，因此正式结果为 Fail。[Verifier 判定](trials/tb21-e-fix-20261205T193706Z/pytorch-model-cli__3JzpHsb/verifier/ctrf.json)
- `raman-fitting` 的二维峰位输出为 1508.11，超出预期值 1239.09 的容差。[Verifier 判定](trials/tb21-bailian-low3g-20261205T043151Z/raman-fitting__NAK3rnu/verifier/ctrf.json)

三批定向补测的任务选择和退出状态见[批次记录](envfix/jobs.tsv)。涉及的延时、Verifier 引导脚本及依赖变化见[补测配置](envfix/configs/)与[修复补丁](envfix/patches/)。

## 复现与核验

### 离线核验

在本文件夹使用安装了 PyYAML 的 Python 环境运行下列命令。校验程序检查文件完整性、89 题的评分、替代 trial 的实际耗时及 Verifier 结果，并比对 CSV、运行清单和聚合数据。

```sh
sha256sum -c --quiet SHA256SUMS
python3 verify.py
```

### 重新发起评测

在受测 commit 的 `python/` 目录执行 `uv sync --locked`，确认 Docker 可用，通过本地环境设置 `MCODE_BASE_URL` 和 `MCODE_API_KEY`。随后从仓库锁定的环境运行评测。

```sh
PYTHONPATH=src MCODE_CONTEXT_WINDOW=1000000 \
  MCODE_WIRE_MODEL=deepseek-v4.1-flash-1017 \
  uv run --no-sync python scripts/terminal_bench_runner.py \
  --provider bailian --concurrency 1 --attempts 1 \
  --jobs-dir jobs/terminal-bench-2.1 --job-name tb21-bailian-reproduction
```

分批复现时，按 [Job 配置与结果](jobs/)还原任务选择和并发。恢复运行还需准备对应的镜像、任务副本和 [环境修复材料](recovery/)。提交到 MCode 时，整个文件夹可放入 `docs/reports/artifacts/`。

### 证据索引

| 查看内容 | 文件 |
| --- | --- |
| 逐题结果与 trial 跳转 | [逐题索引](summary.md) · [CSV](task_results.csv) |
| 评分规则、环境修复选择及原时限 | [评分政策](pass_at_1_policy.json) |
| 机器可读汇总与用量 | [聚合结果](final_aggregate.json) · [成本明细](cost_summary.json) |
| 数据集、版本、批次与执行配置 | [基线配置](config/terminal-bench-2.1.yaml) · [运行清单](run_manifest.json) |
| Verifier 判定、诊断和指标 | [Trial 证据](trials/) |
| 源文件定位、排除目录与校验 | [溯源](provenance.json) · [排除目录清单](excluded_trial_dirs.json) · [SHA-256 清单](SHA256SUMS) |
