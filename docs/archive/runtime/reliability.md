# MCode Agent Runtime 综合可靠性测试

## 0. 实验摘要

在生产基线 `9426298` 上，对 4 类关键正确性边界的 12 项场景逐项执行 10 轮，共完成 120 轮独立验证，实际通过 120 轮。测试执行时直接核验 Session JSONL、模型请求、Handler 记录、进程存活状态和独立账本。测试范围内未发现结果错配、受控进程残留、未授权执行、Runtime 恢复阶段自动重放或重复外部副作用。

| 指标 | 实际结果 |
| --- | --- |
| 关键正确性边界 / 独立场景 | 4 / 12 |
| 计划 / 执行 / 通过 | 120 / 120 / 120 |
| 失败 / 跳过 / 未执行 / 超时 | 0 / 0 / 0 / 0 |
| 轮次通过率 | 100.0% |
| pytest 用例实例 / 执行次数 | 28 / 280 |
| 工具调用结果错配 | 0 / 160 次适用检查 |
| 受控进程残留 | 0 / 110 次适用检查 |
| 未授权工具执行 | 0 / 80 次适用检查 |
| Runtime 恢复阶段自动重放 | 0 / 20 次适用检查 |
| 重复外部副作用 | 0 / 20 次适用检查 |

## 1. 实验背景与目标

MCode 已有 Generic Agent Core、Generic Harness Runtime 和 Coding Runtime。已有回归测试覆盖若干正确性边界，本实验将对应场景组合为一个可重放矩阵，量化实际通过的场景轮次，并保留工具、权限、崩溃恢复和进程回收的独立核验记录。

重点验证三种不同的崩溃顺序。工具调用已持久化但尚未执行、外部副作用已写入但 ToolResult 尚未提交、ToolResult 已提交但 Run 尚无终态。三种顺序要求恢复时对历史有不同的处理。

## 2. 实验范围与边界

- **A 工具执行与并发一致性**。并行批次、串行降级、局部失败、超时、参数与审批治理。
- **B 取消与资源回收**。模型流和退避、审批等待、前台 Bash、后台进程组及运行边界。
- **C 崩溃恢复**。真实进程退出、外部副作用账本、工具结果提交边界和恢复后的模型视图。
- **D 生命周期与持久化**。四类 Run 终态、Observer、Session 损坏尾部和重复打开。

实验离线使用模拟 Provider。上下文压缩质量、模型能力排名、分布式或网络文件系统、电源中断均在本次范围之外。资源回收结论限于 Runner 管理的 POSIX 进程组，正常 Run 完成后保留的后台任务属于预期行为。

## 3. 实验环境

| 项目 | 实际配置 |
| --- | --- |
| Git Commit | `94262980e0249a870d6d1ba999d12327116d58f5` |
| 操作系统 | Ubuntu 22.04.5 LTS，`Linux-6.18.33.2-microsoft-standard-WSL2-x86_64-with-glibc2.35` |
| CPU | Intel(R) Core(TM) i9-14900HX，可见 8 逻辑 CPU，进程亲和性 8 |
| 内存 | Linux 可见 12,248,700 KiB（11.68 GiB） |
| Python 版本 | 3.15.2 |
| 主要依赖版本 | pytest 9.1.1，anyio 4.15.1，pydantic 2.13.5，filelock 3.32.6，httpx 0.28.1，openai 3.13.0，anthropic 1.5.0 |
| Provider 或模型 | 确定性本地模拟 Provider，使用测试模型 ID |
| 实验日期 | 2026-12-03T16:31:41+08:00 开始 |

生产基线由 Git Commit 标识，执行资产使用本报告中的脚本与测试修改。实验未改动 `python/src/` 或 `tui/src/`。

## 4. 实验设计

### 场景轮次和用例

每个矩阵编号代表一个场景，包含一个或多个已有 pytest 用例或参数实例。每个场景计划执行 10 轮，每轮启动独立 pytest 进程并分配独立 `--basetemp`。基于 pytest JUnit 结果判定该轮。只有全部子用例通过且 pytest 正常退出才算一轮通过。

$$
\text{通过率}=\frac{\text{通过轮次}}{\text{计划轮次}}\times100\%
$$

计划轮次为通过、失败、跳过、未执行和超时轮次之和，每轮只计入一种状态。

采用确定性正确性验证，对照组不适用。A01 用同步事件固定两种相反的完成顺序。B03 使用自然退出和取消竞争的两种时序，每种分别验证退出码 0 和 7。A03 同时覆盖审批超时和审批发布失败。每轮使用新的进程、事件循环、文件和 Session，无需引入随机种子。

