# MCode 上下文管理对齐 My-Pi-Agent：实现与量化验收

日期：2026-12-04

## 0. 结论

三项实现任务均已完成，未推倒现有架构：

- **Stable Prefix**：复用现有 append-only Session Tree、`CompactionEntry` 和 `ContextManager`，没有新增 Epoch Manager。30 轮、100 轮、多轮压缩、重启、Fork/Rewind、分支隔离均有自动化测试。
- **Tool Output Offload**：移植 MyPi `budget_tool_results()` 的思路，新增 `context/offload.py`，默认阈值 20,000 字符、预览 2,000 字符，会话历史不被改写。
- **File Operation Footprint**：移植 MyPi `extract_file_operations()`，只从明确的文件工具调用提取，合并进现有六字段摘要的 `critical_context`，不新增摘要字段，不解析 Bash。

量化结果分为两类，全文严格区分：

- **真实 Provider Usage**：仅用于 Prefix Cache 基线分析，来自既有 404 次 DeepSeek Flash 调用；不是本次改动后的 A/B 成绩。
- **MCode Token Estimator 估算**：用于离线压缩实验；所有“Token”均标注为估算值，不描述为真实 Token。

全量 Python 测试：**294 passed**。TUI 构建与测试通过。离线压缩实验无 API 费用。

---

## 1. MCode 与 MyPi 的实现差异

| 维度 | My-Pi-Agent | 本次 MCode | 差异原因 |
|---|---|---|---|
| 前缀稳定性 | 依赖 append-only 消息与 compaction 缓存 | 复用 Session Tree / `CompactionEntry`，压缩后形成新 Epoch；未新增管理器 | 保持 MCode 现有架构 |
| 工具输出落盘 | `budget_tool_results()`：`results_dir/<tool_call_id>.txt`，超 20k 字符写文件并替换为预览 | `offload_tool_outputs()`：内容寻址文件名 `callid-sha256[:12].txt`，原子写入，幂等 | 防止多工具/重复构建覆盖；不改变历史 |
| 落盘时机 | 仅在超出软预算时作为“免费层” | 只要单个 tool 结果超阈值就落盘，再重新计算预算 | 让大结果不触发不必要的摘要；更利于稳定前缀 |
| 失败降级 | `OSError` 保留原文 | 同样保留原文；目录缺失/禁用时直接跳过 | 一致 |
| 文件操作提取 | `extract_file_operations()` 扫描 assistant `metadata.tool_calls` | 同思路，适配 MCode 的 `read` / `write` / `edit` 工具名，并保留别名 | 不解析 Bash |
| 文件操作继承 | 从上一版摘要的 XML 块继承 | 从 `critical_context` 的 `<read-files>` / `<modified-files>` 继承，并在合并前剥离模型回显块 | 不新增六字段摘要字段 |
| 摘要结构 | 自由摘要 | 继续使用 MCode 固定六字段 | 不破坏已有 Fact Recall 成果 |
| 分块压缩 | 有 | 保留 MCode 现有分块压缩与 UNKNOWN 注入 | 不重构 |

关键设计选择：**没有新建 Epoch Manager，也没有重构 `ContextManager` 或 `Session`**。压缩条目本身即新 Epoch 的边界；上下文视图由“指令 + 最新压缩摘要 + retained tail + 新消息”确定性构建。

---

## 2. 实际移植的 MyPi 源码与对应文件

| MyPi 源码 | 本次对应实现 | 移植内容 |
|---|---|---|
| `src/my_agent_core/context.py` → `budget_tool_results()` | `python/src/mcode/context/offload.py` | 阈值判断、外置文件、2,000 字符预览、`OSError` 安全降级、不修改原消息 |
| `src/my_agent_core/context.py` → `extract_file_operations()` | `python/src/mcode/context/footprint.py` | tool call 扫描、read/modify 分类、路径别名、去重保序、上一版摘要继承 |
| `src/my_agent_core/context.py` → `format_file_operations()` | `python/src/mcode/context/footprint.py` | `<read-files>` / `<modified-files>` XML 块 |
| `src/my_agent_core/context.py` → `ContextSessionBridge.results_dir()` | `Session.tool_results_dir` | 每个 Session 独立 `tool-results/<session_id>` 目录 |
| Stable Prefix 设计与测试 | `python/tests/core/test_context_stable_prefix.py` | 前缀不变、Epoch 追加、多轮压缩、重启、Fork/Rewind、分支隔离 |

