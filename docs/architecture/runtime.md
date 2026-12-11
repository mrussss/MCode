# MCode 运行时

MCode 在 Python 3.15 上运行。本地检查的 My-Pi-Agent 参考版本为
`f7644f6c30504c533b856dc7abdee053556a00ef`。

会话记录和历史条目使用 UUID，历史路径通过父条目链接串接，会话日志采用带版本号的 JSONL 格式。
Core 接口接收两个独立回调，一个负责提交带序号的消息，调用方会等待提交完成，另一个负责准备模型视图。
Harness 提供本次运行的标识，并将两个回调绑定到当前会话。
`harness/run.py` 提供通用 Harness，`harness/rpc.py` 是独立的终端产品装配入口，负责绑定 Coding Runtime、会话、模型与审批。
Core 只通过通用工具契约和回调执行双层循环，Events 负责观测，Hooks 负责受控干预。
Coding Runtime 实现工作区与权限规则，Harbor Adapter 在容器中实现工具并复用 Harness。

历史树按日志顺序重放。每个分支都有自己的头节点。派生分支共享祖先条目，回退则用一条记录创建并激活新分支。
遇到重复 ID 或无效链接时，重放会停止。

会话日志保存在 `~/.mcode/sessions`。以可写方式打开日志时，文件锁一直持有到关闭。以只读方式打开时读取快照。
每次追加都会刷新缓冲区并同步到磁盘。无法解析的末行保存在同目录的 `.corrupt` 文件中，并写入恢复标记。
打开会话时也会将遗留的未结束运行标记为中断。目前仅支持版本 1 的记录格式。将来迁移时须先备份，再显式转换。

Harness 等待用户消息、助手消息和工具结果持久化。助手发出的工具调用先提交，再分发执行。
并行工具的结果按原调用顺序提交。Harness 在每次模型请求前准备并检查模型视图。[上下文管理](context-management.md)

对于持久化会话，Steering 在当前运行内生效。排队的 Follow-up 会等前一次运行的终态记录持久化后再启动新运行。
运行失败、被阻止或被取消时，丢弃待处理输入。只消费 Harness 流的一部分时，用 `contextlib.aclosing` 确保关闭流。
关闭时会取消正在执行的工作，并等终态记录写入。

## 终端协议

使用标准输入输出的内核接受 JSON-RPC 2.0 请求，可传 `id` 或运行时字段 `request_id`。
响应包含两种 ID 和 `success`。RPC 提示词操作结束后，结果还包含独立的运行状态，发生错误时会附上错误类型。
事件通知包含事件 ID、时间戳和事件载荷，以及可用的运行与会话 ID。TUI 既有的事件名仍通过 `type` 字段提供。

使用 `session_new`、`session_list`、`session_resume`、`session_history`、
`session_tree`、`session_branch`、`session_fork`、`session_rewind` 和 `session_delete` 管理会话历史。
恢复和删除会话使用 `session_id`，读取历史和切换分支可传 `branch_id`。
派生分支使用 `from_entry_id`，回退使用 `to_entry_id`。
TypeScript 的 `KernelBridge` 为这些操作提供带类型的方法。

初始化时默认打开新的持久化会话。传入 `resume` 和会话 UUID 可恢复指定会话，
`continue_session` 用于继续最近的会话，`no_session` 用于仅在内存中维护对话。
`MCODE_SESSION_DIR` 可覆盖会话存储目录。相对值在创建 SessionStore 时按 Python 内核的启动目录解析。默认 TUI 内核由 `tui/src/client.ts` 在 `python/` 启动，建议使用绝对路径。

## 配置与请求预算

默认 Provider 为 `openai`，启动时可使用 `--model` 或 `MCODE_MODEL` 指定模型。RPC 的 `initialize.model` 优先于环境变量。TUI 提供 OpenAI、Anthropic 和 DeepSeek 的常用配置，独立 SDK 还保留 Antigravity Provider，用于已有认证和兼容线路。