### 崩溃注入与核验

| 编号 | 进程退出位置 | 恢复前独立核验 | 恢复后独立核验 |
| --- | --- | --- | --- |
| C01 | `ToolCallHook` 内，助手工具调用落盘之后、调用 Handler 之前 | 原始 JSONL 有请求且无结果，账本 0 条 | 原 Run 标中断，模型视图补一个对应 ID 的 UNKNOWN，账本仍为 0 条 |
| C02 | Handler 追加唯一操作 ID 并 `flush`、`fsync` 后，返回 ToolResult 之前 | 原始 JSONL 有请求且无结果，独立账本恰有一条同 ID 记录 | 重新注册同一工具后，用仅回文本的 Provider 恢复，账本仍恰有原记录，模型视图补 UNKNOWN |
| C03 | 下一次 `BeforeModelCallHook`，工具结果落盘后、Run 终态前 | 原始 JSONL 同时有请求与匹配的 ToolResult，账本 1 条 | 原结果不变并进入模型视图，新 Run 可正常结束 |
| D03 | 真正持有写锁的子进程追加已同步的残缺尾部后退出 | 用普通 JSON 解析有效前缀，检查截断字节 | 逐字节比对有效前缀与隔离文件，检查唯一恢复标记和中断记录，二次打开无需追加恢复记录 |

崩溃用例只在生产 Hook、真实工具 Handler 或坏尾注入处用 `os._exit` 精确终止子进程。父进程以不同退出码确认命中指定故障点，并直接读取 JSONL 与账本。原有混合崩溃用例改成 C01–C03 参数化，因为单个混合快照无法分别定位三个边界，也没有真实外部副作用可数。

### 专项指标

- **工具结果错配**。按预定顺序比对 Tool Call ID 与状态或内容，分别记录模型请求和原始日志中的检查机会。多余或缺失的结果也计为错配。
- **受控进程残留**。每次 PID 或进程组存活探测算一次检查。Linux `/proc` 检查以仍在运行的进程为残留，已退出、等待系统回收的僵尸进程不算存活。正常保留的后台进程只作为生存断言。
- **未授权执行**。以被拒、参数无效、审批失败和审批中取消的调用为分母，用 Handler 的实际进入记录核验。
- **Runtime 恢复阶段自动重放**。仅统计 C01 和 C02 的未知调用。恢复时保持真实 Handler 注册，模拟 Provider 只返回普通文本。通过恢复前后账本的比较，核验 Runtime 是否自行重新执行了未知调用。
- **重复外部副作用**。每个 C02 的唯一操作 ID 在崩溃后和恢复后各检查一次。另行核验 UNKNOWN 的 ID、模型可见性和未写入 Session 的约束。

专项指标来自适用用例实际抵达的独立检查。测试在某项断言之前终止时，后续未达的检查不会计入分母。脚本保存每个场景轮次和子用例状态，45 秒外层超时单列。预期的工具超时、退避和注入崩溃由各用例内部断言，属于通过条件的一部分。

## 5. 实验结果

计划 120 轮，实际执行 120 轮，全部通过，按计划轮次计算的通过率为 100.0%。整张矩阵包含 28 个 pytest 用例实例，累计执行 280 次，全部通过。矩阵之外的 Python 全量回归通过 223 项，TUI 构建及测试通过 4 项。这两组回归结果单独计数。 [全量回归执行摘要](evidence/01_regression_summary.md)

| 类别 | 场景数 | 计划轮次 | 执行轮次 | 通过 | 失败 | 跳过 | 未执行 | 超时 | 通过率 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A · 工具执行与并发一致性 | 3 | 30 | 30 | 30 | 0 | 0 | 0 | 0 | 100.0% |
| B · 取消与资源回收 | 3 | 30 | 30 | 30 | 0 | 0 | 0 | 0 | 100.0% |
| C · 崩溃恢复与未知副作用保护 | 3 | 30 | 30 | 30 | 0 | 0 | 0 | 0 | 100.0% |
| D · Run 生命周期与持久化一致性 | 3 | 30 | 30 | 30 | 0 | 0 | 0 | 0 | 100.0% |

