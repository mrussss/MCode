# MCode Runtime

MCode runs on Python 3.15. The local My-Pi-Agent reference was inspected at
`f7644f6c30504c533b856dc7abdee053556a00ef`.

The Session contract uses UUIDs for records and history entries, parent links
for history paths, and versioned JSONL records. The Core interfaces accept
an awaited message commit with a sequence number and a separate model-view
preparation callback. Harness supplies the run identity and binds both
callbacks to the active Session.

The history tree replays records in log order. Each branch has its own head.
Fork shares the ancestor entries, and rewind creates and activates a branch
in one record. Duplicate IDs and invalid links stop replay.

Session logs live under `~/.mcode/sessions`. A writable open holds the file
lock until close, and read-only opens take a snapshot. Each append is flushed
and synced. A malformed final line is preserved in a sibling `.corrupt` file
and recorded by a recovery marker. Open also marks orphaned runs interrupted.
Version 1 is the only supported schema. Future migrations must use a backup
and an explicit conversion step.

Context counts characters in the Provider's serialized model input, including
instructions, messages, tool calls, and tool schemas. Each transmitted image
adds 4,800 equivalent characters and its Base64 contents are excluded. A new
Provider and model pair starts at one token per four characters. The latest
valid input Usage updates tokens per character, clamped to 0.1–2.5. Budget
policy reserves the output allowance and a safety margin. Budget checks add
headroom for up to 30% relative input underestimation. Unknown windows use a
configurable conservative limit.
See the [offline estimator replay](context-token-estimator.md) and [budget safety validation](context-budget-safety.md).

模型视图按调用 ID 保留真实工具结果，为缺失结果补充临时 `UNKNOWN` 消息。
占位消息会提示先检查外部状态再决定是否重试。会话日志记录真实的
`RunInterrupted` 和已提交的工具结果。发生硬预算溢出时，上下文可截断过长的真实工具输出，
并在视图中标注截断位置。压缩摘要的 `Critical Context` 保留未确认的工具调用。

A compaction stores six validated sections and the stable source head, covered
entry, and retained tail IDs. Recovery selects a summary on the active ancestry
path. A fork after a compaction inherits it. A rewind before it sees the original
history. Summaries are generated with no tool schemas, checked against the
summary request budget, and only appended after the resulting view fits.

Harness waits for durable User, Assistant and Tool Result commits. Assistant
tool requests are committed before dispatch. Parallel result commits follow
the original call order. Context is prepared for every model attempt, including
retries, and Usage feeds calibration before the next request. Hook overrides
that edit conversation messages are checked as temporary views. Hook changes
to system or developer instructions retain the active branch summary.

For a persistent Session, Steering stays in the current run and queued
Follow-up starts a new run after the prior run reaches its durable terminal
record. Failed, blocked and cancelled runs discard pending input. Use
`contextlib.aclosing` when consuming only part of a Harness stream. Close
cancels ongoing work and waits for its terminal write.

## Terminal protocol

The stdio kernel accepts JSON-RPC 2.0 requests with `id` or the runtime
`request_id` field. Responses include both IDs and `success`. For a
completed RPC prompt operation, the result includes the separate run status
and an error kind when applicable. Event notifications carry an event ID,
run and session IDs when available, a timestamp and a payload. The existing
TUI event names remain available in the `type` field.

Use `session_new`, `session_list`, `session_resume`, `session_history`,
`session_tree`, `session_branch`, `session_fork`, `session_rewind`, and
`session_delete` to manage history. Resume and delete take `session_id`.
History and branch switching accept `branch_id`. Fork takes `from_entry_id`,
and rewind takes `to_entry_id`. The TypeScript `KernelBridge` provides typed
methods for these operations.

Initialization opens a new persistent session by default. Use `resume` with
a Session UUID, `continue_session` for the latest session, or `no_session`
for an in-memory conversation. `MCODE_SESSION_DIR` overrides the storage
directory. `MCODE_CONTEXT_WINDOW` and `MCODE_MAX_OUTPUT_TOKENS` configure the
request budget. The default unknown window is 16,384 tokens, and the default
output reserve is 4,096 tokens.

## Verification

The runtime tests cover restart and resume through the TUI, process exit
during a tool call, writer contention across processes, separate summaries
on two branches, and the cancellation boundary while an observer is blocked.
The terminal run marker is committed before observers receive the end event.
Image attachments are budgeted independently of their transport encoding.

Run the append benchmark from `python/` with
`PYTHONPATH=src .venv/bin/python scripts/benchmark_session.py`.
A local run with 10,000 messages measured a median single append of 5.283 ms
and a p95 of 7.375 ms. The batch append took 35.798 ms, a full writable reopen
took 195.080 ms, and history tree replay took 43.030 ms. Individual appends
and the batch both included a file sync. Timings reflect the local filesystem.

