# MCode Terminal-Bench 2.1 模型与统计兼容性检查

检查日期为 2026-12-03。当前阶段使用源码审计、现有离线测试和 HTTP 模拟，未请求真实模型服务。正式 89 题评测和费用计算留待后续。

## 正式主请求配置

- Provider 选 `deepseek`，端点采用现有 Chat Completions。Model 固定为 `deepseek-flash`。
- Thinking 固定为 `{"type":"enabled"}`。用 OpenAI SDK 时合并进 `extra_body.thinking`。现有 Provider 支持转发调用层传入的 `extra_body`，但当前 RPC 初始化只把 `thinking: "high"` 或 `MCODE_THINKING=high` 转为 `reasoning_effort`，没有显式设置 thinking 对象。官方端点会根据 `high` 启用思考。若验收要求线上请求包含该字段，最小修复点在 DeepSeek Provider 请求入口，沿用同一个 SDK。 [DeepSeek Thinking Mode](https://api-docs.deepseek.com/guides/thinking_mode/)
- Reasoning Effort 固定为 `high`。主 Agent 调用使用现有异步流式链路，Provider 发送 `stream=true`。Context compaction 的辅助摘要当前调用非流式 `achat`。若同一固定配置必须覆盖每次辅助调用，需要在正式评测前另行确认该辅助路径的行为。
- Store 目标为 `false`。HTTP mock 证实 SDK 能序列化 `store:false`，现有 RPC 至主调用没有设置它，DeepSeek Chat Completions 官方请求契约也没有列出它。官方 Responses API 单独声明了 `store`。在现有端点确认语义之前，把服务端存储行为标为待验收。 [Chat Completions 契约](https://api-docs.deepseek.com/api/create-chat-completion/) · [Responses API 契约](https://api-docs.deepseek.com/api/create-response/)
- 主请求预算建议固定 `max_tokens=65536`，对应 RPC 的 `max_output_tokens` 或 `MCODE_MAX_OUTPUT_TOKENS`。现有缺省 4096，低于 DeepSeek 在 high 思考模式下的 64K 缺省。同步设上下文预算，例如 `MCODE_CONTEXT_WINDOW=1000000`，避免现有 16384 未知模型回退窗口与较大的输出预算冲突。官方标称 1M 上下文、384K 单次输出上限。64K 是有文档依据的起点，正式任务是否出现 `length` 尚待实测。 [Chat Completions 契约](https://api-docs.deepseek.com/api/create-chat-completion/) · [模型规格](https://api-docs.deepseek.com/quick_start/pricing/)

## Provider 兼容性

- 异步 Provider 能聚合流式 `reasoning_content`，在最后一块提取 Usage，按 tool-call index 拼接参数。Assistant 元数据随消息提交，DeepSeek 请求转换器回传之前各轮的思考内容，工具结果沿用匹配的 `tool_call_id`。HTTP mock 以三个请求、两轮工具结果验证了完整回传，并验证了最终 Usage 的缓存拆分。没有实际服务请求。
- Context compaction 会把较早的完整轮次替换成摘要。普通未压缩和保留的轮次沿用原始元数据，已经压缩掉的历史不会原样回传。正式接入须单独覆盖启用思考、工具和压缩同时出现的场景。现有请求方本身维护工具及取消路径，Provider 在 `finally` 中关闭异步流，缺少结束标识归为瞬态异常。已运行 53 个现有离线回归，覆盖 Provider、流式累积、Trace、Run 和部分端到端生命周期。
- 当前仓库未找到 MCode 的 Harbor Adapter。因此无法确认它是否覆盖参数、是否启动 MCode RPC 或是否注入 `MCODE_TRACE=1`。后续以实际请求捕获校验最终字段和 RPC 初始化参数，两处都需锁定。阶段一 Oracle 的结果没有 MCode 进程或 MCode trace。

关键位置为 `my_agent_llm/client.py:49`、`providers/deepseek.py:30,154`、`providers/openai.py:170`、`mcode/core/loop.py:38`、`mcode/harness/rpc.py:218,258,336`、`mcode/harness/run.py:91,308`。离线证据见 [model-trace-offline-tests.log](artifacts/03_terminal_bench_model_trace/model-trace-offline-tests.log)、[deepseek-wire-mock.log](artifacts/03_terminal_bench_model_trace/deepseek-wire-mock.log)。

## RunTracer 可复用能力和验收缺口

- RPC 在进程环境 `MCODE_TRACE=1` 时创建 RunTracer，按内部分配的 UUID 生成 `~/.mcode/logs/<run_id>.jsonl`。同一个文件最后写入 `run_finished` 和 `run_summary`，由 `AgentEnd` 触发。RPC prompt 响应包含 `run_id`。接入时每个 Harbor trial 关联一次 RPC prompt 和对应 run_id，把 JSONL 放入试验产物并保存关联清单。Harbor 侧的真实注入、唯一映射和文件可取回仍需验收。
- JSONL 记录尝试开始和结束、工具开始和结束、状态、各自持续时间、Run 总时长、重试次数及压缩事件和 token 估计变化。耗时基于 tracer 观察事件，工具耗时包含派发到结束的范围，可能包括权限等待。可按 ID 对账，再校验 `tool_calls == sum(tool_statuses.values())`。软取消通常产生终态，进程强停、外部任务取消或 Trace I/O 失败可能缺尾、丢失状态或没有 summary。应保留部分文件并标记 `trace_incomplete`。
- `model_attempts` 是主 Agent 循环的尝试次数，包含已进入 provider 路径的重试。上下文压缩的辅助摘要调用在 `harness/run.py:308` 直接请求 Provider，只返回文本，未入主请求计数及 Usage。若要求完整计量，应在这个已有入口把每次摘要的尝试和真实 Usage 送到现有 RunTracer，保留独立类别。压缩事件的 token 变化是估计值。
- OpenAI 兼容解析已从 DeepSeek 的 `prompt_cache_hit_tokens` 归一化缓存读取量。此 Provider 内部字段名 `prompt_tokens` 表示**非缓存输入**，报表总输入按已知的非缓存输入和缓存命中相加。输出和总量沿用实际响应。断流、取消、失败和收到响应但提交失败等路径可能没有最终 Usage，或者当前循环未把已收到的 Usage 传给丢弃事件。聚合应统计未知 Usage 的尝试数，已知部分可汇总为部分值。完整计量前，最小修复是保留这些路径已经收到的 Usage 并标记来源及状态。
- Trace 统计和结果校验入口分别为 `mcode/harness/trace.py:76,107,119,133,150`、`mcode/harness/rpc.py:96,184,425` 和 `mcode/core/tools/dispatcher.py:103,216`。现有离线 RPC lifecycle 用例验证启用 Trace 及写入失败隔离，不能证明 Harbor 的 MCode 执行入口。

## 正式结果输出约定

每题保留 Task ID、Pass / Fail、Run ID、Model Attempts、Input Tokens、Output Tokens、Cache Read Tokens、Tool Calls、Tool Statuses、Duration、API Cost、Failure Category。Harbor 提供结果和环境耗时，Trace 提供 MCode 内部统计。总输入和非缓存输入在导出时保留不同字段，耗时保留 Harbor 和 MCode Run 两个口径。

正式汇总应从固定版本的 89 题清单左连接结果，保留未执行或不完整的行。汇总通过数、失败数、未执行数、已知 Token 总量、Usage 缺失次数、工具状态计数及归因。归因以基础设施、Verifier、Provider、取消、资源超限和正常完成但未通过等可观察证据为准。费用字段待用户配置后根据实际 Usage 填写。本次没有正式评测的逐题数据或 89 题全局统计。

补充执行了现有 retry、context budget 和 compaction 离线用例，25 个通过。两批合计 78 个通过，另有一组独立 SDK 请求与响应 mock 通过。补充日志见 [model-trace-retry-context-tests.log](artifacts/03_terminal_bench_model_trace/model-trace-retry-context-tests.log)。现有 compaction 辅助摘要的 `max_tokens` 上限为 1200，启用 high 思考时要单独验证摘要能否正常产生。

DeepSeek 还可能以 `finish_reason=insufficient_system_resource` 结束流。现有 `my_agent_llm/models.py:48` 会把这个值归为 unknown，若已经收到工具调用则归为 tool_calls，`core/loop.py:65` 不会将其当作 Provider 失败。最小修复位置是 DeepSeek 的流终态处理，将该结束原因转换为可归因的 Provider 异常，并用 mock 覆盖异常恢复、部分工具调用和已到达 Usage 的处理。 [DeepSeek Chat Completions 结束原因](https://api-docs.deepseek.com/api/create-chat-completion/)