| 编号 | 场景 | 执行轮次 | 通过轮次 | 核验结果 | 备注 |
|---|---|---:|---:|---|---|
| A01 | 只读工具并发与局部失败 | 10 | 10 | 两种完成顺序均保留日志及下一请求的顺序，失败与成功结果分别对齐 | 同步事件控制完成顺序 |
| A02 | 混合批次与工具超时 | 10 | 10 | 慢工具清理完毕后才执行下一工具，结果 ID 与超时状态正确 | 预期工具超时 |
| A03 | 参数与权限异常 | 10 | 10 | 非法输入及 Hook 重写重新校验，拒绝、异常、审批超时均拦截 | 实际 Handler 进入记录 |
| B01 | 取消流式请求或重试等待 | 10 | 10 | 模型流关闭，部分文本未提交，重试取消后未发起额外请求，协程已回收 | 两处独立的取消点 |
| B02 | 审批期间取消 | 10 | 10 | 审批等待完成清理，未获批 Handler 未执行，结果闭合，过期审批失效 | Core 与 RPC |
| B03 | Shell 与后台任务生命周期 | 10 | 10 | 同组资源按 Abort、重绑与 Shutdown 回收，正常 Run 完成后保留活动任务 | 真实 Bash、子进程与继承的管道 |
| C01 | 工具执行前崩溃 | 10 | 10 | 账本 0→0，UNKNOWN 仅进模型视图，Run 中断记录保留 | 子进程退出码 71 |
| C02 | 副作用持久化后崩溃 | 10 | 10 | 账本 1→1，无重复追加，UNKNOWN 与原调用 ID 对应 | 子进程退出码 72 |
| C03 | ToolResult 持久化后崩溃 | 10 | 10 | 真实结果保留并进入下一请求，无 UNKNOWN 替换，后续 Run 完成 | 子进程退出码 73 |
| D01 | Run 终态与重试收敛 | 10 | 10 | 覆盖 Completed、Failed、Cancelled、Blocked；重试有界，永久错误后可再次启动 | 成功重试与耗尽重试 |
| D02 | Observer 阻塞或异常 | 10 | 10 | 阻塞时原始 JSONL 已有终态，晚到取消未修改结果，Observer 异常隔离 | 事件交付与持久化 |
| D03 | 重启与尾部恢复 | 10 | 10 | 有效前缀、隔离字节和中断标记正确，重复打开未重复恢复 | 真实退出与完整非法尾两种输入 |

| 专项指标 | 异常次数 | 适用检查次数 | 分母来源 |
| --- | ---: | ---: | --- |
| 工具调用结果错配 | 0 | 160 | 逐个核验结果 ID 与预期状态或内容，包含日志和模型视图两种观察。A01 80，A02 20，B02 10，B03 30，C03 20 |
| 受控进程残留 | 0 | 110 | 应回收后的 PID 或 PGID 探测，预期保留的任务不计。B03 110 |
| 未授权工具执行 | 0 | 80 | 实际 Handler 进入记录。A03 70，B02 10 |
| Runtime 恢复阶段自动重放 | 0 | 20 | 同一工具仍注册，Provider 仅返回文本，比较恢复前后账本。C01 10，C02 10 |
| 重复外部副作用 | 0 | 20 | 10 个唯一操作 ID，每个在崩溃后和恢复后分别核验。C02 20 |
| UNKNOWN 占位错配 | 0 | 20 | 与真实 ToolResult 分开计数。C01 10，C02 10 |

在 C01–C03 中，UNKNOWN 与真实 ToolResult 分别计数。

| 场景 | 账本每轮恢复前 → 恢复后 | 已持久化真实 ToolResult | 模型视图 UNKNOWN |
| --- | --- | ---: | ---: |
| C01 | 0 → 0 条 | 0 | 10 |
| C02 | 1 → 1 条 | 0 | 10 |
| C03 | 1 → 1 条 | 10 | 0 |

三类场景恢复后的原始日志均核验为没有新增 UNKNOWN 持久化记录。

## 6. 结果分析

实际副作用账本将 C01 和 C02 区分开。它们给模型相同类别的 UNKNOWN，但前者没有外部记录，后者有一条已同步记录。注册同一工具并恢复后，账本均维持原样。C03 的实际结果已落盘，重启后仍可供模型使用；旧 Run 仍被正确标为中断。

并发场景实际覆盖相反的完成顺序。存盘和下一请求仍按工具调用顺序对应。取消覆盖了请求、审批及本地进程，正常 Run 结束时继续执行的后台任务是控制条件。Observer 用例在阻塞点直接读到了已完成终态，晚到取消没有改变它。