A follow-up comparison on the same clean 10,000-message log measured writable
open at 199.89 ms before removing the second JSON parse and 164.78 ms after.
Each figure is the median of eight opens after one warm-up.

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

## 长会话上下文基准

在 `python/` 运行 `PYTHONPATH=src .venv/bin/python scripts/benchmark_context.py --memory`。
基准每组运行七轮，压缩后保留 100 条消息和一条摘要。延迟单位为毫秒。

| 历史消息数 | 压缩前 P50 / P95 | 压缩后 P50 / P95 | 压缩前后峰值分配 |
| ---: | ---: | ---: | ---: |
| 10,000 | 162.4 / 246.3 | 82.5 / 152.7 | 21.59 / 20.46 MiB |
| 50,000 | 1,234.2 / 1,351.3 | 652.4 / 831.3 | 108.03 / 102.40 MiB |

脚本另列历史路径、快照、序列化、分支绑定、工具组检查和预算及模型视图构建的分项测量。
快照测量包含路径读取。分项独立计时，结果不用于相加。压缩后的快照仍读取完整历史。

## 技能发现和激活

终端内核初始化时扫描 `~/.agents/skills` 和当前工作区的 `.agents/skills`。
`MCODE_USER_SKILLS_DIR` 可指定用户技能目录。技能目录每个直接子目录可包含
一个 `SKILL.md`，YAML Frontmatter 必须提供非空的 `name` 和 `description`。
同名时保留用户技能。发现错误会输出到 stderr，其余技能继续加载。

Prompt 只包含技能名称、描述和文件路径。宿主可调用 `SkillManager.load(name)`
读取已发现技能的 Markdown 正文。Frontmatter 上限为 16 KiB，正文加载的文件总上限为
256 KiB。模型自主激活由后续普通 Read 工具接入。

## Run Trace

设置 `MCODE_TRACE=1` 可在 `~/.mcode/logs/<run-id>.jsonl` 生成诊断记录。
每个文件保留有序白名单事件和运行汇总。Trace 默认关闭，写入失败时通过 stderr 诊断。
`attempt_elapsed_ms` 包含模型请求和消息提交，`tool_call_elapsed_ms` 包含工具准备、
审批、执行和结果处理。耗时从 Observer 收到对应事件时开始观测，Usage 保留 Provider
原始整数字段。缺少起始事件时耗时为 `null`。

从 `python/` 运行 `PYTHONPATH=src .venv/bin/python scripts/benchmark_trace.py`。
本机模拟每轮 100 个流式增量，各比较 100 个 Run。关闭时 P50 / P95 为 0.440 / 0.609 ms，
开启时为 0.636 / 1.604 ms。测量包含 Harness 和本地 Trace 写入，使用模拟 Provider。

## Coding Runtime

默认终端入口装配 `read`、`write`、`edit`、`ls`、`search`、`bash`、`background_status` 和 `background_kill`。
`initialize` 接受 `workspace` 和 `mode`，并返回规范化工作区路径和实际模式。
需要切换目录或模式时，可以在空闲状态再次调用 `initialize`。
会话恢复使用当前选定的工作区。每次 Run 都读取工作区根目录的
`AGENTS.md`，并与当前可用工具、Skills 清单及 `MCODE_SYSTEM_PROMPT` 一起生成系统指令。

- `review` 默认允许工作区内的只读文件操作。写入、编辑、Shell 和工作区外的文件操作逐次审批。
- 显式设置 `autonomous` 后，允许普通 Shell 和工作区内已识别的文件操作。工作区外文件操作仍逐次审批。Shell 以当前账户权限执行，工作目录和审批只提供应用层控制。
- `search` 优先使用系统 ripgrep，跳过大于 16 MiB 的文件。标准库回退支持字面搜索，并给出范围受限时的部分结果。
- `read` 每页最多返回 2,000 行和 44 KiB 文本。偏移扫描最多处理 16 MiB。`edit` 支持不超过 1 MiB 的 UTF-8 文件，通过同目录临时文件原子提交。
- `bash` 在 POSIX 上使用独立进程组，超时默认 120 秒。stdout 和 stderr 各保留至多 7 KiB 原始输出。超时或取消时会清理受控进程组。

本地一次测量使用 512 个约 32 KiB 的文本文件及一个 64 MiB 的超长行文件。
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

`background_status` 返回状态、退出码及每个输出流的最近 4 KiB，
并分别报告 stdout 和 stderr 是否截断。最多同时运行 16 个任务，
共保留至多 128 条记录。达到记录上限时先淘汰最早启动的已结束任务。
状态保留在内核内存中，由模型主动查询。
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
