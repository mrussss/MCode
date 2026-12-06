# MCode 运行时

MCode 在 Python 3.15 上运行。本地检查的 My-Pi-Agent 参考版本为
`f7644f6c30504c533b856dc7abdee053556a00ef`。

会话记录和历史条目使用 UUID，历史路径通过父条目链接串接，会话日志采用带版本号的 JSONL 格式。
Core 接口接收两个独立回调，一个负责提交带序号的消息，调用方会等待提交完成，另一个负责准备模型视图。
Harness 提供本次运行的标识，并将两个回调绑定到当前会话。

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
`MCODE_SESSION_DIR` 可覆盖会话存储目录。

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
审批、执行和结果处理。耗时从 Observer 收到对应事件时开始观测，Usage 保留 Provider
原始整数字段。缺少起始事件时耗时为 `null`。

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
