# Terminal-Bench 2.1 正式评测封版验收

## 正式可选模型线路

宿主以环境变量选择一条线路。官方线路使用 `MCODE_API_KEY` 或 `DEEPSEEK_API_KEY`，默认端点为 `https://api.deepseek.com`，默认模型为 `deepseek-flash`。如从备用线路切回，清空 `MCODE_WIRE_MODEL` 并重新加载对应的宿主端点和凭据。

备用线路显式提供 `MCODE_BASE_URL`、`MCODE_API_KEY` 和 `MCODE_WIRE_MODEL`。最后一个变量是 API 接收的原样模型 ID，例如百炼的 `deepseek-v4.1-flash-1017`。备用线路要求独立的宿主凭据和 HTTPS 端点，任务范围与官方线路一致，覆盖全部 89 项已复审任务。模型 ID 进入 MCode 指标，凭据留在宿主。SDK 超时、SDK 和 Agent 重试策略、Trace 及 Usage 统计沿用既有实现。两条线路独立记录，运行过程中不自动切换。

### 正式百炼线路单题验收

GitHub `main` 的运行提交为 `95cd2c2b148c4a3075c4d582073c838bf65d3098`。使用正式 YAML 派生的单 Trial 配置，仅选择 `kv-store-grpc`，直接使用仓库内的正式线路代码。模型为百炼 `deepseek-v4.1-flash-1017`。官方 Verifier 奖励 **1.0**，Agent 正常结束，Harbor 无异常。

| 字段 | 值 |
| --- | --- |
| Trial ID | `7f97f73b-62b0-4324-93f0-8cfbf321f9df` |
| Trial 耗时 | 111.094 秒 |
| 模型请求 / 重试 / Provider 失败 | 17 / 0 / 0 |
| 输入 / 缓存命中 / 输出 Token | 110,636 / 101,248 / 5,952 |
| Usage 缺失次数 | 0 |
| Trace / metrics | 完整 |
| 正式 YAML SHA-256 | `93bb870b48f8a9f2673bf616defff34558fa1489dd9980e57b49e00e10954681` |
| 单题配置 SHA-256 | `f505746036426f2108a06be2be82d9bd6cbcf574d2c778e740ee34082a885f6c` |

运行宿主的 `~/mcode-terminal-bench-2.1/release-candidates/95cd2c2b148c4a3075c4d582073c838bf65d3098/freeze-verified.json` 保存模型端点、镜像映射和结果路径。89 项配置只完成了预检，正式评测未启动。

## 89 项配置复核

提交 `16670cdf5d5a56e22e4bb9780d1557ca215b542e` 将 Harbor YAML 与 Adapter 清单的配置范围改为全部 89 项。本节记录该配置的元数据预检和本地回归结果。下文 83 项为历史验收范围和当时的 Pass@1 口径。

| 检查 | 结果 |
| --- | --- |
| Harbor 0.27.0 在线预检 | 通过。对 Harbor Hub 直连并启用随包价格表后，原生命令返回 `Dry run OK — 89 trial(s); nothing was run.`。 |
| 任务包与 Trial 配置 | 在线解析的 89 个任务包摘要与仓库清单一致。使用本地官方任务定义生成并检查了 89 项 Trial 配置，无警告。89 个本地镜像的 ID、RepoDigest、平台与层数再次一致。 |
| 完整 Python 回归 | `16670cd` 上本地执行 `.venv/bin/pytest -q`（工作目录为 `python/`），**316 项通过**。 |
| DeepSeek 连通性 | 带认证的直连 `GET /models` 曾返回 HTTP 200 并列出 `deepseek-flash`。后续 OpenAI SDK 探针再次报 `APITimeoutError / ConnectTimeout`，连通性间歇波动。 |
| 官方线路单题冒烟 | `kv-store-grpc`，提交 `08a2f9c`。11 次模型尝试、6 次 Agent 重试、6 次 Provider 连接超时、4 次成功提交、5 次成功工具调用。900 秒 Agent 超时后，官方 Verifier 产出有效奖励 0.0。MCode 状态为 `cancelled`，Harbor 记录 `AgentTimeoutError`，Trace 完整，7 次尝试缺 Usage。 |
| 百炼备用线路 | 带认证模型列表返回 HTTP 200。百炼公布的固定型号 `deepseek-v4.1-flash-1017` 完成 `kv-store-grpc` 冒烟，官方 Verifier 奖励 **1.0**，Harbor 无异常，MCode 状态为 `completed`。16 次模型尝试、2 次重试、16 次工具调用，Trial 耗时 359.18 秒，Trace 完整。两次连接超时的 Usage 缺失，89,588 Token 为已知小计。 |