| 配置 | 解析与用途 |
| --- | --- |
| `MCODE_API_KEY`、`MCODE_BASE_URL` | 优先使用通用变量，未设置时读取对应的 `<PROVIDER>_API_KEY`、`<PROVIDER>_BASE_URL` |
| `MCODE_THINKING`、`--thinking` | DeepSeek 支持 `off`、`low`、`high`、`max`。初始化显式传值优先，交互中可用 `/thinking` 修改 |
| `MCODE_CONTEXT_WINDOW`、`MCODE_MAX_OUTPUT_TOKENS` | 可由 RPC `context_window`、`max_output_tokens` 覆盖，取正整数。窗口未知时回退到 16,384 Token，默认预留输出 4,096 Token |
| `MCODE_REQUEST_DEADLINE_SECONDS` | 正整数，单次异步模型请求的总时限，默认 300 秒 |
| `MCODE_RUN_DEADLINE_SECONDS` | 正整数，可选。一次提交及其排队 Follow-up 共用此期限。后续独立提交重新计时 |
| `MCODE_TASKS=1`、`MCODE_TRACE=1` | 分别启用可选会话任务工具和本地 Trace |
| `MCODE_USER_SKILLS_DIR`、`MCODE_SYSTEM_PROMPT` | 指定用户技能目录和宿主追加指令 |
| `MCODE_SESSION_DIR` | 覆盖默认会话根 `~/.mcode/sessions` |

默认网络超时分别为建连 15 秒、连接池 10 秒、写入 30 秒、读取间隔 120 秒。显式传给独立 SDK 的 `Config(timeout=...)` 将同一个标量用于各网络阶段。OpenAI 与 Anthropic 使用锁定 SDK 的 HTTPX2 配置，Antigravity 原生线路使用 HTTPX。旧标量配置和独立 SDK 的同步 API 继续使用网络阶段超时。总请求期限按单调时钟计时，适用于异步流与摘要请求，持续收到数据也不会刷新期限。

终端和 Harbor 由 Harness 负责模型重试，装配时将 SDK 自身重试关闭。单组模型请求含初次尝试和最多三次重试，总预算 600 秒，受 Run 剩余时间约束。退避含 jitter，并尊重预算内的 Retry-After。网络读写错误和特定限流或服务端错误可重试，鉴权、无效参数、上下文超限和明确的余额不足直接失败。重试仅替换尚未提交的模型尝试。

Run 到期时停止开启新的模型与工具调用，取消当前等待并完成资源回收和终态写入。会话终态为 `cancelled`，停止原因是 `deadline_exceeded`。Harbor 仅在宿主显式设置 `MCODE_HARBOR_RUN_DEADLINE_SECONDS` 时使用 Run 期限，仍保留 120 秒的独立网络配置。正式归档的参数以被测提交为准。

## 验证

运行时测试覆盖通过 TUI 重启并恢复会话、工具调用期间进程退出、跨进程写锁竞争、两个分支各自保存摘要，以及观察者阻塞时的取消边界。
观察者收到结束事件前，运行终态标记已经提交。

在 `python/` 目录运行 `PYTHONPATH=src .venv/bin/python scripts/benchmark_session.py`，可执行日志追加基准。
本地使用 10,000 条消息测得单次追加耗时中位数为 5.283 ms，P95 为 7.375 ms。
批量追加耗时 35.798 ms，以可写方式完整重开日志耗时 195.080 ms，重放历史树耗时 43.030 ms。
单次追加和批量追加均包含文件同步，耗时取自本地文件系统。

后续用同一份含 10,000 条消息的日志测量可写重开。移除第二次 JSON 解析前耗时 199.89 ms，移除后为 164.78 ms。
两组均在预热一次后重复打开八次，取中位数。

### 运行时可靠性验证

在基线 `9426298` 上，本地模拟 Provider 的 12 项故障注入与端到端场景各执行 10 轮，**120/120 轮通过**。场景覆盖工具并发与顺序、取消和进程回收、崩溃恢复、Run 终态与会话持久化。独立账本检查了恢复前后的外部副作用，也核对了模型视图里的 `UNKNOWN` 与已提交的真实 Tool Result。结果适用于这些固定场景和受控进程组。

在具备 `/proc` 的 Linux 或 WSL 中，从仓库根目录运行。

```bash
uv run --project python --locked python python/scripts/runtime_reliability.py \
  --rounds 10 --output /tmp/mcode-runtime-reliability.jsonl
```

[完整验证记录](../archive/runtime/reliability.md) · [结构化结果](../archive/runtime/evidence/01_runtime_reliability.jsonl)

## 审批和任务清单