说明：落盘实现是**按 MCode 约束适配**，不是逐行复制。MyPi 用 `tool_call_id` 直接命名，MCode 增加内容哈希后缀，解决“同一调用重复构建/内容变化”时的覆盖与幂等性问题。

---

## 3. 三项实现任务完成情况

### 任务 1：Stable Prefix

**实现方式**

- 未压缩时：历史只追加，已有消息字典和顺序不变。
- 压缩后：`CompactionEntry` 固化 `summary`、覆盖范围和 retained tail；后续请求只追加新消息。
- 重启/Fork/Rewind/分支切换：继续由 Session Tree 的 entry 关系决定可见历史，不引入额外缓存状态。
- 没有新增 Epoch Manager；`CompactionEntry` 就是 Epoch 边界。

**测试覆盖**

`python/tests/core/test_context_stable_prefix.py`，6 个测试：

- 30 轮连续对话：每次追加后，上一视图是下一视图的精确前缀。
- 100 轮连续对话：同上。
- 多轮压缩（15 轮、小窗口）：每次压缩产生以摘要开头的新 Epoch，后续视图扩展该 Epoch，至少 2 次压缩。
- 重启恢复：重新打开 Session 后消息完全一致；继续追加仍保持前缀。
- Fork / Rewind：从压缩后的 head Fork 得到一致视图；Rewind 到压缩前 entry 会正确丢弃压缩，回到旧 Epoch。
- 分支隔离：无压缩的分支不会继承另一分支的压缩摘要。

### 任务 2：Tool Output Offload

**实现方式**

- `OffloadPolicy(enabled=True, max_chars=20_000, preview_chars=2_000)`。
- 只处理 `role == "tool"` 且 content 为字符串、长度超过阈值的结果。
- 完整内容写入 Session 同级 `tool-results/<session_id>/`。
- 视图替换为：

  ```text
  [Tool output persisted outside the session log]
  Path: <绝对路径>
  Preview (2000 of N characters):
  <前 2000 字符>
  [End of preview. Read the path above for the complete result.]
  ```

- 文件名：`安全化 tool_call_id + "-" + sha256(content)[:12] + ".txt"`。
- 原子写入：临时文件 + `fsync` + `os.replace`。
- 重复构建：若目标文件内容一致则跳过写入，不产生重复文件。
- 落盘失败：`OSError` 时保留完整原文，安全降级。
- 落盘发生在预算判断之前；落盘后重新测量 Token，若已低于阈值则不再调用摘要模型。
- Session JSONL 原始工具结果不被改写。

**测试覆盖**

`python/tests/core/test_context_offload.py`，8 个测试：

- 小结果不落盘。
- 大结果成功落盘。
- 预览长度正确（2,000 字符）。
- 通过文件路径可读回完整内容。
- 落盘失败安全降级。
- 重启后仍可读取外置结果。
- 多个工具结果不会互相覆盖，Tool Call / Tool Result 配对保持。
- 重复构建不产生重复文件；落盘后预算重新计算并避免不必要的摘要调用。
- 禁用策略时不落盘。

### 任务 3：File Operation Footprint

**实现方式**

- 新增 `context/footprint.py`。
- 读取工具：`read`、`read_file`、`view`、`cat`、`read_symbol`。
- 修改工具：`write`、`edit`、`write_file`、`edit_file`、`patch`、`modify`。
- 路径字段兼容 `path`、`file_path`、`filename`、`file`；兼容 OpenAI `function.arguments` JSON 字符串。
- 路径规范化并去重保序。
- 从上一版摘要的 `critical_context` 解析 `<read-files>` / `<modified-files>`，跨压缩继承。
- 新摘要生成后，先剥离模型回显的旧块，再写入规范块，避免重复。
- 不解析任意 Bash 命令。
- 不新增摘要字段，仍为六个字段。

