import type { PermissionRequestEvent, RuntimeEventEnvelope } from "../protocol.js";

export interface ContentThinking {
  type: "thinking";
  thinking: string;
}

export interface ContentText {
  type: "text";
  text: string;
}

export interface ContentToolCall {
  type: "toolCall";
  id: string;
  name: string;
  arguments: Record<string, unknown>;
}

export type ContentBlock = ContentThinking | ContentText | ContentToolCall;

export interface AssistantMessageState {
  role: "assistant";
  content: ContentBlock[];
  stopReason?: string;
  errorMessage?: string;
  metadata?: Record<string, unknown>;
}

export interface AgentStartSessionEvent {
  type: "agent_start";
  systemPrompt: string;
  userInput: string;
}

export interface TurnStartSessionEvent {
  type: "turn_start";
  iteration: number;
}

/** 逐轮统计：Footer 的上下文占用与 ↑↓R/CH%/$ 全靠它，翻译层必须原样透传。 */
interface UsageStatsPassThrough {
  usage?: Record<string, number | undefined>;
  contextWindow?: number;
}

export interface TurnEndSessionEvent extends UsageStatsPassThrough {
  type: "turn_end";
}

export interface MessageStartSessionEvent {
  attemptId?: number;
  type: "message_start";
  message: AssistantMessageState | Record<string, unknown>;
}

export interface MessageUpdateSessionEvent {
  attemptId?: number;
  type: "message_update";
  message: AssistantMessageState;
}

export interface MessageEndSessionEvent extends UsageStatsPassThrough {
  attemptId?: number;
  type: "message_end";
  status?: "committed" | "discarded";
  message: AssistantMessageState | Record<string, unknown>;
}

export interface ToolExecutionStartSessionEvent {
  type: "tool_execution_start";
  toolCallId: string;
  toolName: string;
  args: Record<string, unknown>;
}

export interface ToolExecutionUpdateSessionEvent {
  type: "tool_execution_update";
  toolCallId: string;
  toolName: string;
  partialResult: unknown;
  phase?: "awaiting_permission" | "running" | "progress";
}

export interface ToolExecutionEndSessionEvent {
  type: "tool_execution_end";
  toolCallId: string;
  toolName: string;
  result: unknown;
  isError: boolean;
  status?: string;
}

export interface AgentEndSessionEvent extends UsageStatsPassThrough {
  type: "agent_end";
  iterations: number;
  stopReason: string;
  stop_reason?: string;
  finalText?: string;
  final_text?: string;
}

export interface ContextCompactedSessionEvent {
  type: "context_compacted";
  tokensBefore?: number;
  tokensAfter?: number;
  entryId?: string;
  summary?: string;
  inputBudget?: number;
}

export interface AutoRetryStartSessionEvent {
  type: "auto_retry_start";
  attempt: number;
  maxAttempts: number;
  delayMs: number;
  errorMessage: string;
}

export interface AutoRetryEndSessionEvent {
  type: "auto_retry_end";
  success: boolean;
  attempt: number;
  finalError?: string;
}

export type StandardSessionEvent = RuntimeEventEnvelope & (
  | AgentStartSessionEvent
  | TurnStartSessionEvent
  | TurnEndSessionEvent
  | MessageStartSessionEvent
  | MessageUpdateSessionEvent
  | MessageEndSessionEvent
  | ToolExecutionStartSessionEvent
  | ToolExecutionUpdateSessionEvent
  | ToolExecutionEndSessionEvent
  | AgentEndSessionEvent
  | ContextCompactedSessionEvent
  | AutoRetryStartSessionEvent
  | AutoRetryEndSessionEvent
  | PermissionRequestEvent
  | Record<string, unknown>
);