终端收到 `permission_requested` 时，可以用 `PermissionPrompt` 展示 Runtime
筛选后的工具名称、说明和目标，再用 `KernelBridge.replyToPermission()` 提交决定。
内核的 `permission_reply` 按 `run_id` 和 `tool_call_id` 匹配等待中的调用。
显式批准仅适用于该调用。拒绝、超时、取消或通知失败时，工具停止在权限检查处。
Runtime 可以通过 `RpcKernel(permission_policy=...)` 提供 Allow、Deny 或 Ask 策略。

设置 `MCODE_TASKS=1` 或以 `enable_tasks: true` 初始化内核，可在持久化会话中启用
`todo`。TypeScript 客户端对应选项是 `enableTasks`。任务清单按 Session 隔离，
支持创建、列出、更新和删除。默认策略允许读取，修改通过同一审批流程。
任务 JSON 快照在已有会话写锁的生命周期内原子替换。

POSIX 下，新建会话根目录和锁目录使用 `0700`，新建日志和损坏备份使用 `0600`。
只读列出或打开默认托管会话时，也会收紧已有的默认目录、锁目录、日志和符合命名规范的
损坏备份。迁移只修改权限元数据。可写打开仍会保护旧日志，已有自定义根目录保持调用方的权限设置。

## 技能发现和激活

终端内核初始化时扫描 `~/.agents/skills` 和当前工作区的 `.agents/skills`。
`MCODE_USER_SKILLS_DIR` 可指定用户技能目录。技能目录每个直接子目录可包含
一个 `SKILL.md`，YAML Frontmatter 必须提供非空的 `name` 和 `description`。
同名时保留用户技能。发现错误会输出到 stderr，其余技能继续加载。

Prompt 只包含技能名称、描述和文件路径。宿主可调用 `SkillManager.load(name)`
读取已发现技能的 Markdown 正文。Frontmatter 上限为 16 KiB，正文加载的文件总上限为
256 KiB。模型自主激活由后续普通 Read 工具接入。

## 运行追踪

设置 `MCODE_TRACE=1` 可在 `~/.mcode/logs/<run-id>.jsonl` 生成诊断记录。
每个文件保留有序白名单事件和运行汇总。Trace 默认关闭，写入失败时通过 stderr 诊断。
`attempt_elapsed_ms` 包含模型请求和消息提交，`tool_call_elapsed_ms` 包含工具准备、
审批、执行和结果处理。审批与执行阶段另有单独的时长字段。工具诊断包括超时、退出码、信号、采集字节数、截断、日志 ID 和后台 Job ID 等可用字段。
Trace 省略完整命令、原始输出、环境变量、Prompt 和绝对日志路径。模型尝试包括每次失败及计划的退避时长。Usage 保留 Provider 原始整数字段，并标明已报告、部分已获得或未知。缺少起始事件时耗时为 `null`。

从 `python/` 运行 `PYTHONPATH=src .venv/bin/python scripts/benchmark_trace.py`。
本机模拟每轮 100 个流式增量，各比较 100 个 Run。关闭时 P50 / P95 为 0.440 / 0.609 ms，
开启时为 0.636 / 1.604 ms。测量包含 Harness 和本地 Trace 写入，使用模拟 Provider。

## 编程工具运行时

默认终端入口装配 `read`、`write`、`edit`、`ls`、`search`、`bash`、`background_status` 和 `background_kill`。
`initialize` 接受 `workspace` 和 `mode`，并返回规范化工作区路径和实际模式。
需要切换目录或模式时，可以在空闲状态再次调用 `initialize`。
会话恢复使用当前选定的工作区。每次 Run 都读取工作区根目录的
`AGENTS.md`，并与当前可用工具、Skills 清单及 `MCODE_SYSTEM_PROMPT` 一起生成系统指令。

- `review` 默认允许工作区内的只读文件操作。写入、编辑、Shell 和工作区外的文件操作逐次审批。
- 显式设置 `autonomous` 后，允许普通 Shell 和工作区内已识别的文件操作。工作区外文件操作仍逐次审批。Shell 以当前账户权限执行，工作目录和审批只提供应用层控制。
- `search` 优先使用系统 ripgrep，跳过大于 16 MiB 的文件。标准库回退支持字面搜索，并给出范围受限时的部分结果。
- `read` 每页最多返回 2,000 行和 44 KiB 文本。偏移扫描最多处理 16 MiB。`edit` 支持不超过 1 MiB 的 UTF-8 文件，通过同目录临时文件原子提交。
- `bash` 在 POSIX 上使用独立进程组，前台默认 120 秒，显式上限 600 秒。外层另留清理预算。前台每路 stdout、stderr 保留 6 KiB 的原始字节预览额度，长输出含首尾、遗漏字节数和少量诊断行。超时和取消会清理受控进程组，并尽量返回已采集的输出。
- 超过预览阈值时，每路日志保留最多 128 KiB 原始前缀。会话前台日志位于私有的 `tool-results/<session_id>/process-logs/`，删除会话时一并清理。无持久化会话以及本地后台日志使用 Runtime 临时目录，退出或重绑时清理。每个日志目录最多 128 个文件，达到上限或写入失败时继续提供有界预览。日志引用遵循工作区外读取审批。
- Harbor 的日志引用指向 trial 容器。后台日志由 Job 记录持有，随记录淘汰或 trial 结束清理。前台日志按 trial 限额保留。历史评测成绩对应原工具 Schema 和原始调用记录。

