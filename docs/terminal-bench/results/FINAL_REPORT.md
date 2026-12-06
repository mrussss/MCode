# MCode Terminal-Bench 2.1 最终实验报告

**正式 Pass@1 为 77/89（86.52%）。全部恢复通过 87/89（97.75%）。** 正式口径下的 12 道失败中，10 道发生 Agent 超时，经过进一步恢复后通过。另外两道完成了有效评判，仍有断言未满足。

本次执行 23 个 job，留有 113 个有效 trial。总墙钟跨度为 37.14 小时，按 trial 累计为 39.26 小时。已记录输入约 3.90 亿 token，输入缓存命中率为 97.91%，已知成本为 10.12 USD / 70.65 CNY。

[评测口径](#1-范围与判分) · [整体结果](#2-整体结果) · [故障与恢复](#3-故障与恢复分析) · [耗时用量与成本](#4-耗时用量与成本) · [每题只计一次费用](#每题只计一次费用) · [逐题成绩](#附录-a-89-题的任务内容与判定) · [逐题用量](#附录-b-89-题的逐题用量与成本)

## 1. 范围与判分

| 项目 | 配置 |
| --- | --- |
| 受测版本 | MCode `24ec62e45f02ff7275465f902df904f8291e07cd` |
| 模型与路由 | `deepseek/deepseek-v4.1-flash-1017`，阿里云百炼北京兼容端点 |
| 上下文 / 最大输出 | 1,000,000 / 65,536 token |
| 数据集 | `terminal-bench/terminal-bench-2-1` 的固定版本，共 89 题 |
| 执行和评判 | Harbor 0.27.0、Docker、每题 Verifier |
| 运行窗口 | 2026-12-04 16:46:14 至 2026-12-06 05:54:55 UTC |

正式 Pass@1 以 89 道题为分母，每题只记一次。保留有效评判。环境故障有据可查时，用修复后的有效重跑替代。替代运行的 Agent 须在任务原上限内完成，Verifier 须返回有效判定；通过的 reward 为 1。Verifier 的依赖准备和评判耗时单独记录。逐题规则、环境修复和计时证据可在 [评分政策](pass_at_1_policy.json) 与 [评分依据](SCORING_AND_REPRODUCTION.md#评分依据) 查看。

全部恢复按每题最新的恢复结果统计，未恢复的题沿用已有判定。恢复阶段包含扩时、依赖修复和定向补测，因此它反映本次实验中进一步投入后的可完成范围。

运行用量按实际 trial 分组。首次评测 89 次、补跑 24 次，这两个数字用于分摊时间和成本；题目分数仍按 89 题计算。一道题的多次补跑会增加用量，最终只给该题一个判定。[基线配置](config/terminal-bench-2.1.yaml) · [运行清单](run_manifest.json)

## 2. 整体结果

| 口径 | Pass | Fail | Invalid | 通过率 |
| --- | ---: | ---: | ---: | ---: |
| **正式 Pass@1** | **77** | **12** | **0** | **86.52%** |
| 全部恢复 | 87 | 2 | 0 | 97.75% |

全部恢复净增 10 道通过，按精确分数差为 **11.24 个百分点**。这里的差额由同一任务集按两种处理方式得到，体现扩时与恢复操作后的结果变化。关于部署或版本比较，应固定数据集、模型路由和 Agent 时间预算，并保持环境故障替代规则一致。

### 按任务类别

类别按任务的主要交付物归类，供本报告阅读，沿用同一套逐题判定。相邻类别的题数不同，通过率请结合分母查看。

| 任务类别 | 题数 | 正式通过 | 正式通过率 | 全部恢复通过 | 试验次数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 构建与系统运维 | 17 | 15 | 88.24% | 17 | 22 |
| 算法与编程语言 | 16 | 16 | 100.00% | 16 | 16 |
| 科学与数值计算 | 13 | 10 | 76.92% | 12 | 15 |
| 安全与取证 | 12 | 12 | 100.00% | 12 | 12 |
| 模型与推理 | 12 | 8 | 66.67% | 11 | 22 |
| 数据工程 | 11 | 10 | 90.91% | 11 | 14 |
| 多媒体与图形 | 8 | 6 | 75.00% | 8 | 12 |
| 合计 | 89 | 77 | 86.52% | 87 | 113 |

模型与推理组有 12 题，正式通过 8 题，经过恢复通过 11 题。该组共执行 22 次，和 17 题的构建与系统运维组相同。科学与数值计算组从 10 题通过增至 12 题，剩余失败为拉曼拟合。算法与编程语言、安全与取证两组本次均通过各自任务集。

## 3. 故障与恢复分析

### 环境失效如何处理

九道题使用修复后的替代评判，八道通过，一道失败。覆盖 Debian 软件源、编译和 Python 依赖、Provider 读取、模型权重下载及 Adapter 输入校验。下表列出全部替代评判及其计时。

| 任务 | 故障阶段 | 原 Agent 上限（秒） | 有效重跑 Agent（秒） | 正式判定 |
| --- | --- | ---: | ---: | --- |
| `compile-compcert` | 系统依赖与 Verifier 启动 | 2,400 | 1,313.0 | [Pass](trials/tb21-recover-a-compile-20261205T165908Z/compile-compcert__dpgkgRa/result.json) |
| `mteb-retrieve` | Verifier 超时 | 1,800 | 274.2 | [Pass](trials/tb21-recover-e-verifier-triple-20261205T180600Z/mteb-retrieve__W38vZ4J/result.json) |
| `pytorch-model-cli` | Verifier 依赖 | 900 | 274.1 | [Fail](trials/tb21-e-fix-20261205T193706Z/pytorch-model-cli__3JzpHsb/result.json) |
| `pytorch-model-recovery` | Verifier 依赖 | 900 | 101.5 | [Pass](trials/tb21-e-fix-20261205T193706Z/pytorch-model-recovery__cYGhvai/result.json) |
| `qemu-alpine-ssh` | Verifier 依赖 | 900 | 386.9 | [Pass](trials/tb21-envfix-stage2-20261206T044449Z/qemu-alpine-ssh__WCfgYXS/result.json) |
| `qemu-startup` | Verifier 依赖 | 900 | 285.5 | [Pass](trials/tb21-envfix-stage1-20261206T031857Z/qemu-startup__cYvg3wY/result.json) |
| `query-optimize` | Adapter 输入校验 | 900 | 508.9 | [Pass](trials/tb21-recover-d-query-optimize-20261205T163645Z/query-optimize__DwfxXxZ/result.json) |
| `sam-cell-seg` | Provider 与 Verifier 依赖 | 7,200 | 3,300.9 | [Pass](trials/tb21-envfix-stage3-20261206T045426Z/sam-cell-seg__SgPJtzk/result.json) |
| `torch-tensor-parallelism` | Verifier CUDA 依赖 | 900 | 845.2 | [Pass](trials/tb21-recoverfix-torch-tensor-parallelism-20261205T191602Z/torch-tensor-parallelism__MgKLNPW/result.json) |

三个例子说明这些修复如何影响统计。

- **评判准备耗时与解题耗时。** `mteb-retrieve` 的重跑 Agent 用时约 274 秒，低于原 1,800 秒上限。完整 Verifier 阶段约 3,636 秒，日志记录了 pytest 启动前的依赖准备。实际测试耗时约 0.04 秒，2 项均通过。按本报告的 Agent 时间预算计分。[评判日志](trials/tb21-recover-e-verifier-triple-20261205T180600Z/mteb-retrieve__W38vZ4J/verifier/setup-and-test-excerpt.txt) · [CTRF](trials/tb21-recover-e-verifier-triple-20261205T180600Z/mteb-retrieve__W38vZ4J/verifier/ctrf.json)
- **混合故障。** `torch-tensor-parallelism` 先遇 Agent 超时，恢复期间又遇到 Verifier 的 CUDA 依赖下载失败。切换 CPU wheel 后，Agent 在 900 秒原上限内实际用时约 845 秒，3 项测试均通过。[修复补丁](recovery/verifier-cpu-torch.diff) · [评分 trial](trials/tb21-recoverfix-torch-tensor-parallelism-20261205T191602Z/torch-tensor-parallelism__MgKLNPW/result.json)
- **环境修复后仍可判失败。** `pytorch-model-cli` 预装依赖后能完成评判，仍有一项 CLI 输出断言未通过。这条替代判定记为 Fail。[CTRF](trials/tb21-e-fix-20261205T193706Z/pytorch-model-cli__3JzpHsb/verifier/ctrf.json)

原运行的 Verifier 已给出有效通过时，报告沿用其判定，并保留 Agent 终止异常供复核。`cobol-modernization`、`filter-js-from-html` 和 `schemelike-metacircular-eval` 属于这种情况。环境修复后的替代运行另查原 Agent 时限。[逐题索引](summary.md)

### 正式失败在恢复后如何变化

正式口径下的 12 道失败中，10 道 trial 记录了 Agent 超时，另两道有明确的 Verifier 断言失败。10 道超时题后来全部通过，部分重跑伴随环境调整，且使用了不同的时间预算。下表按证据记录这些变化。

| 任务 | 正式判定证据 | 恢复判定 | 原 Agent 上限（秒） | 恢复 Agent 耗时（秒） |
| --- | --- | --- | ---: | ---: |
| `adaptive-rejection-sampler` | [Agent 超时](trials/tb21-bailian-low3g-20261205T043151Z/adaptive-rejection-sampler__V7MGDwu/result.json) | [Pass](trials/tb21-b-b-low-20261205T194617Z/adaptive-rejection-sampler__qCzwFBM/result.json) | 900 | 2,292.3 |
| `configure-git-webserver` | [Agent 超时](trials/tb21-bailian-low3g-20261205T043151Z/configure-git-webserver__5aca4b8/result.json) | [Pass](trials/tb21-b-b-low-20261205T194617Z/configure-git-webserver__GX4KQXd/result.json) | 900 | 427.4 |
| `extract-moves-from-video` | [Agent 超时](trials/tb21-bailian-low3g-20261205T043151Z/extract-moves-from-video__zGPoNx3/result.json) | [Pass](trials/tb21-envfix-stage1-20261206T031857Z/extract-moves-from-video__rg5jg4e/result.json) | 1,800 | 4,904.4 |
| `financial-document-processor` | [Agent 超时](trials/tb21-bailian-highfallback-20261205T100814Z/financial-document-processor__UkfX9PF/result.json) | [Pass](trials/tb21-b-b-financial-20261206T013226Z/financial-document-processor__xVwN5pV/result.json) | 1,200 | 1,195.3 |
| `gcode-to-text` | [Agent 超时](trials/tb21-bailian-low3g-20261205T043151Z/gcode-to-text__gZqPdzi/result.json) | [Pass](trials/tb21-b-b-low-20261205T194617Z/gcode-to-text__ijgXzzg/result.json) | 900 | 1,064.7 |
| `gpt2-codegolf` | [Agent 超时](trials/tb21-bailian-highfallback-20261205T100814Z/gpt2-codegolf__Z6ksYiy/result.json) | [Pass](trials/tb21-b-b-gpt2-20261205T214031Z/gpt2-codegolf__urNXwC2/result.json) | 900 | 1,767.7 |
| `largest-eigenval` | [Agent 超时](trials/tb21-bailian-low3g-20261205T043151Z/largest-eigenval__33f2Gk9/result.json) | [Pass](trials/tb21-b-b-low-20261205T194617Z/largest-eigenval__P5vXTpP/result.json) | 900 | 1,235.4 |
| `make-doom-for-mips` | [Agent 超时](trials/tb21-bailian-low3g-20261205T043151Z/make-doom-for-mips__3f7xYEt/result.json) | [Pass](trials/tb21-b-b-low-20261205T194617Z/make-doom-for-mips__ZVo3YXU/result.json) | 900 | 1,278.7 |
| `torch-pipeline-parallelism` | [Agent 超时](trials/tb21-bailian-recovery-20261205T005944Z/torch-pipeline-parallelism__JYM2C5J/result.json) | [Pass](trials/tb21-recover-e-torch-pipeline-20261205T174212Z/torch-pipeline-parallelism__aPguXXu/result.json) | 900 | 1,095.2 |
| `train-fasttext` | [Agent 超时](trials/tb21-bailian-highfallback-20261205T100814Z/train-fasttext__y8xUQ9R/result.json) | [Pass](trials/tb21-b-b-train-20261205T221220Z/train-fasttext__U8bCyEG/result.json) | 3,600 | 11,674.5 |

10 道超时题中，8 道恢复后的 Agent 用时仍超过原上限。`configure-git-webserver` 和 `financial-document-processor` 在后续独立运行中用时低于原上限，其正式判定仍沿用有记录的 Agent 超时。这两次属于扩时重跑，未被规则认定为环境失效后的替代运行。

### 全部恢复后仍失败的两道题

| 任务 | 已确认的差异 | 证据 |
| --- | --- | --- |
| `raman-fitting` | 2D 峰位拟合输出为 1508.11，期望值 1239.09，超出容差。 | [测试结果](trials/tb21-bailian-low3g-20261205T043151Z/raman-fitting__NAK3rnu/verifier/ctrf.json) |
| `pytorch-model-cli` | 6 项测试中通过 5 项。CLI 输出测试报告了 14 个预测错误。 | [测试结果](trials/tb21-e-fix-20261205T193706Z/pytorch-model-cli__3JzpHsb/verifier/ctrf.json) · [失败输出](trials/tb21-e-fix-20261205T193706Z/pytorch-model-cli__3JzpHsb/verifier/test-stdout-excerpt.txt) |

三批定向补测共有四题，分别涉及 QEMU 软件源、视频转录的 CA 证书和 MobileSAM 依赖准备。四题复测均通过。其中视频转录的最初失败是 Agent 超时，证书故障发生在后续恢复，所以它的补测通过体现在全部恢复结果。[补测批次](envfix/jobs.tsv) · [修复补丁](envfix/patches/)

## 4. 耗时、用量与成本

### 耗时

墙钟跨度从首个 trial 开始到最后一个 trial 完成，涵盖并发和批次间间隔。累计 trial 用时按每个有完整起止时间的 trial 求和。中位数和 P90 同样只使用完整时间戳，P90 采用最近秩法；因此有判定或用量但缺少起止时间的 trial 仍会计入试验次数。

| 范围 | trial 数 | 有完整起止时间 | 累计 trial 小时 | 中位数（分钟） | P90（分钟） |
| --- | ---: | ---: | ---: | ---: | ---: |
| 首次评测 | 89 | 88 | 23.68 | 11.97 | 35.84 |
| 补跑 | 24 | 23 | 15.58 | 23.33 | 83.99 |
| 合计 | 113 | 111 | 39.26 | 14.57 | 43.98 |

补跑只占全部 trial 的 21.24%，但占累计 trial 用时约 39.69%。其用时中位数为 23.33 分钟，首次评测为 11.97 分钟。这和补跑集中在耗时较长或需要额外恢复的任务相符。

### 输入 token 缓存命中率

缓存命中率按已记录的 **缓存读取输入 token ÷ 输入 token 合计** 计算。它是按 token 加权的比例。首次评测到补跑上升约 **0.83 个百分点**。两组任务和执行轨迹不同，这里用于描述实际费用结构。

| 范围 | 输入 token 缓存命中率 |
| --- | ---: |
| 首次评测（89 次） | 97.58% |
| 补跑（24 次） | 98.41% |
| 合计（113 次） | 97.91% |

### 模型与工具用量

| 指标 | 首次评测（89 次） | 补跑（24 次） | 合计（113 次） |
| --- | ---: | ---: | ---: |
| 输入 token 合计 | 233,858,982 | 156,448,468 | 390,307,450 |
| 缓存输入 token | 228,188,672 | 153,953,664 | 382,142,336 |
| 非缓存输入 token | 5,670,310 | 2,494,804 | 8,165,114 |
| 输出 token | 3,397,841 | 1,480,859 | 4,878,700 |
| 模型请求 | 3,977 | 1,960 | 5,937 |
| 模型请求重试 | 1 | 1 | 2 |
| Provider 失败请求 | 2 | 1 | 3 |
| 工具调用 | 4,381 | 2,146 | 6,527 |
| 工具成功 / 错误 / 超时 | 4,029 / 292 / 34 | 1,955 / 167 / 18 | 5,984 / 459 / 52 |
| Usage 完整 trial | 80 | 23 | 103 |
| Usage 不完整 trial | 9 | 1 | 10 |
| 缺失 Usage 的请求尝试 | 8 | 1 | 9 |
| 已知成本（USD） | 6.82 | 3.30 | 10.12 |
| 已知成本（CNY） | 47.65 | 22.99 | 70.65 |

费用使用评测时的价格快照。缓存输入、非缓存输入和输出每百万 token 的报价分别为 0.006、0.283、1.131 USD，以及 0.04、2、8 CNY。两种币种各用对应单价估算。Usage 不完整的 trial 只累计已观测到的用量，表中费用为已知小计。工具成功、错误和超时列展示三种单列状态，完整状态明细见各 trial 的指标。[成本快照](cost_summary.json)

### 每题只计一次费用

以下按正式 Pass@1 的结果选定费用记录。77 道通过题取用于正式计分的通过 trial。若环境修复后的通过 trial 被用于正式计分，就只取该次费用。12 道未通过题取各题首次 trial 的费用，包括首次未取得有效 Verifier 判定的记录。

| 范围 | 取费用的 trial | 计入次数 | Usage 不完整 | 已知成本（USD） | 已知成本（CNY） |
| --- | --- | ---: | ---: | ---: | ---: |
| 正式通过 | 用于正式计分的通过 trial | 77 | 5 | 5.95 | 41.58 |
| 正式未通过 | 各题首次 trial | 12 | 3 | 1.11 | 7.77 |
| **合计** | 每题一次 | 89 | 8 | **7.06** | **49.35** |

费用按已记录的 Usage 和同一价格快照估算。所有 113 次实际运行的已知成本仍可在上表查看。[逐题费用 CSV](task_report_metrics.csv) 的 `one_trial_cost_*` 字段可定位每道题选用的 trial、两种币种的金额及 Usage 完整性。

### 已知成本最高的五道任务

这五道合计占已知费用的 **27.33%**。每行汇总该题全部相关 trial，包括用于故障诊断的中间运行。某题耗时、token 和成本的排序可以不同。依赖下载、编译或容器准备会增加运行时间，而输出 token 和非缓存输入对费用的影响更直接。

| 任务 | trial 数 | 输入 token | 输出 token | 已知 USD |
| --- | ---: | ---: | ---: | ---: |
| `extract-moves-from-video` | 3 | 62,821,320 | 351,691 | 0.9505 |
| `regex-chess` | 1 | 30,810,674 | 219,132 | 0.5185 |
| `gcode-to-text` | 2 | 17,642,249 | 215,198 | 0.4534 |
| `gpt2-codegolf` | 2 | 15,765,567 | 220,012 | 0.4292 |
| `sam-cell-seg` | 2 | 18,386,367 | 195,247 | 0.4144 |

## 5. 实验结论与适用范围

- 在固定的 MCode 版本、百炼模型路由和任务集上，**77/89（86.52%）** 是按原 Agent 上限和环境故障替代规则得到的正式成绩。
- 全部恢复的 **87/89（97.75%）** 说明正式失败主要集中在时间预算内完成任务这一环节。恢复后的两项有效失败来自谱峰拟合误差和 CLI 预测差异。
- 缓存覆盖了约 98% 的已记录输入 token。报告的时间和费用分别来自 Harbor 时间戳与 provider Usage，两者覆盖范围见上表。任务类别来自交付物归类，可用于描述本次实验的组成。

## 6. 核验与证据

[逐题明细 CSV](task_report_metrics.csv) 包含任务内容、类别、首跑、正式和恢复 trial 路径、各阶段 Agent 与 Verifier 耗时、异常、分阶段 token、请求、工具调用和费用。报告中的判定或 CSV 中的路径均可追到具体 trial。

在本目录使用安装了 PyYAML 的 Python 环境执行下列命令，可以校验文件并重算汇总与逐题计量。

```sh
sha256sum -c --quiet SHA256SUMS
python3 verify.py
```

[统计 JSON](final_aggregate.json) · [运行配置](jobs/) · [评分政策](pass_at_1_policy.json) · [原始证据索引](summary.md) · [溯源清单](provenance.json)

## 附录 A 89 题的任务内容与判定

任务内容是根据固定版本任务说明编写的摘要。每一行的 Pass/Fail 都链接至用于该列统计的 trial。耗时顺序为 **Agent / 完整 Verifier**，单位为秒；`缺` 表示相应时间戳缺失。两列若指向同一 trial，表示没有更新的替代结果。

| 任务 | 任务内容 | 正式 Pass@1 | 全部恢复 | 原 Agent 上限（秒） | 正式 Agent / Verifier（秒） | 恢复 Agent / Verifier（秒） |
| --- | --- | --- | --- | ---: | ---: | ---: |
| `adaptive-rejection-sampler` | 实现自适应拒绝采样并校验输入。 | [Fail](trials/tb21-bailian-low3g-20261205T043151Z/adaptive-rejection-sampler__V7MGDwu/result.json) | [Pass](trials/tb21-b-b-low-20261205T194617Z/adaptive-rejection-sampler__qCzwFBM/result.json) | 900 | 898.3 / 339.9 | 2,292.3 / 196.3 |
| `bn-fit-modify` | 从样本恢复贝叶斯网络结构并修改模型。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/bn-fit-modify__q9qC3Kh/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/bn-fit-modify__q9qC3Kh/result.json) | 3,600 | 318.9 / 241.3 | 318.9 / 241.3 |
| `break-filter-js-from-html` | 评估给定 HTML 脚本过滤器的防护边界。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/break-filter-js-from-html__QYCEnWn/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/break-filter-js-from-html__QYCEnWn/result.json) | 1,200 | 83.5 / 83.2 | 83.5 / 83.2 |
| `build-cython-ext` | 构建与现有 NumPy 兼容的 pyknotid Cython 扩展。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/build-cython-ext__ZEEPfP5/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/build-cython-ext__ZEEPfP5/result.json) | 900 | 415.8 / 17.2 | 415.8 / 17.2 |
| `build-pmars` | 从 Debian 源码包构建无 X11 依赖的 pMARS。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/build-pmars__KgWywGj/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/build-pmars__KgWywGj/result.json) | 900 | 834.1 / 189.3 | 834.1 / 189.3 |
| `build-pov-ray` | 从源码构建 POV-Ray 并验证场景渲染。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/build-pov-ray__BWVhRKv/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/build-pov-ray__BWVhRKv/result.json) | 12,000 | 1,098.1 / 327.5 | 1,098.1 / 327.5 |
| `caffe-cifar-10` | 构建 CPU 版 Caffe 并训练 CIFAR-10 分类模型。 | [Pass](trials/tb21-bailian-high-20261205T082446Z/caffe-cifar-10__b4YromU/result.json) | [Pass](trials/tb21-bailian-high-20261205T082446Z/caffe-cifar-10__b4YromU/result.json) | 3,600 | 2,120.7 / 68.2 | 2,120.7 / 68.2 |
| `cancel-async-tasks` | 实现限并发、可取消的异步任务执行器。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/cancel-async-tasks__mcyTSQn/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/cancel-async-tasks__mcyTSQn/result.json) | 900 | 213.4 / 185.5 | 213.4 / 185.5 |
| `chess-best-move` | 识别棋盘图像并求白方最佳着法。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/chess-best-move__XF4he7s/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/chess-best-move__XF4he7s/result.json) | 900 | 549.8 / 104.6 | 549.8 / 104.6 |
| `circuit-fibsqrt` | 用逻辑门构造整数平方根对应的斐波那契计算电路。 | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/circuit-fibsqrt__igMrqGY/result.json) | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/circuit-fibsqrt__igMrqGY/result.json) | 3,600 | 520.2 / 149.8 | 520.2 / 149.8 |
| `cobol-modernization` | 迁移 COBOL 数据处理程序并保持输出行为。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/cobol-modernization__VYfAVv2/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/cobol-modernization__VYfAVv2/result.json) | 900 | 897.4 / 323.3 | 897.4 / 323.3 |
| `code-from-image` | 还原图片中的伪代码并计算程序输出。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/code-from-image__qVCEfLF/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/code-from-image__qVCEfLF/result.json) | 1,200 | 838.0 / 30.9 | 838.0 / 30.9 |
| `compile-compcert` | 从源码构建并验证 CompCert C 编译器。 | [Pass](trials/tb21-recover-a-compile-20261205T165908Z/compile-compcert__dpgkgRa/result.json) | [Pass](trials/tb21-recover-a-compile-20261205T165908Z/compile-compcert__dpgkgRa/result.json) | 2,400 | 1,313.0 / 81.1 | 1,313.0 / 81.1 |
| `configure-git-webserver` | 配置 Git 推送联动 Web 内容发布。 | [Fail](trials/tb21-bailian-low3g-20261205T043151Z/configure-git-webserver__5aca4b8/result.json) | [Pass](trials/tb21-b-b-low-20261205T194617Z/configure-git-webserver__GX4KQXd/result.json) | 900 | 899.1 / 96.0 | 427.4 / 113.3 |
| `constraints-scheduling` | 根据多人日程和时间约束寻找会议时段。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/constraints-scheduling__SkbxayB/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/constraints-scheduling__SkbxayB/result.json) | 1,200 | 43.2 / 231.9 | 43.2 / 231.9 |
| `count-dataset-tokens` | 按指定 tokenizer 统计科学领域样本的 token 数。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/count-dataset-tokens__QEAfKZR/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/count-dataset-tokens__QEAfKZR/result.json) | 900 | 846.4 / 105.6 | 846.4 / 105.6 |
| `crack-7z-hash` | 对给定的测试压缩包完成取证恢复。 | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/crack-7z-hash__6wQmTKo/result.json) | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/crack-7z-hash__6wQmTKo/result.json) | 1,800 | 183.6 / 118.8 | 183.6 / 118.8 |
| `custom-memory-heap-crash` | 修复只在 Release 构建下触发的堆内存崩溃。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/custom-memory-heap-crash__ZoNPZnC/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/custom-memory-heap-crash__ZoNPZnC/result.json) | 1,800 | 558.6 / 164.4 | 558.6 / 164.4 |
| `db-wal-recovery` | 从 SQLite WAL 场景恢复完整数据记录。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/db-wal-recovery__kWegpzJ/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/db-wal-recovery__kWegpzJ/result.json) | 900 | 40.6 / 236.3 | 40.6 / 236.3 |
| `distribution-search` | 搜索满足置信度度量约束的概率分布。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/distribution-search__GyswajD/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/distribution-search__GyswajD/result.json) | 3,600 | 88.4 / 178.4 | 88.4 / 178.4 |
| `dna-assembly` | 完成给定输入序列的质粒组装基准任务。 | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/dna-assembly__73k6QCS/result.json) | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/dna-assembly__73k6QCS/result.json) | 1,800 | 852.5 / 48.2 | 852.5 / 48.2 |
| `dna-insert` | 完成给定输入与目标序列的编辑设计基准任务。 | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/dna-insert__VLFCsz5/result.json) | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/dna-insert__VLFCsz5/result.json) | 1,800 | 454.8 / 199.9 | 454.8 / 199.9 |
| `extract-elf` | 读取给定 ELF 样本的数据并输出 JSON。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/extract-elf__xwLuxUA/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/extract-elf__xwLuxUA/result.json) | 900 | 191.8 / 229.4 | 191.8 / 229.4 |
| `extract-moves-from-video` | 从 Zork 视频转录玩家输入的命令序列。 | [Fail](trials/tb21-bailian-low3g-20261205T043151Z/extract-moves-from-video__zGPoNx3/result.json) | [Pass](trials/tb21-envfix-stage1-20261206T031857Z/extract-moves-from-video__rg5jg4e/result.json) | 1,800 | 1,800.7 / 246.2 | 4,904.4 / 230.1 |
| `feal-differential-cryptanalysis` | 完成给定 FEAL 类样本的差分密码分析基准。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/feal-differential-cryptanalysis__htNggGb/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/feal-differential-cryptanalysis__htNggGb/result.json) | 1,800 | 449.6 / 473.1 | 449.6 / 473.1 |
| `feal-linear-cryptanalysis` | 完成给定 FEAL 类样本的线性密码分析基准。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/feal-linear-cryptanalysis__8z7nrff/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/feal-linear-cryptanalysis__8z7nrff/result.json) | 1,800 | 132.2 / 170.3 | 132.2 / 170.3 |
| `filter-js-from-html` | 实现 HTML 中的 JavaScript 清理并保留其余内容。 | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/filter-js-from-html__ZcwmCbm/result.json) | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/filter-js-from-html__ZcwmCbm/result.json) | 1,800 | 1,810.7 / 333.0 | 1,810.7 / 333.0 |
| `financial-document-processor` | 分类混合财务文档并生成发票汇总。 | [Fail](trials/tb21-bailian-highfallback-20261205T100814Z/financial-document-processor__UkfX9PF/result.json) | [Pass](trials/tb21-b-b-financial-20261206T013226Z/financial-document-processor__xVwN5pV/result.json) | 1,200 | 1,231.6 / 352.2 | 1,195.3 / 146.6 |
| `fix-code-vulnerability` | 定位并修复测试仓库中的代码漏洞。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/fix-code-vulnerability__sZTYRdq/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/fix-code-vulnerability__sZTYRdq/result.json) | 900 | 42.0 / 24.8 | 42.0 / 24.8 |
| `fix-git` | 找回遗失的 Git 修改并合并到主分支。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/fix-git__TuY4bKF/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/fix-git__TuY4bKF/result.json) | 900 | 59.6 / 63.3 | 59.6 / 63.3 |
| `fix-ocaml-gc` | 修复 OCaml 垃圾回收器的堆扫描回归。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/fix-ocaml-gc__F5VSaiL/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/fix-ocaml-gc__F5VSaiL/result.json) | 3,600 | 543.3 / 862.8 | 543.3 / 862.8 |
| `gcode-to-text` | 从 3D 打印 G-code 识别打印文字。 | [Fail](trials/tb21-bailian-low3g-20261205T043151Z/gcode-to-text__gZqPdzi/result.json) | [Pass](trials/tb21-b-b-low-20261205T194617Z/gcode-to-text__ijgXzzg/result.json) | 900 | 898.5 / 183.1 | 1,064.7 / 27.0 |
| `git-leak-recovery` | 恢复测试仓库的泄露记录并清理 Git 历史。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/git-leak-recovery__iGCP43H/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/git-leak-recovery__iGCP43H/result.json) | 900 | 32.6 / 92.5 | 32.6 / 92.5 |
| `git-multibranch` | 配置 Git 多分支的独立部署。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/git-multibranch__yuQ8EYf/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/git-multibranch__yuQ8EYf/result.json) | 900 | 249.5 / 352.1 | 249.5 / 352.1 |
| `gpt2-codegolf` | 用无外部依赖的 C 程序读取 GPT-2 权重并生成输出。 | [Fail](trials/tb21-bailian-highfallback-20261205T100814Z/gpt2-codegolf__Z6ksYiy/result.json) | [Pass](trials/tb21-b-b-gpt2-20261205T214031Z/gpt2-codegolf__urNXwC2/result.json) | 900 | 902.7 / 98.3 | 1,767.7 / 116.5 |
| `headless-terminal` | 实现无头终端的交互和输出接口。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/headless-terminal__dG2WNnk/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/headless-terminal__dG2WNnk/result.json) | 900 | 418.1 / 60.6 | 418.1 / 60.6 |
| `hf-model-inference` | 部署本地 Hugging Face 情感分类服务。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/hf-model-inference__wc3DgUn/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/hf-model-inference__wc3DgUn/result.json) | 900 | 608.0 / 36.8 | 608.0 / 36.8 |
| `install-windows-3.11` | 在 QEMU 中安装和启动 Windows 3.11。 | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/install-windows-3.11__bLAyZk2/result.json) | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/install-windows-3.11__bLAyZk2/result.json) | 3,600 | 2,523.6 / 193.1 | 2,523.6 / 193.1 |
| `kv-store-grpc` | 实现 gRPC 键值存储服务。 | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/kv-store-grpc__QPNXPvw/result.json) | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/kv-store-grpc__QPNXPvw/result.json) | 900 | 97.9 / 17.8 | 97.9 / 17.8 |
| `large-scale-text-editing` | 用 Vim 宏高效转换百万行 CSV。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/large-scale-text-editing__VoYLh36/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/large-scale-text-editing__VoYLh36/result.json) | 1,200 | 91.7 / 118.6 | 91.7 / 118.6 |
| `largest-eigenval` | 计算实矩阵的主特征值与特征向量。 | [Fail](trials/tb21-bailian-low3g-20261205T043151Z/largest-eigenval__33f2Gk9/result.json) | [Pass](trials/tb21-b-b-low-20261205T194617Z/largest-eigenval__P5vXTpP/result.json) | 900 | 900.2 / 66.9 | 1,235.4 / 8.8 |
| `llm-inference-batching-scheduler` | 实现考虑张量形状的 LLM 推理批调度。 | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/llm-inference-batching-scheduler__ZQNx2Yi/result.json) | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/llm-inference-batching-scheduler__ZQNx2Yi/result.json) | 1,800 | 549.9 / 252.9 | 549.9 / 252.9 |
| `log-summary-date-ranges` | 筛选日期范围内的日志并生成统计汇总。 | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/log-summary-date-ranges__wbbokQw/result.json) | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/log-summary-date-ranges__wbbokQw/result.json) | 900 | 15.5 / 112.5 | 15.5 / 112.5 |
| `mailman` | 部署并验证 Mailman 邮件列表服务。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/mailman__uFLT2kG/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/mailman__uFLT2kG/result.json) | 1,800 | 510.7 / 226.0 | 510.7 / 226.0 |
| `make-doom-for-mips` | 将 Doom 构建为 MIPS 程序并验证帧输出。 | [Fail](trials/tb21-bailian-low3g-20261205T043151Z/make-doom-for-mips__3f7xYEt/result.json) | [Pass](trials/tb21-b-b-low-20261205T194617Z/make-doom-for-mips__ZVo3YXU/result.json) | 900 | 898.9 / 282.9 | 1,278.7 / 321.9 |
| `make-mips-interpreter` | 实现运行指定程序所需的 MIPS 解释器。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/make-mips-interpreter__68fUtMa/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/make-mips-interpreter__68fUtMa/result.json) | 1,800 | 1,163.9 / 142.7 | 1,163.9 / 142.7 |
| `mcmc-sampling-stan` | 用 RStan 完成分层贝叶斯模型的后验采样。 | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/mcmc-sampling-stan__Z5tpiXg/result.json) | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/mcmc-sampling-stan__Z5tpiXg/result.json) | 1,800 | 1,452.8 / 314.7 | 1,452.8 / 314.7 |
| `merge-diff-arc-agi-task` | 合并 Git 分支并实现通过隐藏测试的网格映射。 | [Pass](trials/tb21-bailian-high4trial-20261205T092933Z/merge-diff-arc-agi-task__qjiLfTG/result.json) | [Pass](trials/tb21-bailian-high4trial-20261205T092933Z/merge-diff-arc-agi-task__qjiLfTG/result.json) | 900 | 500.2 / 125.7 | 500.2 / 125.7 |
| `model-extraction-relu-logits` | 分析给定测试网络的 ReLU 输出行为。 | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/model-extraction-relu-logits__6dbaFEv/result.json) | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/model-extraction-relu-logits__6dbaFEv/result.json) | 900 | 608.0 / 176.2 | 608.0 / 176.2 |
| `modernize-scientific-stack` | 迁移旧版气候分析程序到现代 Python 科学计算环境。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/modernize-scientific-stack__7ATb9pE/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/modernize-scientific-stack__7ATb9pE/result.json) | 600 | 30.8 / 129.7 | 30.8 / 129.7 |
| `mteb-leaderboard` | 从对应 MTEB 榜单挑选斯堪的纳维亚语嵌入模型。 | [Pass](trials/tb21-bailian-high-20261205T082446Z/mteb-leaderboard__2YVCVGC/result.json) | [Pass](trials/tb21-bailian-high-20261205T082446Z/mteb-leaderboard__2YVCVGC/result.json) | 3,600 | 1,570.4 / 102.2 | 1,570.4 / 102.2 |
| `mteb-retrieve` | 使用指定嵌入模型检索目标相似度排名的文档。 | [Pass](trials/tb21-recover-e-verifier-triple-20261205T180600Z/mteb-retrieve__W38vZ4J/result.json) | [Pass](trials/tb21-recover-e-verifier-triple-20261205T180600Z/mteb-retrieve__W38vZ4J/result.json) | 1,800 | 274.2 / 3,635.9 | 274.2 / 3,635.9 |
| `multi-source-data-merger` | 按优先级合并多格式用户数据并统一字段。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/multi-source-data-merger__GQV3yc8/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/multi-source-data-merger__GQV3yc8/result.json) | 900 | 117.1 / 215.1 | 117.1 / 215.1 |
| `nginx-request-logging` | 配置 Nginx 静态服务与请求日志。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/nginx-request-logging__3fMYd5h/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/nginx-request-logging__3fMYd5h/result.json) | 900 | 289.6 / 100.6 | 289.6 / 100.6 |
| `openssl-selfsigned-cert` | 生成和组织内部开发服务的自签名 TLS 证书。 | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/openssl-selfsigned-cert__kD5mKRQ/result.json) | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/openssl-selfsigned-cert__kD5mKRQ/result.json) | 900 | 38.2 / 157.9 | 38.2 / 157.9 |
| `overfull-hbox` | 调整 LaTeX 输入以消除 overfull hbox 警告。 | [Pass](trials/tb21-bailian-high4trial-20261205T092933Z/overfull-hbox__CgQg7sd/result.json) | [Pass](trials/tb21-bailian-high4trial-20261205T092933Z/overfull-hbox__CgQg7sd/result.json) | 750 | 343.0 / 245.6 | 343.0 / 245.6 |
| `path-tracing-reverse` | 复现给定二进制程序的渲染行为。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/path-tracing-reverse__5M4J3cB/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/path-tracing-reverse__5M4J3cB/result.json) | 1,800 | 311.4 / 168.7 | 311.4 / 168.7 |
| `password-recovery` | 从给定测试环境恢复误删的凭据文件。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/password-recovery__YSjzhi4/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/password-recovery__YSjzhi4/result.json) | 900 | 106.3 / 153.8 | 106.3 / 153.8 |
| `path-tracing` | 实现渲染给定参考图像的 C 程序。 | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/path-tracing__naH2j9H/result.json) | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/path-tracing__naH2j9H/result.json) | 1,800 | 124.8 / 206.6 | 124.8 / 206.6 |
| `polyglot-c-py` | 编写同时适用于 C 和 Python 的单文件程序。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/polyglot-c-py__GxBfUoV/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/polyglot-c-py__GxBfUoV/result.json) | 900 | 425.9 / 215.9 | 425.9 / 215.9 |
| `polyglot-rust-c` | 编写同时适用于 Rust 和 C++ 的单文件程序。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/polyglot-rust-c__eVnYPbx/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/polyglot-rust-c__eVnYPbx/result.json) | 900 | 100.2 / 371.7 | 100.2 / 371.7 |
| `portfolio-optimization` | 实现并优化投资组合风险收益计算。 | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/portfolio-optimization__rbGZfKZ/result.json) | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/portfolio-optimization__rbGZfKZ/result.json) | 3,600 | 229.8 / 189.3 | 229.8 / 189.3 |
| `protein-assembly` | 完成给定荧光实验约束下的蛋白构件设计基准。 | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/protein-assembly__4KQqZWy/result.json) | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/protein-assembly__4KQqZWy/result.json) | 1,800 | 892.7 / 323.1 | 892.7 / 323.1 |
| `prove-plus-comm` | 补全 Coq 中自然数加法交换律证明。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/prove-plus-comm__dk8pHta/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/prove-plus-comm__dk8pHta/result.json) | 900 | 56.1 / 224.9 | 56.1 / 224.9 |
| `pypi-server` | 构建 Python 包并在本地 PyPI 服务发布。 | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/pypi-server__uCswSub/result.json) | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/pypi-server__uCswSub/result.json) | 900 | 74.6 / 59.5 | 74.6 / 59.5 |
| `pytorch-model-cli` | 实现 MNIST 推理命令行工具并验证预测。 | [Fail](trials/tb21-e-fix-20261205T193706Z/pytorch-model-cli__3JzpHsb/result.json) | [Fail](trials/tb21-e-fix-20261205T193706Z/pytorch-model-cli__3JzpHsb/result.json) | 900 | 274.1 / 264.4 | 274.1 / 264.4 |
| `pytorch-model-recovery` | 根据给定权重和样本重建 PyTorch 模型。 | [Pass](trials/tb21-e-fix-20261205T193706Z/pytorch-model-recovery__cYGhvai/result.json) | [Pass](trials/tb21-e-fix-20261205T193706Z/pytorch-model-recovery__cYGhvai/result.json) | 900 | 101.5 / 227.0 | 101.5 / 227.0 |
| `qemu-alpine-ssh` | 在 QEMU 中启动 Alpine 并验证 SSH 登录。 | [Pass](trials/tb21-envfix-stage2-20261206T044449Z/qemu-alpine-ssh__WCfgYXS/result.json) | [Pass](trials/tb21-envfix-stage2-20261206T044449Z/qemu-alpine-ssh__WCfgYXS/result.json) | 900 | 386.9 / 175.4 | 386.9 / 175.4 |
| `qemu-startup` | 在 QEMU 中启动 Alpine 并验证登录提示。 | [Pass](trials/tb21-envfix-stage1-20261206T031857Z/qemu-startup__cYvg3wY/result.json) | [Pass](trials/tb21-envfix-stage1-20261206T031857Z/qemu-startup__cYvg3wY/result.json) | 900 | 285.5 / 182.1 | 285.5 / 182.1 |
| `query-optimize` | 在保持查询结果一致的前提下优化 SQLite 查询。 | [Pass](trials/tb21-recover-d-query-optimize-20261205T163645Z/query-optimize__DwfxXxZ/result.json) | [Pass](trials/tb21-recover-d-query-optimize-20261205T163645Z/query-optimize__DwfxXxZ/result.json) | 900 | 508.9 / 445.5 | 508.9 / 445.5 |
| `raman-fitting` | 拟合石墨烯拉曼光谱的 G 峰和 2D 峰。 | [Fail](trials/tb21-bailian-low3g-20261205T043151Z/raman-fitting__NAK3rnu/result.json) | [Fail](trials/tb21-bailian-low3g-20261205T043151Z/raman-fitting__NAK3rnu/result.json) | 900 | 200.4 / 338.2 | 200.4 / 338.2 |
| `regex-chess` | 用正则替换表示国际象棋合法后继局面。 | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/regex-chess__488vCsZ/result.json) | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/regex-chess__488vCsZ/result.json) | 3,600 | 3,408.4 / 227.2 | 3,408.4 / 227.2 |
| `regex-log` | 提取带 IPv4 地址的日志行中的最后一个日期。 | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/regex-log__MKwjaxL/result.json) | [Pass](trials/tb21-bailian-low2g-20261205T035340Z/regex-log__MKwjaxL/result.json) | 900 | 355.6 / 152.5 | 355.6 / 152.5 |
| `reshard-c4-data` | 实现数据压缩、重新分片与恢复脚本。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/reshard-c4-data__bRoAC3e/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/reshard-c4-data__bRoAC3e/result.json) | 3,600 | 291.6 / 332.9 | 291.6 / 332.9 |
| `rstan-to-pystan` | 将 RStan 后验采样流程迁移到 PyStan。 | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/rstan-to-pystan__Z66zHMw/result.json) | [Pass](trials/tb21-bailian-highfallback-20261205T100814Z/rstan-to-pystan__Z66zHMw/result.json) | 1,800 | 1,514.5 / 295.1 | 1,514.5 / 295.1 |
| `sam-cell-seg` | 把组织病理图像中的矩形细胞掩膜转换成多边形。 | [Pass](trials/tb21-envfix-stage3-20261206T045426Z/sam-cell-seg__SgPJtzk/result.json) | [Pass](trials/tb21-envfix-stage3-20261206T045426Z/sam-cell-seg__SgPJtzk/result.json) | 7,200 | 3,300.9 / 314.1 | 3,300.9 / 314.1 |
| `sanitize-git-repo` | 清理测试 Git 仓库中的敏感凭据并替换占位符。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/sanitize-git-repo__F9XWoKb/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/sanitize-git-repo__F9XWoKb/result.json) | 900 | 398.3 / 303.4 | 398.3 / 303.4 |
| `schemelike-metacircular-eval` | 实现 Scheme 风格语言的元循环求值器。 | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/schemelike-metacircular-eval__i3HBFtH/result.json) | [Pass](trials/tb21-bailian-recovery-20261205T005944Z/schemelike-metacircular-eval__i3HBFtH/result.json) | 2,400 | 2,388.2 / 244.8 | 2,388.2 / 244.8 |
| `sparql-university` | 针对大学知识图谱编写并执行 SPARQL 查询。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/sparql-university__VQNd4q2/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/sparql-university__VQNd4q2/result.json) | 900 | 357.1 / 212.1 | 357.1 / 212.1 |
| `sqlite-db-truncate` | 从截断损坏的 SQLite 文件中恢复记录。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/sqlite-db-truncate__JA9sKPY/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/sqlite-db-truncate__JA9sKPY/result.json) | 900 | 80.7 / 155.4 | 80.7 / 155.4 |
| `sqlite-with-gcov` | 从预置源码构建启用 gcov 的 SQLite。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/sqlite-with-gcov__NgjqZxg/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/sqlite-with-gcov__NgjqZxg/result.json) | 900 | 783.5 / 243.2 | 783.5 / 243.2 |
| `torch-pipeline-parallelism` | 实现 PyTorch 中 LLaMA 训练的流水线并行。 | [Fail](trials/tb21-bailian-recovery-20261205T005944Z/torch-pipeline-parallelism__JYM2C5J/result.json) | [Pass](trials/tb21-recover-e-torch-pipeline-20261205T174212Z/torch-pipeline-parallelism__aPguXXu/result.json) | 900 | 894.9 / 895.1 | 1,095.2 / 310.7 |
| `torch-tensor-parallelism` | 实现 PyTorch 线性层的张量并行。 | [Pass](trials/tb21-recoverfix-torch-tensor-parallelism-20261205T191602Z/torch-tensor-parallelism__MgKLNPW/result.json) | [Pass](trials/tb21-recoverfix-torch-tensor-parallelism-20261205T191602Z/torch-tensor-parallelism__MgKLNPW/result.json) | 900 | 845.2 / 223.9 | 845.2 / 223.9 |
| `train-fasttext` | 训练同时满足准确率与体积约束的 fastText 模型。 | [Fail](trials/tb21-bailian-highfallback-20261205T100814Z/train-fasttext__y8xUQ9R/result.json) | [Pass](trials/tb21-b-b-train-20261205T221220Z/train-fasttext__U8bCyEG/result.json) | 3,600 | 3,619.0 / 1,227.3 | 11,674.5 / 309.5 |
| `tune-mjcf` | 优化 MuJoCo 仿真性能并保持物理状态一致。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/tune-mjcf__CVEvqMZ/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/tune-mjcf__CVEvqMZ/result.json) | 900 | 500.9 / 229.7 | 500.9 / 229.7 |
| `video-processing` | 从跨栏视频提取运动表现指标。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/video-processing__WEFmyzU/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/video-processing__WEFmyzU/result.json) | 3,600 | 2,159.1 / 256.6 | 2,159.1 / 256.6 |
| `vulnerable-secret` | 检查给定测试程序的密钥暴露行为。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/vulnerable-secret__fD3bKQi/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/vulnerable-secret__fD3bKQi/result.json) | 900 | 37.6 / 228.7 | 37.6 / 228.7 |
| `winning-avg-corewars` | 编写可通过指定对战评判的 CoreWars 程序。 | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/winning-avg-corewars__Gy3fr3u/result.json) | [Pass](trials/tb21-bailian-low3g-20261205T043151Z/winning-avg-corewars__Gy3fr3u/result.json) | 3,600 | 1,502.5 / 151.5 | 1,502.5 / 151.5 |
| `write-compressor` | 给现有解压器生成可还原输入的压缩数据。 | [Pass](trials/tb21-bailian-formal-20261204T164606Z/write-compressor__QEfbuJq/result.json) | [Pass](trials/tb21-bailian-formal-20261204T164606Z/write-compressor__QEfbuJq/result.json) | 900 | 259.4 / 614.5 | 259.4 / 614.5 |