**测试覆盖**

`python/tests/core/test_context_footprint.py`，6 个测试：

- 读取记录正确。
- 修改记录正确。
- 路径去重。
- 跨压缩继承。
- 重启恢复。
- 分支隔离且不重复。

---

## 4. 修改与新增文件清单

### 新增

| 文件 | 作用 |
|---|---|
| `python/src/mcode/context/offload.py` | 工具输出外置、预览、幂等落盘、失败降级 |
| `python/src/mcode/context/footprint.py` | 文件读写足迹提取、继承、格式化、合并 |
| `python/tests/core/test_context_stable_prefix.py` | Stable Prefix 专项测试 |
| `python/tests/core/test_context_offload.py` | Tool Output Offload 专项测试 |
| `python/tests/core/test_context_footprint.py` | File Operation Footprint 专项测试 |
| `python/scripts/context_evaluation_compression.py` | 离线压缩率评测，无 API 调用 |
| `python/scripts/context_cache_usage_analysis.py` | 既有真实 Usage 缓存字段分析 |
| `docs/archive/context-management/evidence/context-compression-evaluation.json` | 压缩率原始结果 |
| `docs/archive/context-management/evidence/context-cache-usage-analysis.json` | 缓存率原始结果 |
| `docs/archive/context-management/implementation-validation.md` | 本报告 |

### 修改

| 文件 | 修改 |
|---|---|
| `python/src/mcode/context/models.py` | `ContextView` 增加原始/外置统计字段 |
| `python/src/mcode/context/manager.py` | 预算判断前执行 offload，重新测量，返回 offload 统计 |
| `python/src/mcode/context/compaction.py` | 摘要合并文件操作足迹，跨分块继承 |
| `python/src/mcode/context/__init__.py` | 导出 `OffloadPolicy` |
| `python/src/mcode/session/manager.py` | 新增 `Session.tool_results_dir` |
| `python/src/mcode/session/store.py` | 删除 Session 时清理外置结果目录 |

未修改 `TokenEstimator`，未新增第三方 Python 依赖。

---

## 5. A. Prefix Cache Hit Rate：真实数据与边界

### 5.1 数据来源

- 来源文件：`docs/archive/context-management/evidence/context-evaluation-real-model.json`
- Provider：DeepSeek Flash
- 调用数：404
- 该数据产生于本次实现之前，是**既有基线**，不是本次 Stable Prefix 改动后的收益。
- 本次没有发起任何付费 API 请求，因此不能声称“缓存命中率提升”。

### 5.2 字段语义校验

DeepSeek Usage 中：

- `prompt_tokens` 是**总输入 Token**。
- `prompt_cache_hit_tokens` 是其中命中缓存的 Token。
- `prompt_cache_miss_tokens = prompt_tokens - prompt_cache_hit_tokens`。
- `prompt_tokens_details.cached_tokens` 与 `prompt_cache_hit_tokens` 重复，不能再次相加。

对 404 次调用逐条校验，三项均 404/404 通过：

- `prompt_tokens == hit + miss`
- `cache_miss == prompt_tokens - hit`
- `cached_detail == hit`

统一定义：

```text
Cache Hit Rate = prompt_cache_hit_tokens / prompt_tokens
```

### 5.3 汇总结果

| 指标 | 数值 |
|---|---:|
| 总输入 Token | 609,279 |
| 缓存命中 Token | 65,149 |
| 未命中输入 Token | 544,130 |
| **缓存命中率** | **10.69%** |

### 5.4 按请求阶段

| 阶段 | 调用数 | 命中 Token | 总输入 Token | 命中率 |
|---|---:|---:|---:|---:|
| continuation | 61 | 10,368 | 87,721 | 11.82% |
| summary | 267 | 54,781 | 473,758 | 11.56% |
| summary_readback | 76 | 0 | 47,800 | 0.00% |

解读：

- continuation 和 summary 有一定缓存复用，但整体仍以未命中为主。
- summary_readback 为 0%，说明当时的回读请求没有形成有效前缀复用。
- 这是对现有行为的诊断，不是本次优化后的成绩。

