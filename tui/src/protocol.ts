export interface JsonRpcRequest {
  jsonrpc: "2.0";
  id: number | string;
  request_id?: number | string;
  method: string;
  params?: Record<string, unknown>;
}

export interface JsonRpcResponse {
  jsonrpc: "2.0";
  id: number | string;
  request_id?: number | string;
  success?: boolean;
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

export interface RuntimeEventEnvelope {
  event_id?: string;
  event_type?: string;
  timestamp?: string;
  run_id?: string | null;
  session_id?: string | null;
  branch_id?: string | null;
}

export interface PermissionRequestEvent {
  type: "permission_requested";
  run_id: string;
  tool_call_id: string;
  tool_name: string;
  summary: string;
  target: string | null;
}

export type PermissionDecision = "allow" | "deny";

export interface SessionInfo {
  session_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  active_branch_id: string;
  schema_version: number;
  metadata: Record<string, unknown>;
}

export interface BranchInfo {
  branch_id: string;
  name: string;
  parent_branch_id: string | null;
  forked_from_entry_id: string | null;
  head_entry_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface HistoryEntry {
  entry_id: string;
  parent_id: string | null;
  branch_id: string;
  timestamp: string;
  record_type: "MessageEntry" | "CompactionEntry";
  message?: ChatMessage;
  summary?: Record<string, string>;
}

export type AgentEvent = RuntimeEventEnvelope & (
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
  | AutoRetryEndEvent
  | PermissionRequestEvent
  | { type: "context_compacted"; entry_id: string; summary: string; tokens_before: number; tokens_after: number; input_budget: number }
  | { type: "context_warning"; message: string }
  | { type: "session_changed"; session: SessionInfo | null; branch: BranchInfo | null }
  | { type: "branch_changed"; branch: BranchInfo }
);
