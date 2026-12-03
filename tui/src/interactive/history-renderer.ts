import { Spacer, Text } from "@earendil-works/pi-tui";
import { AssistantMessageComponent } from "../components/assistant-message.js";
import { CompactionSummaryMessageComponent } from "../components/compaction-summary-message.js";
import { ToolExecutionComponent } from "../components/tool-execution.js";
import { UserMessageComponent } from "../components/user-message.js";
import type { SessionMessage } from "../client.js";
import type { HistoryEntry } from "../protocol.js";
import { displayMessageContent } from "./event-dispatcher.js";
import { theme } from "../theme/theme.js";
import type { InteractiveMode } from "./interactive-mode.js";

/**
 * 渲染指定会话的历史转录本消息列表到 chatContainer 中。
 */
export function renderSessionHistory(
  mode: InteractiveMode,
  messages: SessionMessage[],
  banner?: string,
  entries?: HistoryEntry[],
): void {
  mode.chatContainer.clear();
  mode.activeToolCalls.clear();
  mode.currentStreamingAssistant = undefined;
  mode.latestAssistantMessage = undefined;

  if (banner) {
    const bannerComp = new AssistantMessageComponent();
    bannerComp.appendTextDelta(banner);
    bannerComp.finalize();
    mode.chatContainer.addChild(bannerComp);
  } else if (!messages || messages.length === 0) {
    const welcome = new Text(
      theme.fg("muted", "欢迎使用 MCode！输入需求或按 / 开启命令菜单。"),
      1,
      0,
    );
    mode.chatContainer.addChild(welcome);
  }

  if (!messages || messages.length === 0) {
    mode.ui.requestRender();
    return;
  }

  appendSessionMessages(mode, messages, entries);
  mode.transcriptScrollView?.scrollToEnd();
  mode.ui.requestRender();
}

export function appendSessionMessages(
  mode: InteractiveMode,
  messages: SessionMessage[],
  entries?: HistoryEntry[],
): void {
  const pendingTools = new Map<string, ToolExecutionComponent>();
  const transcript = entries?.length
    ? entries.map((entry) => entry.record_type === "CompactionEntry" ? entry : entry.message)
    : messages;

  for (const msg of transcript) {
    if (!msg) continue;
    if ("record_type" in msg) {
      const entry = msg as HistoryEntry & { input_tokens_before?: number };
      mode.chatContainer.addChild(new Spacer(1));
      mode.chatContainer.addChild(new CompactionSummaryMessageComponent({
        summary: Object.values(entry.summary ?? {}).join("\n"),
        tokensBefore: entry.input_tokens_before ?? 0,
      }));
      continue;
    }
    const message = msg as SessionMessage;
    if (message.role === "user") {
      mode.chatContainer.addChild(new UserMessageComponent(displayMessageContent(message.content)));
      mode.chatContainer.addChild(new Spacer(1));
    } else if (message.role === "assistant") {
      const assistantComp = new AssistantMessageComponent();
      const thinking = message.metadata?.thinking || message.metadata?.reasoning_content;
      if (thinking) assistantComp.setReasoning(thinking);
      const assistantText = displayMessageContent(message.content);
      if (assistantText) {
        assistantComp.setContent(assistantText);
        mode.latestAssistantMessage = assistantComp;
      }
      if (thinking || assistantText) {
        assistantComp.finalize();
        mode.chatContainer.addChild(assistantComp);
        mode.chatContainer.addChild(new Spacer(1));
      }

      for (const call of message.metadata?.tool_calls ?? []) {
        const toolName = call.name || call.function?.name || "tool";
        const tool = new ToolExecutionComponent(toolName, call.id, toolArguments(call));
        mode.chatContainer.addChild(tool);
        mode.chatContainer.addChild(new Spacer(1));
        pendingTools.set(call.id, tool);
      }
    } else if (message.role === "tool") {
      const callId = message.metadata?.tool_call_id ?? "";
      const tool = pendingTools.get(callId);
      if (tool) {
        tool.updateResult(message.content, Boolean(message.metadata?.is_error));
        pendingTools.delete(callId);
      } else {
        const standalone = new ToolExecutionComponent(message.metadata?.tool_name || "tool", callId, {});
        standalone.updateResult(message.content, Boolean(message.metadata?.is_error));
        mode.chatContainer.addChild(standalone);
      }
    }
  }

  for (const tool of pendingTools.values()) {
    tool.updateResult("工具结果未记录", true);
  }
}

function toolArguments(call: NonNullable<NonNullable<SessionMessage["metadata"]>["tool_calls"]>[number]): Record<string, unknown> {
  const raw = call.args ?? call.function?.arguments ?? call.arguments;
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : { raw };
    } catch {
      return { raw };
    }
  }
  return raw && typeof raw === "object" ? raw as Record<string, unknown> : {};
}

export function updateToolResults(
  tools: ReadonlyMap<string, ToolExecutionComponent>,
  messages: SessionMessage[],
): void {
  for (const message of messages) {
    if (message.role === "assistant") {
      for (const call of message.metadata?.tool_calls ?? []) {
        tools.get(call.id)?.updateArgs(toolArguments(call));
      }
    } else if (message.role === "tool" && message.metadata?.tool_call_id) {
      const tool = tools.get(message.metadata.tool_call_id);
      tool?.updateResult(message.content, Boolean(message.metadata.is_error), tool.elapsed);
    }
  }
}