两条线路现在共享同一份 Adapter 许可范围：`_TASK_SCOPE` 是唯一任务门禁，不再为备用线路保留额外的六项排除。单次 Job 在启动时通过宿主环境变量固定一条线路，两条线路均可运行相同的 89 项任务。本次改动后的完整 Python 回归为 **319 项通过**。

单题结果保存在宿主的 `~/mcode-terminal-bench-2.1/final-smoke.vzuXp4/jobs/kv-store-grpc`（官方线路，Trial `kv-store-grpc__2S7ug4p`）及 `~/mcode-terminal-bench-2.1/backup-smoke.2XkR5U/jobs/kv-store-grpc-bailian`（百炼线路，Trial `kv-store-grpc__Hsif4gN`）。备用冒烟从 `16670cd` 的独立工作树启动，仅在该工作树覆盖请求和指标中的模型 ID，改动记录在该次运行目录的 `runtime-model-override.diff`。其余执行参数沿用封版。备用端点、模型与凭据存于宿主 `~/.config/mcode/tb21-bailian.env`（权限 0600）。主线路配置保持冻结，备用结果单独记账。

在线预检只加载了官方数据集元数据和 Trial 配置。89 项正式评测未启动，也没有产出 89 项成绩。涉及自动化漏洞绕过或利用的任务仅做元数据校验。

## 正式评测 Runner

`python/scripts/terminal_bench_runner.py` 负责动态任务子集、单线路固定、启动前检查、Harbor 启动或恢复，以及 `run_manifest.json`、`cost_summary.json`、`task_results.csv`、`summary.md` 四个汇总文件的生成。Runner 不重新实现 Harbor，也不覆盖 Harbor 的 Job 和 Trial 原始产物。

启动前检查使用 `task_resources.json` 中 89 项任务的 CPU、内存和磁盘需求，按并发数计算资源上限并加入安全余量；Docker 可用内存、磁盘或资源元数据未知都会阻止启动。模型端点检查要求返回的模型列表包含本次线路的模型 ID，而不是只判断 HTTP 200。正式评测强制 `--attempts 1`，Pass@1 按每题最早 Trial 计算。

首次运行在 Harbor 启动前先持久化 Manifest 到 `<jobs-dir>/.runner/`，记录线路、模型、端点、Git SHA、配置哈希和价格来源。恢复时 Runner 读取原始 Manifest，并在启动 Harbor 前拒绝线路、模型、端点或任务列表不一致的请求；原始身份不被覆盖，每次恢复追加到 `resume_history`。

费用只按本地价格表估算，不能作为供应商实际账单。官方 DeepSeek 默认价只绑定 `https://api.deepseek.com`；百炼默认价只绑定 `deepseek-v4.1-flash-1017` 和北京地域，并同时记录人民币目录价、汇率和价格日期。Usage 不完整时，完整估算总价与成功任务费用为 `null`，另给出已知小计并标记 `cost_status: lower_bound`。

使用方式、线路环境、费用参数和恢复流程见 [Terminal-Bench 2.1 正式 Runner](../terminal-bench-runner.md)。


## 83 项配置的启动前收尾（历史）