### 5.5 按任务

| 任务 | 命中/总输入 | 命中率 |
|---|---:|---:|
| dialogue-1 | 13,696 / 38,530 | 35.55% |
| tool_dense-1 | 12,416 / 48,326 | 25.69% |
| interrupted-1 | 12,413 / 71,259 | 17.42% |
| multi_chunk-1 | 15,744 / 134,764 | 11.68% |
| long-tool-chain | 8,448 / 203,700 | 4.15% |
| interrupted-2 | 1,152 / 30,256 | 3.81% |
| tool_dense-2 | 384 / 16,361 | 2.35% |
| multi_chunk-2 | 768 / 56,041 | 1.37% |
| dialogue-2 | 128 / 10,042 | 1.27% |

任务间差异很大，说明缓存命中受任务阶段、前缀长度和请求形态影响；不能用单一数字代表所有场景。

### 5.6 证据边界

- **没有真实 Usage 证明 Stable Prefix 提升了缓存命中率。**
- 前缀稳定性测试只能证明“消息前缀稳定”，不能替代缓存命中率。
- 若要形成 A/B 缓存收益，需要未来用同一 Provider、同一任务集记录改动前后真实 Usage；本次按约束未产生付费调用。
- MyPi 的上游评测结果仅作为参考，不写成 MCode 成绩。

---

## 6. B. Context Compression Ratio：离线可复现实验

### 6.1 方法

脚本：`python/scripts/context_evaluation_compression.py`

- 无网络、无 API、无付费调用。
- 使用 MCode `TokenEstimator`（`serialized-chars-v1`）估算 Token。
- 使用确定性 extractive summarizer，保证可复现。
- 数据集 SHA-256：`88cdcb033265af92980efab4105ea789252b2a392cd7040a2b06648e93355c86`（见 JSON artifact）。
- 覆盖：普通长对话、长文本、工具密集、大型工具结果、多轮连续压缩、压缩后继续执行。

统一定义：

```text
摘要压缩率 = 1 - 压缩后上下文 Token / 压缩前上下文 Token
```

对发生 offload 的用例，同时给出：

```text
offload 基线 = 落盘后、摘要前的 Token
摘要压缩率 = 1 - 最终 Token / offload 基线
综合压缩率 = 1 - 最终 Token / 原始 Token
```

这样 offload 收益与摘要收益不混算。

### 6.2 总表（全部为 MCode Token Estimator 估算值）

| 任务 | 原始字符 | 最终字符 | 原始 Token | 最终 Token | 摘要压缩率 | 综合压缩率 | 压缩次数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 普通长对话 `10k-dialogue` | 21,801 | 6,013 | 5,450 | 1,503 | 72.42% | 72.42% | 1 |
| 长文本 `50k-text` | 106,383 | 6,729 | 26,595 | 1,682 | 93.68% | 93.68% | 1 |
| 工具密集 `long-tool-chain` | 507,985 | 13,839 | 126,996 | 3,459 | 96.67% | 97.28% | 1 |
| 大型工具结果 | 132,957 | 13,057 | 33,239 | 3,264 | 0.00% | 90.18% | 0 |
| 多轮连续压缩 | 41,205 | 2,857 | 10,301 | 714 | 93.07% | 93.07% | 17 |
| 压缩后继续执行 | 59,688 | 769 | 14,922 | 192 | 98.71% | 98.71% | 2 |

Token 节省量：

| 任务 | 摘要节省 | 综合节省 |
|---|---:|---:|
| 普通长对话 | 3,947 | 3,947 |
| 长文本 | 24,913 | 24,913 |
| 工具密集 | 100,360 | 123,537 |
| 大型工具结果 | 0 | 29,975 |
| 多轮连续压缩 | 9,587 | 9,587 |
| 压缩后继续执行 | 14,730 | 14,730 |

关键观察：