正式矩阵没有出现失败、跳过或运行器超时。在所测范围内未观察到需修改的生产缺陷。预检曾在仓库根目录传入仅在 `python/` 下有效的 pytest 路径，pytest 以退出码 4 结束且未收集用例。原始诊断为 `ERROR: file or directory not found: tests/core/test_runtime_end_to_end.py`。可在仓库根目录用 `uv run --locked pytest -q tests/core/test_runtime_end_to_end.py` 重现。正式矩阵固定工作目录，修正成本仅是调整执行路径。

## 7. 实验局限性

- 每项仅执行 10 轮，固定时序用于重现可预期的边界。系统调度、负载和运行时版本仍会影响未采样的交错。
- 确定性 Provider 覆盖流中断、退避及请求终态等协议语义。真实供应商的服务行为、网络分区与模型自主重试策略需要单独验证。
- C01 和 C02 的 Provider 在恢复时只返回普通文本。实验核验了 UNKNOWN 进入模型视图，以及 Runtime 恢复阶段没有自行重新执行该调用。模型看到 UNKNOWN 后主动发出同样的 Tool Call 属于后续模型或用户决策，超出本次验证范围。
- 进程检查依赖 Linux/WSL 的 `/proc` 或 POSIX PID/PGID 探测。主动脱离进程组的子进程、其他宿主与强制杀死整个内核需要独立评估。
- 坏尾发生时的持久化观察来自本地文件系统和真实进程退出，结论限于该实验条件。

## 8. 实验结论

本次达到计划中的覆盖和重复次数。以下表述可用于项目说明。

> 覆盖 4 类关键正确性边界，12 项故障注入与端到端测试场景累计完成 120 轮独立验证，实际通过 120 轮。适用检查中未发现工具结果错配、受控进程残留、未授权执行、Runtime 恢复阶段自动重放或重复外部副作用。

## 9. 复现方式与证据索引

在仓库根目录运行。需要 Python 3.15、`uv`、Linux 或具备 `/proc` 的 WSL、Bash。复用 `uv.lock` 准备依赖。模拟 Provider 由测试提供，模型凭据不参与实验。

```bash
uv sync --project python --locked
uv run --project python --locked python python/scripts/runtime_reliability.py \
  --rounds 10 --output /tmp/mcode-runtime-reliability.jsonl
```

已有依赖时，可在两条 `uv` 命令上加 `--offline`。用 `--scenario C02 --rounds 1` 可以单独复现 C02，新实验使用新的输出路径以保留原始数据。

全量回归命令。

```bash
(cd python && uv run --locked pytest -q)
npm --prefix tui test
```

测试在执行期间直接检查原始 Session JSONL、模型请求及独立账本。Session 日志及账本位于临时目录，完整模型请求在测试进程内核验。仓库中的矩阵产物保留场景轮次、pytest 子用例、结构化核验计数和关键崩溃状态摘要。重跑对应场景可以重新执行现场核验。全量回归另存精简的执行摘要。

| 证据 | 路径 |
| --- | --- |
| 执行脚本与场景映射 | [runtime_reliability.py](../../../python/scripts/runtime_reliability.py) |
| 场景轮次、pytest 子用例、结构化核验结果及崩溃状态摘要 | [01_runtime_reliability.jsonl](evidence/01_runtime_reliability.jsonl) |
| Python 与 TUI 全量回归执行摘要 | [01_regression_summary.md](evidence/01_regression_summary.md) |
| 工具调度、权限、取消和终态测试 | [test_run.py](../../../python/tests/core/test_run.py) · [test_permission_tasks.py](../../../python/tests/core/test_permission_tasks.py) |
| 真实进程退出与持久化测试 | [test_runtime_end_to_end.py](../../../python/tests/core/test_runtime_end_to_end.py) · [test_harness_session.py](../../../python/tests/core/test_harness_session.py) · [test_session_store.py](../../../python/tests/core/test_session_store.py) |
| Bash、后台进程组与 RPC 生命周期测试 | [test_tools.py](../../../python/tests/coding/test_tools.py) · [test_background.py](../../../python/tests/coding/test_background.py) · [test_rpc.py](../../../python/tests/coding/test_rpc.py) |
| 生产源码入口 | [Core Loop](../../../python/src/mcode/core/loop.py) · [Tool Dispatcher](../../../python/src/mcode/core/tools/dispatcher.py) · [Harness](../../../python/src/mcode/harness/run.py) · [RPC](../../../python/src/mcode/harness/rpc.py) · [BackgroundRunner](../../../python/src/mcode/coding/background.py) · [POSIX 进程组](../../../python/src/mcode/coding/tools/process.py) · [SessionStore](../../../python/src/mcode/session/store.py) · [上下文构造](../../../python/src/mcode/context/builder.py) |