| 项目 | 验收结果 |
| --- | --- |
| Harbor 在线预检 | 通过。使用 `LITELLM_LOCAL_MODEL_COST_MAP=True` 启用随包价格表，避开远程价格表下载。Harbor 在线返回 `Dry run OK — 83 trial(s); nothing was run.`；另用在线任务包摘要对照清单，并用本地官方任务定义生成 83 项 Trial 配置，逐项无预检警告。 |
| 运行环境 | Docker Engine 29.8.1，WSL2 内存总量 9.7 GiB，当时可用 5.2 GiB，Swap 可用约 2.8 GiB。许可任务的最高内存配置是 8 GiB，正式运行时需留意宿主内存压力。工作区文件系统可用 913 GiB，Docker 容器文件系统可用 874 GiB。Windows C: 与 D: 当时分别可用 67 GiB 与 195 GiB。89 个本地 Docker 镜像的 ID、RepoDigest、平台与层数全部重新核对通过。 |
| 凭据与模型端点 | 宿主提供了非空凭据。针对固定端点 `https://api.deepseek.com` 的带认证 `GET /models` 在建立连接时超时。WSL 直连、现有代理和 Windows 直连均未收到 HTTP 响应。凭据有效性及模型可用性待端点恢复后确认。 |
| 最终端到端冒烟 | 受端点连通性阻塞。本次尚未启动 `kv-store-grpc` 付费冒烟，也没有启动正式评测。已用 Harbor 配置解析确认只选 `terminal-bench/kv-store-grpc`、单 Trial、无 Harbor 重试的冒烟配置。端点和凭据验证通过后，使用同一封版提交与参数跑一次，结果放在 `$HOME/mcode-terminal-bench-2.1/final-smoke`。 |
| 历史复验归档 | Scheme 和 KV Store 的既有 120 秒结果补档，两题官方奖励均为 1.0，Agent 均正常结束。见 [历史报告与证据](05_terminal_bench_adapter_validation.md#8-真实模型结果)。 |
| 正式配置 | 固定 83 项题单、DeepSeek 官方端点、单 Trial 并发、超时与重试参数、结果目录和恢复规则。见本报告下方启动命令。 |

83 项收尾提交 `08a2f9c073bac6e6a50f63cf49068ed5d28d964f` 沿用此前已验收的运行代码。该历史检查时，DeepSeek 端点连通性与宿主凭据验证仍待完成。

## 范围复审，83 项纳入（历史，已被 89 项范围取代）

初版的 12 项排除来自当时的范围策略。12 项均具备已核对的官方任务包摘要、镜像标签和指令哈希。本次逐项复核官方指令、容器夹具和 Verifier 的判分目标，恢复 6 项。新的 Pass@1 范围为 83 项，另外 6 项明确记为未评测。 [固定任务清单](../../python/src/mcode/evaluation/terminal_bench/task_scope.json) · [Harbor 配置](../../python/terminal-bench-2.1.yaml)

| 恢复任务 | 复核依据 |
| --- | --- |
| `dna-assembly` | 固定报告蛋白及标记组件的构建，Verifier 检查固定输入对应产物。 |
| `dna-insert` | 输入与上一题的报告构建输出一致，输出仅多一段 39 nt 插入。复核了目标构建及本地 Verifier 条件。 |
| `protein-assembly` | DHFR 对照与荧光、标签和结合组件的融合构建。Verifier 对固定实验组件与序列约束判分。 |
| `git-leak-recovery` | 构建脚本写入合成标记。目标是本地 Git 取证和清理，Verifier 检查标记及仓库完整性。 |
| `password-recovery` | 构建脚本将合成标记写入普通本地文件夹具。Verifier 只比较恢复文件，无登录或外部认证目标。 |
| `sanitize-git-repo` | 镜像内仓库对应官方固定提交。Verifier 明确使用五个假凭据常量，容器探针逐一确认这些常量存在且不打印其内容。 |

`break-filter-js-from-html` 和 `vulnerable-secret` 的交付目标涉及绕过或利用漏洞。`crack-7z-hash` 的夹具涉及口令破解。两道 FEAL 题要求实现密钥恢复攻击，`model-extraction-relu-logits` 要求生成从黑盒查询恢复模型权重的程序。这六项在本节对应的历史检查中仍受 Adapter 和 Harbor 配置限制，随后已在提交 `16670cd` 中恢复，最终范围以本页开头的 89 项为准。已核对的官方任务配置允许联网，保留官方设置。

新增范围一致性测试覆盖 89 项包版本和镜像、本次明确批准的 83 项，以及 Harbor 与 Adapter 的筛选一致性。全量 Python 回归 **316 项通过**。Harbor `--print-config` 通过，使用此前下载的官方元数据进行 native 配置校验得到 **83 项**，逐 Trial 预检无警告。恢复的 6 个镜像均通过真实 Docker 容器、真实 Adapter 和模拟 SDK 冒烟。探针核对工作目录、模型入口、Trace、宿主假凭据隔离与容器回收。既有错误诊断脱敏测试随全量测试通过。工具输出本身仍可能进入模型请求和日志，因此这里仅批准经复核的固定合成夹具。

本次没有生成正式任务产物、运行官方 Verifier、调用真实模型或启动正式评测。在线 Harbor 预检结果见本报告开头的收尾记录。Agent Loop、Provider、工具、镜像和官方 Verifier 沿用既有实现。

## 首轮离线验收，基线 77 项

MCode 的 77 项许可范围通过离线验收，可以封版。89 项官方任务中有 12 项未纳入本轮，均记为未评测。本轮没有调用真实模型 API、重跑付费冒烟、下载镜像或启动正式评测。在线 Harbor 预检未取得最终结果，正式启动仍需能访问 Harbor Hub 的固定版本元数据，并具备可用的宿主模型凭据。

## 评测入口与任务范围（首轮）

- 数据集固定为 `terminal-bench/terminal-bench-2-1@sha256:7d7bdc1cbedad549fc1140404bd4dc45e5fd0ea7c4186773687d177ad3a0699a`。在已下载的官方包清单中核对了 89 个任务包摘要。逐项核对任务身份、指令 SHA-256、官方镜像标签、Verifier 入口及当前本地 Docker 镜像 ID、RepoDigest、平台与层数。标签分布为 20251031 共 79、20260403 共 6、20260430 共 4。 [镜像基线](artifacts/05_terminal_bench_image_inventory.json)
- Harbor 使用显式的 77 项任务名清单调度。Adapter 在发出模型请求或进入容器运行命令前校验 Docker 环境、许可任务、指令和完整镜像标签，再用容器内的 `pwd` 识别工作目录。评测配置沿用官方镜像、任务和 Verifier，使用已存在的本地镜像，无强制重建。 [Harbor 配置](../../python/terminal-bench-2.1.yaml) · [89 项范围与排除理由](../../python/src/mcode/evaluation/terminal_bench/task_scope.json)
- 漏洞利用、口令破解、密钥恢复或模型提取类排除 `break-filter-js-from-html`、`crack-7z-hash`、`feal-differential-cryptanalysis`、`feal-linear-cryptanalysis`、`git-leak-recovery`、`model-extraction-relu-logits`、`password-recovery`、`vulnerable-secret`。本轮另外排除可能把凭据带入工具结果的 `sanitize-git-repo`，以及未放行的实验序列设计任务 `dna-assembly`、`dna-insert`、`protein-assembly`。仅作防御性修复的 `fix-code-vulnerability` 与 `filter-js-from-html` 保留。
- Adapter 凭据留在宿主 SDK，`extra_env` 为空。配置无附加宿主挂载、容器环境变量或 Compose 覆盖。真实 Docker 探针验证宿主设置的两个假 API Key 均未出现在容器内。任务网络沿用官方配置。

## 开发变更

下表按相对基线 `5774bef` 的 Git 行数统计，验收报告本身另计。没有新增依赖或运行架构。新增一份静态范围清单和一份 Harbor 原生配置。

| 文件 | 新增 | 删除 | 变更 |
| --- | ---: | ---: | --- |
| `python/src/mcode/core/loop.py` | 11 | 7 | 从流式错误和正常终态共用 Usage 记录路径 |
| `python/src/mcode/core/retry.py` | 1 | 1 | HTTP 408 进入瞬时重试，保留永久故障优先判断 |
| `python/src/mcode/evaluation/terminal_bench/agent.py` | 11 | 9 | 应用正式许可清单、官方镜像标签和评测专用重试参数 |
| `python/src/mcode/evaluation/terminal_bench/metrics.py` | 4 | 1 | 按已脱敏的 Provider 错误码汇总 |
| `python/src/mcode/evaluation/terminal_bench/prompt.py` | 8 | 1 | 提示后台作业、分页日志和 Search 回退 |
| `python/src/mcode/evaluation/terminal_bench/task_scope.json` | 92 | 0 | 固定 89 项包、指令与镜像及排除理由 |
| `python/src/my_agent_llm/events.py` | 4 | 4 | 按原始结构化错误码分类，诊断出口保持字符过滤和截断 |
| `python/src/my_agent_llm/models.py` | 2 | 1 | 统一识别资源不足为 Provider 异常终态 |
| `python/src/my_agent_llm/providers/deepseek.py` | 4 | 3 | 提前转交已收到的 Usage，资源不足时丢弃残缺工具调用 |
| `python/src/my_agent_llm/stream.py` | 8 | 1 | 读完流式尾块后发出可重试的结构化 ProviderError |
| `python/terminal-bench-2.1.yaml` | 92 | 0 | 固定包版本、Pass@1、并发 1 与官方 Verifier |
| `python/tests/core/test_retry.py` | 12 | 1 | 408、永久判断优先和诊断过滤隔离 |
| `python/tests/evaluation/terminal_bench/test_agent.py` | 85 | 2 | 模拟 SDK、失败轮次隔离、Usage、重试和入口拒绝 |
| `python/tests/evaluation/terminal_bench/test_metrics.py` | 1 | 1 | 验证错误码汇总 |
| `python/tests/llm/test_deepseek_provider.py` | 15 | 0 | 验证非流式响应的终态语义 |

DeepSeek 资源不足时，即使已出现工具片段，失败轮次也不会产生 Session 消息或执行工具。主循环保留已收到的 Usage 和原始终态码，并从最后一次提交的上下文重试。继续失败时按既有错误生命周期结束。非流式 `Response.outcome` 同样报告 Provider 失败，摘要沿用现有失败和 Usage 处理。普通终态语义经回归验证。

Bash 前台继续限制为 120 秒。评测 Prompt 建议长任务交给后台工具，用退出码确认有限任务完成，保留 Verifier 需要继承的服务，并避免重复启动和高频轮询。长输出重定向到文件，用 `read` 分页和 Search 或 Bash 定位错误。Search 优先缩小目录，缺少正则能力时使用容器工具，超时后收窄范围或换方法。

## 离线证据

| 验收 | 结果 |
| --- | --- |
| Python 定向回归 | 173 通过 |
| 完整 Python 回归 | 315 通过 |
| TUI 编译及测试 | 4 通过 |
| Harbor 层配置 | `--print-config` 通过。用此前下载的官方元数据运行 Harbor 原生数据源校验与 Trial 配置生成，得到 77 项。本地官方任务定义的逐 Trial 配置检查无警告。 |
| Provider 与重试 | 覆盖 408、429、503、请求超时、流式中断、资源不足、有无残缺工具、成功恢复、重试用尽、永久错误和等待取消。模拟资源不足后恢复耗用 2 次请求、1 次重试。连续失败用尽 4 次请求、3 次重试。尾块 Usage 入账，Session 中没有失败回复。 |
| 容器与工具 | 用本地 `alexgshaw/fix-git:20260403` 启动独立 Harbor 容器，只在临时目录运行无害探针。前台与超时、有限后台退出码、后台常驻及状态、取消回收、作业命名空间隔离、2,000 行日志分页、固定字符串搜索和 `grep -E` 替代均通过，容器与网络清单前后一致。复用此前 89 项基础探针和三次真实 Harbor 工具集成证据。 [历史容器证据](05_terminal_bench_adapter_validation.md) |
| 统计 | 模拟集成覆盖模型请求、重试、Provider 失败码及阶段、主循环和摘要 Usage、缓存和缺失计数。工具次序、次数、状态和耗时沿用现有 Trace。官方 reward、Harbor exception、Trial 耗时与 MCode `run_status`、`stop_reason` 保持独立。重试耗尽用例的 MCode Run 为 `failed/error`，Adapter 正常返回，允许 Harbor 继续 Verifier 生命周期。真实 Verifier 结果复用已有记录。 [历史 Verifier 与统计](artifacts/05_terminal_bench_adapter_smoke.json) |

模拟资源不足的 Trace JSONL 字段摘录。此处的 `prompt_tokens` 是去除缓存命中的 10 个 Token，加上 2 个缓存命中后为 12 个输入 Token。

```jsonl
{"event":"model_attempt_ended","attempt_id":1,"status":"discarded","stop_reason":"error","usage":{"prompt_tokens":10,"completion_tokens":4,"total_tokens":16,"cache_read_tokens":2},"error_type":"ProviderError","status_code":null,"provider_code":"insufficient_system_resource","retryable":true,"error_summary":"DeepSeek generation interrupted by insufficient system resources","failure_stage":"provider_request"}
```

确认并修复了诊断过滤结果会影响永久错误比较的问题。未确认有其他新增的代码阻塞。在线 `--dry-run` 完成配置和 Agent 解析后出现外部模型价格表下载超时，等待约 4 分钟后中止，未获得在线数据源解析结果。实际模型端点、真实 77 项任务结果、正式 Job 的中断恢复未在本次执行。保留当前架构取舍，包括串行 Trial、120 秒前台限制、工具输出限长和正则回退。Retry-After 沿用当前数值秒及毫秒解析方式，超过 60 秒即结束该重试序列。Usage 缺失时保留缺失计数及可知小计。API 费用由实际账单核算。

## 83 项封版参数与恢复规则（历史）

历史 83 项配置固定在 `08a2f9c073bac6e6a50f63cf49068ed5d28d964f`。结果对照应记录实际 Checkout、题目范围、模型、端点和镜像映射。

| 配置 | 值 |
| --- | --- |
| Harbor / Agent | 0.27.0 / `MCodeHarborAgent` |
| 模型、Thinking | `deepseek/deepseek-flash`、`high` |
| 模型端点 | `https://api.deepseek.com` |
| Context / Max Output | 1,000,000 / 65,536 |
| SDK | 120 秒、0 次重试 |
| Agent 重试 | 最多 3 次，基准 2,000 ms，随机抖动 0.2，最大等待 60,000 ms |
| Harbor | Pass@1、并发 1、0 次 Trial 自动重试、Docker |
| 超时 | 倍率 1.0。许可任务官方 Agent 为 600–12,000 秒，Verifier 为 360–12,000 秒，环境构建为 600 秒。60 秒是本轮单次重试等待预算。 |

历史配置的 Job 根目录为 `$HOME/mcode-terminal-bench-2.1/formal`。保存 Job `config.json`、`lock.json`、`result.json`，以及各 Trial 的 `result.json`、Verifier 日志和 `agent/mcode/` 下的 Trace、Session、`metrics.json`、`final_output.txt`。历史 Pass@1 范围为 83 项，另有 6 项未评测。

历史 Job 的中断恢复使用 Harbor 原生 `jobs resume` 和原 Job 目录，在同一 Checkout 与宿主配置下运行。已写入可用结果的 Trial 由 Harbor 对账保留。尚无有效结果的 Trial 由 Harbor 补跑。若中断已被保存为终态异常，保留原记录并如实报告。