- 普通长对话压缩率相对温和（72.42%），因为保留的近期上下文比例更高。
- 长文本与多轮压缩稳定在 93% 左右。
- 工具密集场景摘要本身贡献 96.67%，offload 额外把综合压缩率推到 97.28%。
- 大型工具结果场景 **0 次摘要压缩**，仅靠 offload 就减少 90.18% 的上下文 Token，证明两类收益可以清晰分离。
- 压缩后继续执行用例完成 2 次压缩，续接请求成功，最终视图在预算内。

### 6.3 Tool Output Offload 单独收益

| 用例 | 外置文件数 | 工具内容字符（前→后） | 工具内容压缩率 | 上下文 Token 节省 | 上下文 Token 压缩率 |
|---|---:|---:|---:|---:|---:|
| 工具密集 | 1 | 94,984 → 2,274 | 97.61% | 23,177 | 18.25% |
| 大型工具结果 | 4 | 127,684 → 9,084 | 92.89% | 29,975 | 90.18% |

说明：

- 这里的“上下文 Token 节省”只计算 offload 带来的减少，不包含摘要压缩。
- 工具密集场景中，offload 只减少 18.25% 的原始上下文；剩余压缩来自摘要。
- 大型工具结果场景没有触发摘要，90.18% 全部来自 offload。
- 外置文件保留完整内容，模型可通过现有 `read` 工具读取；Session JSONL 历史未被改写。

### 6.4 与既有离线结果的关系

仓库已有 `docs/archive/context-management/evidence/context-evaluation-offline.json` 的历史结果：

- 10k-dialogue：10,756 → 2,502（76.74%）
- 50k-text：50,932 → 1,866（96.34%）
- long-tool-chain：241,968 → 6,552（97.29%）

本次实验使用同一类任务但重新构造了可复现输入，并补充了大型工具结果、多轮压缩和压缩后续接。两批结果数量级一致，但**不应把两批数字混为同一实验**；本报告主表只引用本次 artifact。

### 6.5 数据来源声明

- 本节所有 Token 均为 **MCode Token Estimator 估算**，不是 Provider 真实 Usage。
- 本次离线实验没有调用模型 API，因此没有真实 Token 账单数据。
- 不得将这些压缩率描述为“真实 API Token 节省”。

---

## 7. C. Fact Recall：已有实验结果引用

本项未重新实现、未重新评测。以下数字来自既有真实模型评测：

来源：`docs/archive/context-management/real-model-evaluation.md`

| 指标 | 结果 |
|---|---:|
| 关键信息召回率（完整视图 Fact Recall） | **95.00%** |
| 约束保留率（Constraint Retention） | **100%** |
| 任务续接成功率 | **7/8** |

同一份既有评测还记录了完整视图的结构化摘要优势，以及 UNKNOWN 工具状态保留机制。本次改动只做增量集成，未改动六字段结构、UNKNOWN 注入和分块压缩，因此沿用该结果作为既有成果引用，不表述为本次新实验。

---

## 8. 测试与回归

### 8.1 新增专项测试

| 测试文件 | 测试数 | 结果 |
|---|---:|---|
| `test_context_stable_prefix.py` | 6 | 通过 |
| `test_context_offload.py` | 8 | 通过 |
| `test_context_footprint.py` | 6 | 通过 |

覆盖用户要求的全部场景，包括 30/100 轮、多轮压缩、重启、Fork/Rewind、分支隔离、小结果/大结果、预览长度、完整读取、失败降级、多工具覆盖、配对、幂等、预算重算、读取/修改去重、跨压缩继承。

### 8.2 专项回归

命令：

```bash
cd python
PATH=/tmp/opencode/bin:$PATH PYTHONPATH=src .venv/bin/python -m pytest -q \
  tests/core/test_context_stable_prefix.py \
  tests/core/test_context_offload.py \
  tests/core/test_context_footprint.py \
  tests/core/test_context_compaction.py \
  tests/core/test_context_budget.py \
  tests/core/test_context_safety_boundary.py \
  tests/core/test_harness_session.py \
  tests/core/test_session_store.py \
  tests/core/test_session_tree.py \
  tests/coding/test_tools.py
```

结果：**82 passed**。

### 8.3 全量 Python 测试