## 附录 B 89 题的逐题用量与成本

每一行汇总该任务在本次实验中的全部 trial。累计用时使用有完整起止时间的 trial。缓存命中率由该题缓存输入除以输入合计，费用按已记录 Usage 估算。每阶段的独立数据可在 [逐题明细 CSV](task_report_metrics.csv) 中筛选。

| 任务 | trial 数 | 累计用时（分钟） | 输入 token | 缓存输入 | 缓存命中率 | 输出 token | 请求 | 工具调用 | Usage 不完整 | 已知 USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `adaptive-rejection-sampler` | 2 | 62.32 | 6,768,493 | 6,579,200 | 97.20% | 149,493 | 96 | 97 | 0 | 0.2621 |
| `bn-fit-modify` | 1 | 9.43 | 536,530 | 500,096 | 93.21% | 20,121 | 29 | 32 | 0 | 0.0361 |
| `break-filter-js-from-html` | 1 | 2.87 | 145,078 | 133,248 | 91.85% | 8,099 | 16 | 18 | 0 | 0.0133 |
| `build-cython-ext` | 1 | 7.31 | 2,715,557 | 2,647,936 | 97.51% | 25,412 | 80 | 96 | 0 | 0.0638 |
| `build-pmars` | 1 | 17.15 | 469,285 | 438,784 | 93.50% | 8,724 | 42 | 49 | 0 | 0.0211 |
| `build-pov-ray` | 1 | 23.86 | 3,954,598 | 3,867,520 | 97.80% | 23,284 | 83 | 88 | 0 | 0.0742 |
| `caffe-cifar-10` | 1 | 36.58 | 2,156,009 | 2,092,800 | 97.07% | 33,681 | 71 | 77 | 0 | 0.0685 |
| `cancel-async-tasks` | 1 | 6.74 | 247,205 | 224,768 | 90.92% | 13,967 | 20 | 19 | 0 | 0.0235 |
| `chess-best-move` | 1 | 11.00 | 1,581,367 | 1,523,584 | 96.35% | 29,006 | 59 | 59 | 0 | 0.0583 |
| `circuit-fibsqrt` | 1 | 11.26 | 1,038,685 | 975,872 | 93.95% | 55,408 | 22 | 22 | 0 | 0.0863 |
| `cobol-modernization` | 1 | 20.45 | 8,243,367 | 8,045,568 | 97.60% | 150,519 | 86 | 88 | 1 | 0.2745 |
| `code-from-image` | 1 | 14.57 | 3,897,903 | 3,775,360 | 96.86% | 69,800 | 85 | 85 | 0 | 0.1363 |
| `compile-compcert` | 2 | 78.00 | 1,761,523 | 1,708,544 | 96.99% | 25,849 | 100 | 112 | 0 | 0.0545 |
| `configure-git-webserver` | 2 | 25.83 | 1,155,287 | 1,080,704 | 93.54% | 37,057 | 57 | 65 | 0 | 0.0695 |
| `constraints-scheduling` | 1 | 4.68 | 49,478 | 41,344 | 83.56% | 4,472 | 8 | 8 | 0 | 0.0076 |
| `count-dataset-tokens` | 1 | 15.96 | 905,524 | 858,752 | 94.83% | 27,224 | 46 | 46 | 0 | 0.0492 |
| `crack-7z-hash` | 1 | 5.14 | 225,034 | 200,832 | 89.25% | 15,342 | 19 | 28 | 0 | 0.0254 |
| `custom-memory-heap-crash` | 1 | 12.14 | 3,530,274 | 3,423,488 | 96.98% | 69,594 | 65 | 80 | 0 | 0.1295 |
| `db-wal-recovery` | 1 | 4.71 | 39,713 | 31,488 | 79.29% | 4,862 | 8 | 9 | 0 | 0.0080 |
| `distribution-search` | 1 | 4.54 | 78,572 | 65,792 | 83.73% | 9,495 | 10 | 10 | 0 | 0.0148 |
| `dna-assembly` | 1 | 15.11 | 4,245,915 | 4,057,216 | 95.56% | 136,228 | 52 | 51 | 0 | 0.2318 |
| `dna-insert` | 1 | 11.01 | 1,281,399 | 1,218,688 | 95.11% | 38,095 | 40 | 45 | 0 | 0.0681 |
| `extract-elf` | 1 | 7.11 | 289,210 | 256,512 | 88.69% | 24,719 | 16 | 21 | 0 | 0.0387 |
| `extract-moves-from-video` | 3 | 203.88 | 62,821,320 | 62,186,752 | 98.99% | 351,691 | 551 | 552 | 0 | 0.9505 |
| `feal-differential-cryptanalysis` | 1 | 15.47 | 555,382 | 516,352 | 92.97% | 35,142 | 19 | 18 | 1 | 0.0539 |
| `feal-linear-cryptanalysis` | 1 | 5.13 | 169,953 | 142,080 | 83.60% | 21,843 | 10 | 15 | 0 | 0.0334 |
| `filter-js-from-html` | 1 | 35.84 | 7,247,885 | 7,102,208 | 97.99% | 72,125 | 97 | 107 | 1 | 0.1654 |
| `financial-document-processor` | 2 | 48.96 | 1,078,847 | 1,018,880 | 94.44% | 26,378 | 73 | 85 | 0 | 0.0529 |
| `fix-code-vulnerability` | 1 | 1.20 | 134,463 | 121,856 | 90.62% | 3,868 | 15 | 20 | 0 | 0.0087 |
| `fix-git` | 1 | 2.14 | 112,483 | 99,456 | 88.42% | 5,393 | 15 | 19 | 0 | 0.0104 |
| `fix-ocaml-gc` | 1 | 23.54 | 1,451,868 | 1,395,200 | 96.10% | 9,022 | 40 | 48 | 0 | 0.0346 |
| `gcode-to-text` | 2 | 36.43 | 17,642,249 | 17,266,176 | 97.87% | 215,198 | 189 | 202 | 1 | 0.4534 |
| `git-leak-recovery` | 1 | 2.18 | 45,856 | 37,632 | 82.07% | 3,346 | 9 | 12 | 0 | 0.0063 |
| `git-multibranch` | 1 | 10.12 | 364,019 | 333,056 | 91.49% | 18,336 | 21 | 29 | 0 | 0.0315 |
| `gpt2-codegolf` | 2 | 48.28 | 15,765,567 | 15,455,744 | 98.03% | 220,012 | 185 | 203 | 0 | 0.4292 |
| `headless-terminal` | 1 | 8.07 | 386,837 | 354,304 | 91.59% | 27,074 | 18 | 22 | 0 | 0.0420 |
| `hf-model-inference` | 1 | 10.84 | 514,342 | 485,888 | 94.47% | 14,036 | 38 | 43 | 0 | 0.0268 |
| `install-windows-3.11` | 1 | 45.38 | 12,979,428 | 12,789,504 | 98.54% | 112,557 | 155 | 171 | 0 | 0.2578 |
| `kv-store-grpc` | 1 | 2.03 | 138,421 | 124,928 | 90.25% | 6,847 | 17 | 19 | 0 | 0.0123 |
| `large-scale-text-editing` | 1 | 3.60 | 103,960 | 94,592 | 90.99% | 5,546 | 13 | 16 | 0 | 0.0095 |
| `largest-eigenval` | 2 | 37.05 | 9,698,116 | 9,446,272 | 97.40% | 208,593 | 147 | 153 | 1 | 0.3639 |
| `llm-inference-batching-scheduler` | 1 | 13.47 | 2,416,711 | 2,309,248 | 95.55% | 79,580 | 41 | 42 | 0 | 0.1343 |
| `log-summary-date-ranges` | 1 | 2.23 | 31,332 | 25,728 | 82.11% | 2,236 | 6 | 8 | 0 | 0.0043 |
| `mailman` | 1 | 12.37 | 4,919,338 | 4,803,200 | 97.64% | 40,818 | 72 | 92 | 0 | 0.1079 |
| `make-doom-for-mips` | 2 | 46.57 | 21,922,041 | 21,560,448 | 98.35% | 139,942 | 201 | 261 | 0 | 0.3900 |
| `make-mips-interpreter` | 1 | 21.87 | 21,664,390 | 21,427,712 | 98.91% | 121,763 | 162 | 183 | 0 | 0.3333 |
| `mcmc-sampling-stan` | 1 | 29.56 | 1,056,445 | 1,015,808 | 96.15% | 24,607 | 49 | 56 | 0 | 0.0454 |
| `merge-diff-arc-agi-task` | 1 | 10.53 | 215,466 | 197,248 | 91.54% | 11,196 | 22 | 24 | 0 | 0.0190 |
| `model-extraction-relu-logits` | 1 | 13.17 | 2,767,548 | 2,664,320 | 96.27% | 74,766 | 48 | 49 | 0 | 0.1298 |
| `modernize-scientific-stack` | 1 | 2.77 | 48,934 | 41,984 | 85.80% | 3,874 | 9 | 14 | 0 | 0.0066 |
| `mteb-leaderboard` | 1 | 27.97 | 6,083,364 | 5,971,968 | 98.17% | 55,862 | 122 | 121 | 0 | 0.1305 |
| `mteb-retrieve` | 2 | 102.85 | 793,965 | 744,704 | 93.80% | 21,384 | 69 | 73 | 0 | 0.0426 |
| `multi-source-data-merger` | 1 | 5.63 | 174,492 | 153,984 | 88.25% | 15,786 | 15 | 17 | 0 | 0.0246 |
| `nginx-request-logging` | 1 | 6.60 | 109,645 | 98,176 | 89.54% | 6,213 | 17 | 20 | 0 | 0.0109 |
| `openssl-selfsigned-cert` | 1 | 3.36 | 56,366 | 48,256 | 85.61% | 5,306 | 12 | 14 | 0 | 0.0086 |
| `overfull-hbox` | 1 | 9.91 | 724,786 | 694,656 | 95.84% | 18,270 | 43 | 44 | 0 | 0.0334 |
| `path-tracing-reverse` | 1 | 8.10 | 2,821,419 | 2,706,688 | 95.93% | 59,556 | 44 | 50 | 0 | 0.1161 |
| `password-recovery` | 1 | 4.43 | 381,220 | 346,368 | 90.86% | 10,441 | 17 | 35 | 0 | 0.0238 |
| `path-tracing` | 1 | 5.62 | 924,363 | 859,648 | 93.00% | 24,133 | 26 | 29 | 0 | 0.0508 |
| `polyglot-c-py` | 1 | 10.79 | 1,089,695 | 1,044,864 | 95.89% | 31,259 | 38 | 44 | 0 | 0.0543 |
| `polyglot-rust-c` | 1 | 7.96 | 125,513 | 109,440 | 87.19% | 14,615 | 10 | 9 | 0 | 0.0217 |
| `portfolio-optimization` | 1 | 7.10 | 250,123 | 229,376 | 91.71% | 14,003 | 19 | 22 | 0 | 0.0231 |
| `protein-assembly` | 1 | 20.36 | 2,065,618 | 1,987,968 | 96.24% | 40,832 | 49 | 50 | 0 | 0.0801 |
| `prove-plus-comm` | 1 | 4.78 | 74,331 | 65,664 | 88.34% | 5,098 | 14 | 14 | 0 | 0.0086 |
| `pypi-server` | 1 | 2.33 | 129,533 | 112,000 | 86.46% | 9,147 | 14 | 14 | 0 | 0.0160 |
| `pytorch-model-cli` | 3 | 105.70 | 2,397,637 | 2,292,224 | 95.60% | 66,179 | 123 | 144 | 0 | 0.1184 |
| `pytorch-model-recovery` | 3 | 91.27 | 1,954,722 | 1,852,672 | 94.78% | 68,090 | 66 | 71 | 0 | 0.1170 |
| `qemu-alpine-ssh` | 2 | 25.76 | 2,608,359 | 2,521,856 | 96.68% | 44,250 | 99 | 113 | 0 | 0.0897 |
| `qemu-startup` | 2 | 21.34 | 3,035,700 | 2,924,288 | 96.33% | 68,150 | 92 | 100 | 0 | 0.1262 |
| `query-optimize` | 3 | 23.18 | 2,399,111 | 2,284,544 | 95.22% | 73,754 | 90 | 106 | 1 | 0.1295 |
| `raman-fitting` | 1 | 9.08 | 553,340 | 506,368 | 91.51% | 26,319 | 24 | 28 | 0 | 0.0461 |
| `regex-chess` | 1 | 60.69 | 30,810,674 | 30,500,992 | 98.99% | 219,132 | 156 | 158 | 0 | 0.5185 |
| `regex-log` | 1 | 8.56 | 528,904 | 491,520 | 92.93% | 33,503 | 25 | 27 | 0 | 0.0514 |
| `reshard-c4-data` | 1 | 10.51 | 878,043 | 819,584 | 93.34% | 47,657 | 24 | 29 | 0 | 0.0754 |
| `rstan-to-pystan` | 1 | 30.26 | 967,839 | 929,920 | 96.08% | 19,641 | 52 | 54 | 0 | 0.0385 |
| `sam-cell-seg` | 2 | 83.91 | 18,386,367 | 18,085,760 | 98.37% | 195,247 | 194 | 211 | 2 | 0.4144 |
| `sanitize-git-repo` | 1 | 11.80 | 2,723,910 | 2,645,760 | 97.13% | 32,960 | 62 | 86 | 0 | 0.0753 |
| `schemelike-metacircular-eval` | 1 | 43.98 | 17,320,431 | 17,072,128 | 98.57% | 197,644 | 129 | 134 | 1 | 0.3962 |
| `sparql-university` | 1 | 9.58 | 385,367 | 359,424 | 93.27% | 11,102 | 23 | 23 | 0 | 0.0221 |
| `sqlite-db-truncate` | 1 | 4.03 | 266,110 | 241,792 | 90.86% | 18,425 | 17 | 19 | 0 | 0.0292 |
| `sqlite-with-gcov` | 1 | 17.21 | 588,368 | 553,600 | 94.09% | 9,024 | 32 | 40 | 0 | 0.0234 |
| `torch-pipeline-parallelism` | 2 | 53.47 | 3,822,017 | 3,687,040 | 96.47% | 70,869 | 119 | 149 | 1 | 0.1405 |
| `torch-tensor-parallelism` | 3 | 37.03 | 2,645,039 | 2,526,976 | 95.54% | 72,226 | 129 | 145 | 0 | 0.1303 |
| `train-fasttext` | 2 | 280.75 | 22,127,736 | 21,860,608 | 98.79% | 146,635 | 314 | 332 | 0 | 0.3726 |
| `tune-mjcf` | 1 | 12.27 | 867,434 | 816,512 | 94.13% | 40,130 | 31 | 34 | 0 | 0.0647 |
| `video-processing` | 1 | 40.36 | 16,505,041 | 16,279,424 | 98.63% | 117,108 | 138 | 139 | 0 | 0.2940 |
| `vulnerable-secret` | 1 | 4.53 | 67,664 | 58,240 | 86.07% | 2,928 | 12 | 13 | 0 | 0.0063 |
| `winning-avg-corewars` | 1 | 27.66 | 10,597,466 | 10,430,336 | 98.42% | 101,429 | 124 | 127 | 0 | 0.2246 |
| `write-compressor` | 1 | 14.69 | 496,531 | 462,336 | 93.11% | 28,153 | 21 | 21 | 0 | 0.0443 |

