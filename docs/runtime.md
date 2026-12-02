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

Context estimates serialized input, including instructions, schemas,
message framing, and Tool Call fields. A provider/model tokenizer can be
injected. The fallback estimator calibrates against prompt usage per
provider and model. Budget policy reserves the output allowance and a
safety margin. Unknown windows use a configurable conservative limit.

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