```bash
cd python
PATH=/tmp/opencode/bin:$PATH PYTHONPATH=src .venv/bin/python -m pytest -q
```

结果：**294 passed in 20.10s**。

说明：环境原本未安装 ripgrep，导致 `test_search_filters_and_bounds[False]` 因缺少 `rg` 失败。本次将 ripgrep 14.1.1 下载到 `/tmp/opencode/bin` 并仅在该测试命令的 `PATH` 中启用；未修改测试、未降低断言、未写入项目依赖。安装后全量测试全部通过。

### 8.4 TUI

在 `tui/` 执行 `npm test`：TypeScript 构建成功，4/4 Node 测试通过。

### 8.5 Lint / 类型检查

- Python 项目未配置独立 lint 或类型检查命令（`pyproject.toml` 仅配置 pytest）。
- TUI 已通过 `tsc` 构建，相当于类型检查。
- 未引入新的 Python 第三方依赖。

---

## 9. 性能、成本与已知边界

### 性能

- Offload 只在单个 tool 结果超过 20,000 字符时触发，普通消息零开销。
- 文件写入为原子写；重复构建会读取已有文件校验内容，内容一致则不重写。
- 哈希计算与写入是线性的，相对一次模型请求可忽略。
- 压缩路径未增加额外模型调用；offload 后预算下降可**减少**摘要调用。
- Stable Prefix 复用现有确定性视图构建，没有新增持久化索引。

### 成本

- 本次未产生任何 API 费用。
- 离线压缩实验完全本地运行。
- 缓存分析只读取既有 JSON artifact。
- 若未来做缓存 A/B，需要单独预算和真实 Provider 调用。

### 已知边界

1. 只处理字符串形式的 tool content；列表/多模态内容不落盘。
2. 不做跨会话 Memory，不做图片资产外置。
3. 外置文件位于 Session 目录；模型通过现有文件工具读取，是否需审批取决于工作区策略；review 模式下工作区外路径可能触发审批。
4. 文件足迹只识别明确文件工具调用，不解析 Bash，因此通过 shell 修改的文件不会被记录。
5. 压缩实验使用确定性 extractive summarizer，不代表真实模型摘要质量；真实模型 Fact Recall 引用既有 95% 结果。
6. Prefix Cache 数据是改动前基线，不能证明本次提升；Stable Prefix 测试只证明前缀稳定。
7. 压缩率是估算 Token 口径，不是 Provider 账单口径。

---

## 10. 封版建议

**实现层面：达到封版条件。**

- 三项能力均已落地并有专项测试。
- 保留 MCode 现有 Session Tree、JSONL、CompactionEntry、六字段摘要、Retained Tail、分块压缩和 Token Estimator。
- 无新 Epoch Manager，无 ContextManager 重构，无新第三方依赖。
- 全量 294 个 Python 测试与 TUI 测试通过。

**量化层面：可有条件封版。**

- Context Compression Ratio 与 Tool Output Offload 收益均有可复现离线数据和独立 artifact，适合写进简历。
- Stable Prefix 有 30/100 轮、多轮压缩、重启、Fork/Rewind、分支隔离测试支撑。
- Prefix Cache Hit Rate 只有改动前的真实基线（10.69%），**不能声称本次优化提升了缓存命中率**。

建议简历表述使用以下边界清晰的版本：

> 为 MCode 实现上下文压缩与工具输出外置：在离线可复现任务集上，普通长对话上下文减少 72.4%，长文本减少 93.7%，工具密集场景综合减少 97.3%；大型工具结果仅靠外置减少 90.2%，且不触发摘要。实现 30/100 轮稳定前缀、重启/Fork/Rewind/分支隔离测试；全量 294 个 Python 测试通过。

不要写：

> 缓存命中率提升到 10.69%。

应写：

> 基于既有 404 次真实调用分析，缓存命中率基线为 10.69%（65,149 / 609,279）；本次未进行付费 A/B，因此不声称提升。

在该表述下，亮点二可以封版；若硬性要求“缓存命中率提升”的因果证据，则当前数据不足，需后续真实 A/B 评测补齐。