/** 原样提取逐轮统计（usage / contextWindow）；缺失时为 undefined，便于调用方判断。 */
function extractUsageStats(event: Record<string, unknown>): UsageStatsPassThrough {
  const rawUsage = event.usage;
  const rawWindow = event.contextWindow ?? event.context_window;
  return {
    usage:
      typeof rawUsage === "object" && rawUsage !== null
        ? (rawUsage as Record<string, number | undefined>)
        : undefined,
    contextWindow: typeof rawWindow === "number" ? rawWindow : undefined,
  };
}

export class EventTranslator {
  private currentAttemptId: number | undefined;
  private currentAssistantMessage: AssistantMessageState | null = null;

  /**
   * 将 Python RPC 通知或原始事件转为标准会话事件，并跟踪流式消息。
   */
  public translate(raw: unknown): StandardSessionEvent | null {
    if (!raw || typeof raw !== "object") {
      return null;
    }

    const payload = raw as Record<string, unknown>;
    let event: Record<string, unknown> = payload;

    if (
      payload.method === "event" &&
      payload.params &&
      typeof payload.params === "object"
    ) {
      event = payload.params as Record<string, unknown>;
    } else if (
      payload.params &&
      typeof payload.params === "object" &&
      "type" in payload.params
    ) {
      event = payload.params as Record<string, unknown>;
    }

    if (!event.type || typeof event.type !== "string") {
      return null;
    }

    const translated = this.translateEvent(event);
    if (!translated) return null;
    const envelope = Object.fromEntries(
      ["event_id", "event_type", "timestamp", "run_id", "session_id", "branch_id"]
        .filter((key) => key in event)
        .map((key) => [key, event[key]]),
    );
    return { ...translated, ...envelope };
  }