历史测量使用旧的尾部采集实现，基准包含 512 个约 32 KiB 的文本文件及一个 64 MiB 的超长行文件。
下表仅计工具本身，Python 峰值增量由 `tracemalloc` 记录，不含子进程内存。

| 场景 | 耗时 | 结果大小 | Python 峰值增量 |
| --- | ---: | ---: | ---: |
| 分页读取 64 MiB 文件 | 0.7 ms | 45,199 B | 139.7 KiB |
| 搜索并返回前 100 条匹配 | 14.4 ms | 2,660 B | 289.1 KiB |
| Shell 消费 8 MB 输出并保留尾部 | 21.8 ms | 7,216 B | 318.4 KiB |

同一次测量中，从触发取消到 Shell 完成清理约 10.8 ms。含短 `AGENTS.md`、无 Skills 或宿主额外指令的系统提示词为 1,090 B。

## 后台进程

`CodingAgent` 持有 `BackgroundRunner`。后台模式复用前台 Bash 的 POSIX
进程组启动、取消期间接管子进程和回收逻辑。`bash` 的
`run_in_background: true` 在成功启动后返回 `job_id`，其 `timeout` 参数用于
前台模式。后台工具通过 ID 查询或终止同一 Runner 的任务。

让 Runner 启动长期任务，避免把裸 `&`、`nohup` 或 `disown` 当成后台入口。
一条命令内部可以用 `&` 并行执行，再由 Bash 用 `wait` 等待同组子进程。
Bash 退出时会回收仍在同一进程组的子进程，即使它们还持有 stdout 或 stderr。
主动另建进程组或会话的进程超出该回收范围。

`background_status` 返回状态、退出码、运行时长和每路输出的字节数、截断标记及 4 KiB 首尾预览预算。任务运行中可以观察静默时长。查询默认立即返回，`wait_seconds` 可在 0–20 秒内等待任务结束，取消等待只停止查询。后台 Bash 启动调用有单独时限，进程本身可以继续运行。
最多同时运行 16 个任务，共保留至多 128 条记录。达到记录上限时先淘汰最早启动的已结束任务。状态保留在所属 Runtime 的内存中，对话恢复使用当前工作区，也不会恢复进程或回滚文件。
取消与自然退出重叠时，以 Bash 实际退出码为准。取消清理期间直接收到
`SIGTERM` 或 `SIGKILL` 退出的 Bash 标记为 `cancelled`。命令捕获信号并显式
返回退出码时，按该退出码记录 `completed` 或 `failed`。

任务在启动 Run 正常结束后继续运行。取消令牌会停止它仍然持有的后台任务。
连续 Run 可能复用同一个取消令牌，因此在 Run 结束时解除该 Run 的任务归属。
重绑 Coding Runtime、RPC shutdown 和 stdin EOF 都会回收 Runner 的活动进程组。
`review` 模式下，启动与终止逐次审批，状态查询允许直接执行。

### 前台与后台的本地对照

两组使用相同的命令 `sleep .8; printf test-done` 和
`sleep .35; printf inspect-done`。前台组依次等待两条命令完成。
后台组先启动第一条命令，在它执行期间以前台方式运行第二条，
再轮询第一条的退出码与输出。两组都以收到两个实际结果为完成条件。

本机各运行三次，两组均完成 3/3，每次各两次 Bash 调用，超时均为零。
前台组耗时中位数为 1.184 秒，后台组为 0.819 秒。
测试使用固定命令衡量本地重叠执行的耗时。进程回收由取消、工作区重绑和关闭内核的回归测试覆盖。
