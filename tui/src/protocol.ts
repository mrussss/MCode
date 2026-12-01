export interface JsonRpcRequest {
  jsonrpc: "2.0";
  id: number | string;
  method: string;
  params?: Record<string, unknown>;
}

export interface JsonRpcResponse {
  jsonrpc: "2.0";
  id: number | string;
  result?: unknown;
  error?: {
    code: number;
    message: string;
    data?: unknown;
  };
}

export interface JsonRpcNotification {
  jsonrpc: "2.0";
  method: string;
  params: Record<string, unknown>;
}

export type MessageContentBlock =
  | { type: "text"; text: string }
  | { type: "image"; data: string; mime_type: "image/png" | "image/jpeg" | "image/webp" | "image/gif" };
export type MessageContent = string | MessageContentBlock[];

export interface ChatMessage {
  role: "user" | "assistant" | "system" | "tool";
  content: MessageContent;
}

export interface AgentStartEvent {
  type: "agent_start";
  system_prompt?: string;
  user_input?: string;
}

export interface AgentEndEvent {
  type: "agent_end";
  iterations: number;
  stop_reason: string;
  final_text?: string;
}

export interface TurnStartEvent {
  type: "turn_start";
  iteration: number;
}

export interface TurnEndEvent {
  type: "turn_end";
}

export interface MessageStartEvent {
  type: "message_start";
  attempt_id?: number;
  message: ChatMessage;
}

export interface MessageUpdateEvent {
  type: "message_update";
  attempt_id?: number;
  message?: ChatMessage;
  delta?: string;
  reasoning_delta?: string;
}

export interface MessageEndEvent {
  type: "message_end";
  attempt_id?: number;
  status?: "committed" | "discarded";
  stop_reason?: string;
  text?: string;
  reasoning?: string;
  usage?: Record<string, number>;
  message: ChatMessage;
}

export interface ToolExecutionStartEvent {
  type: "tool_execution_start";
  toolCallId: string;
  toolName: string;
  args: Record<string, unknown>;
}

export interface ToolExecutionUpdateEvent {
  type: "tool_execution_update";
  toolCallId: string;
  toolName: string;
  args?: Record<string, unknown>;
  partialResult: unknown;
}

export interface ToolExecutionEndEvent {
  type: "tool_execution_end";
  toolCallId: string;
  toolName: string;
  result: unknown;
  isError: boolean;
}

export interface ToolCallStartEvent {
  type: "tool_call_start";
  tool_call_id: string;
  tool_name: string;
}

export interface ToolCallUpdateEvent {
  type: "tool_call_update";
  tool_call_id: string;
  tool_name: string;
  phase: "awaiting_permission" | "running" | "progress";
  progress: string | null;
}

export interface ToolCallEndEvent {
  type: "tool_call_end";
  tool_call_id: string;
  tool_name: string;
  status: "success" | "error" | "invalid" | "rejected" | "cancelled" | "timed_out";
  error_code: string | null;
}

export interface AutoRetryStartEvent {
  type: "auto_retry_start";
  attempt: number;
  max_attempts: number;
  delay_ms: number;
  error_message: string;
}

export interface AutoRetryEndEvent {
  type: "auto_retry_end";
  success: boolean;
  attempt: number;
  final_error: string | null;
}

export type AgentEvent =
  | AgentStartEvent
  | AgentEndEvent
  | TurnStartEvent
  | TurnEndEvent
  | MessageStartEvent
  | MessageUpdateEvent
  | MessageEndEvent
  | ToolExecutionStartEvent
  | ToolExecutionUpdateEvent
  | ToolExecutionEndEvent
  | ToolCallStartEvent
  | ToolCallUpdateEvent
  | ToolCallEndEvent
  | AutoRetryStartEvent
  | AutoRetryEndEvent;