  private translateEvent(event: Record<string, unknown>): StandardSessionEvent | null {
    const rawAttempt = event.attempt_id ?? event.attemptId;
    const attemptId = typeof rawAttempt === "number" ? rawAttempt : undefined;
    switch (event.type) {
      case "agent_start": {
        this.reset();
        return {
          type: "agent_start",
          systemPrompt: String(event.system_prompt ?? event.systemPrompt ?? ""),
          userInput: String(event.user_input ?? event.userInput ?? ""),
        };
      }

      case "turn_start": {
        return {
          type: "turn_start",
          iteration: Number(event.iteration ?? 1),
        };
      }

      case "turn_end": {
        return {
          type: "turn_end",
          ...extractUsageStats(event),
        };
      }

      case "message_start": {
        const rawMsg = event.message as Record<string, unknown> | undefined;
        const role = String(rawMsg?.role ?? "assistant");
        if (role === "assistant") {
          this.currentAttemptId = attemptId;
          this.currentAssistantMessage = {
            role: "assistant",
            content: [],
          };
          return {
            type: "message_start",
            attemptId,
            message: this.cloneMessage(this.currentAssistantMessage),
          };
        }
        return {
          type: "message_start",
          message: rawMsg ?? { role, content: [] },
        };
      }

      case "message_update": {
        if (attemptId !== undefined && attemptId !== this.currentAttemptId) return null;
        if (!this.currentAssistantMessage) {
          this.currentAssistantMessage = {
            role: "assistant",
            content: [],
          };
        }

        const reasoningDelta = event.reasoning_delta ?? event.reasoningDelta;
        if (typeof reasoningDelta === "string" && reasoningDelta !== "") {
          let thinkingBlock = this.currentAssistantMessage.content.find(
            (b): b is ContentThinking => b.type === "thinking",
          );
          if (!thinkingBlock) {
            thinkingBlock = { type: "thinking", thinking: "" };
            this.currentAssistantMessage.content.push(thinkingBlock);
          }
          thinkingBlock.thinking += reasoningDelta;
        }

        const delta = event.delta;
        if (typeof delta === "string" && delta !== "") {
          let textBlock = this.currentAssistantMessage.content.find(
            (b): b is ContentText => b.type === "text",
          );
          if (!textBlock) {
            textBlock = { type: "text", text: "" };
            this.currentAssistantMessage.content.push(textBlock);
          }
          textBlock.text += delta;
        }

        return {
          type: "message_update",
          attemptId,
          message: this.cloneMessage(this.currentAssistantMessage),
        };
      }

      case "message_end": {
        const rawMsg = event.message as Record<string, unknown> | undefined;
        if (rawMsg?.role && rawMsg.role !== "assistant") {
          return {
            type: "message_end",
            message: rawMsg,
            ...extractUsageStats(event),
          };
        }
        if (attemptId !== undefined && attemptId !== this.currentAttemptId) return null;
        if (event.status === "discarded") {
          this.reset();
          return {
            type: "message_end",
            attemptId,
            status: "discarded",
            message: { role: "assistant", content: [] },
          };
        }
        const status = event.status === "committed" ? "committed" : undefined;
        const rawMeta = (rawMsg?.metadata ?? event.metadata) as
          | Record<string, unknown>
          | undefined;
        const stopReason = String(
          event.stop_reason ??
            event.stopReason ??
            rawMeta?.stop_reason ??
            rawMsg?.stopReason ??
            "stop",
        );
        if (this.currentAssistantMessage) {
          if (typeof event.text === "string") {
            const content: ContentBlock[] = [];
            if (typeof event.reasoning === "string" && event.reasoning) {
              content.push({ type: "thinking", thinking: event.reasoning });
            }
            if (event.text) {
              content.push({ type: "text", text: event.text });
            }
            this.currentAssistantMessage.content = content;
          }
          this.currentAssistantMessage.stopReason = stopReason;
          if (rawMeta) {
            this.currentAssistantMessage.metadata = { ...rawMeta };
          }

          // 如果在流式期间未积累任何文本块（如 HTTP 握手阶段直接抛出 401/403/500），
          // 但 message_end 的 rawMsg 携带有 content 错误字符串，则补齐一个 text 块！
          const hasText = this.currentAssistantMessage.content.some(
            (b) => b.type === "text" && Boolean(b.text),
          );
          if (!hasText && rawMsg?.content) {
            const fallbackText =
              typeof rawMsg.content === "string"
                ? rawMsg.content
                : Array.isArray(rawMsg.content)
                  ? rawMsg.content
                      .map((b: any) =>
                        typeof b === "string"
                          ? b
                          : b?.text || b?.thinking || "",
                      )
                      .join("")
                  : String(rawMsg.content);
            if (fallbackText) {
              this.currentAssistantMessage.content.push({
                type: "text",
                text: fallbackText,
              });
            }
          }

          const completedMessage = this.cloneMessage(
            this.currentAssistantMessage,
          );
          this.reset();
          return {
            type: "message_end",
            attemptId,
            status,
            message: completedMessage,
            ...extractUsageStats(event),
          };
        }
        const rawAssistant = rawMsg as AssistantMessageState | undefined;
        const fallbackMsg: AssistantMessageState = rawAssistant
          ? {
              role: "assistant",
              content: Array.isArray(rawAssistant.content)
                ? rawAssistant.content
                : [],
              stopReason,
              metadata: rawMeta ? { ...rawMeta } : undefined,
            }
          : { role: "assistant", content: [], stopReason, metadata: rawMeta };
        return {
          type: "message_end",
          attemptId,
          status,
          message: fallbackMsg,
          ...extractUsageStats(event),
        };
      }

      case "tool_call_start":
      case "tool_execution_start": {
        const toolCallId = String(event.toolCallId ?? event.tool_call_id ?? "");
        const toolName = String(event.toolName ?? event.tool_name ?? "");
        const args = (
          event.args && typeof event.args === "object" ? event.args : {}
        ) as Record<string, unknown>;

        if (this.currentAssistantMessage) {
          this.currentAssistantMessage.content.push({
            type: "toolCall",
            id: toolCallId,
            name: toolName,
            arguments: args,
          });
        }

        return {
          type: "tool_execution_start",
          toolCallId,
          toolName,
          args,
        };
      }

      case "tool_call_update":
      case "tool_execution_update": {
        const phase = event.phase;
        const toolPhase = phase === "awaiting_permission" || phase === "running" || phase === "progress"
          ? phase : undefined;
        return {
          type: "tool_execution_update",
          toolCallId: String(event.toolCallId ?? event.tool_call_id ?? ""),
          toolName: String(event.toolName ?? event.tool_name ?? ""),
          partialResult: event.partialResult ?? event.partial_result ?? event.progress ?? toolPhase,
          phase: toolPhase,
        };
      }

      case "tool_call_end":
      case "tool_execution_end": {
        const status = typeof event.status === "string" ? event.status : undefined;
        return {
          type: "tool_execution_end",
          toolCallId: String(event.toolCallId ?? event.tool_call_id ?? ""),
          toolName: String(event.toolName ?? event.tool_name ?? ""),
          result: event.result ?? status,
          isError: Boolean(event.isError ?? event.is_error ?? (status && status !== "success")),
          status,
        };
      }

      case "agent_end": {
        this.reset();
        const stopReason = String(
          event.stop_reason ?? event.stopReason ?? "completed",
        );
        const finalText = String(event.final_text ?? event.finalText ?? "");
        return {
          type: "agent_end",
          iterations: Number(event.iterations ?? 1),
          stopReason,
          stop_reason: stopReason,
          finalText,
          final_text: finalText,
          ...extractUsageStats(event),
        };
      }

      case "context_compacted": {
        const tokensBefore =
          typeof event.tokensBefore === "number"
            ? event.tokensBefore
            : typeof event.tokens_before === "number"
              ? event.tokens_before
              : undefined;
        const tokensAfter =
          typeof event.tokensAfter === "number"
            ? event.tokensAfter
            : typeof event.tokens_after === "number"
              ? event.tokens_after
              : undefined;
        return {
          type: "context_compacted",
          tokensBefore,
          tokensAfter,
          entryId: typeof event.entry_id === "string" ? event.entry_id : undefined,
          summary: typeof event.summary === "string" ? event.summary : undefined,
          inputBudget: typeof event.input_budget === "number" ? event.input_budget : undefined,
        };
      }

      case "auto_retry_start": {
        return {
          type: "auto_retry_start",
          attempt: Number(event.attempt ?? 1),
          maxAttempts: Number(event.maxAttempts ?? event.max_attempts ?? 3),
          delayMs: Number(event.delayMs ?? event.delay_ms ?? 2000),
          errorMessage: String(event.errorMessage ?? event.error_message ?? ""),
        };
      }

      case "auto_retry_end": {
        return {
          type: "auto_retry_end",
          success: Boolean(event.success ?? false),
          attempt: Number(event.attempt ?? 1),
          finalError:
            event.finalError || event.final_error
              ? String(event.finalError || event.final_error)
              : undefined,
        };
      }

      default: {
        return { ...event };
      }
    }
  }

  /**
   * 返回当前流式助手消息的副本，空闲时返回 null。
   */
  public getCurrentAssistantMessage(): AssistantMessageState | null {
    return this.currentAssistantMessage
      ? this.cloneMessage(this.currentAssistantMessage)
      : null;
  }

  /**
   * 重置消息跟踪状态。
   */
  public reset(): void {
    this.currentAttemptId = undefined;
    this.currentAssistantMessage = null;
  }

  private cloneMessage(msg: AssistantMessageState): AssistantMessageState {
    return {
      role: msg.role,
      content: msg.content.map((block) => {
        if (block.type === "thinking") {
          return { type: "thinking", thinking: block.thinking };
        }
        if (block.type === "text") {
          return { type: "text", text: block.text };
        }
        if (block.type === "toolCall") {
          return {
            type: "toolCall",
            id: block.id,
            name: block.name,
            arguments: { ...block.arguments },
          };
        }
        const exhaustiveCheck: never = block;
        return exhaustiveCheck;
      }),
      stopReason: msg.stopReason,
      errorMessage: msg.errorMessage,
      metadata: msg.metadata ? { ...msg.metadata } : undefined,
    };
  }
}
