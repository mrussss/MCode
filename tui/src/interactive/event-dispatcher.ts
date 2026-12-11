import { Spacer } from "@earendil-works/pi-tui";
import { AssistantMessageComponent } from "../components/assistant-message.js";
import { ToolExecutionComponent } from "../components/tool-execution.js";
import { UserMessageComponent } from "../components/user-message.js";
import { CompactionSummaryMessageComponent } from "../components/compaction-summary-message.js";
import type { ContentBlock, StandardSessionEvent } from "../bridge/event-translator.js";
import type { BranchInfo, MessageContent, PermissionRequestEvent, SessionInfo } from "../protocol.js";
import type { InteractiveMode } from "./interactive-mode.js";

export function displayMessageContent(content: MessageContent): string {
  return typeof content === "string"
    ? content
    : content.map((block) => (block.type === "image" ? "[image]" : block.text)).join("");
}

interface RenderedMessage {
  role: string;
  content: MessageContent | ContentBlock[];
  stopReason?: string;
}

function updateAssistant(component: AssistantMessageComponent, message: RenderedMessage): void {
  if (typeof message.content === "string") {
    component.setContent(message.content);
    return;
  }
  let reasoning = "";
  let text = "";
  for (const block of message.content) {
    if (block.type === "thinking") reasoning += block.thinking;
    if (block.type === "text") text += block.text;
  }
  if (reasoning) component.setReasoning(reasoning);
  if (text) component.setContent(text);
}

/**
 * 集中分发处理 Python 内核传来的 ReAct 生命周期事件并驱动组件挂载与状态流转。
 */
export function dispatchAgentEvent(mode: InteractiveMode, event: StandardSessionEvent): void {
  switch (event.type) {
    case "agent_start": {
      mode.isStreaming = true;
      mode.isWorking = true;
      mode.hasRenderedTurnError = false;
      mode.currentStreamingAssistant = undefined;
      if (event.run_id) mode.runIds.add(event.run_id);
      mode.showWorkingStatusIndicator("Working");
      break;
    }

    case "turn_start": {
      mode.isWorking = true;
      mode.hasRenderedTurnError = false;
      mode.showWorkingStatusIndicator("Working");
      break;
    }

    case "message_start": {
      const message = event.message as RenderedMessage;
      if (message.role === "user") {
        const content = displayMessageContent(message.content as MessageContent);
        mode.chatContainer.addChild(new UserMessageComponent(content));
        mode.chatContainer.addChild(new Spacer(1));
      } else if (message.role === "assistant") {
        mode.currentStreamingAssistant = new AssistantMessageComponent();
        mode.chatContainer.addChild(mode.currentStreamingAssistant);
        mode.chatContainer.addChild(new Spacer(1));
        mode.refreshToolResults();
      }
      break;
    }

    case "message_update": {
      if (!mode.currentStreamingAssistant) {
        mode.currentStreamingAssistant = new AssistantMessageComponent();
        mode.chatContainer.addChild(mode.currentStreamingAssistant);
        mode.chatContainer.addChild(new Spacer(1));
      }
      updateAssistant(mode.currentStreamingAssistant, event.message as RenderedMessage);
      break;
    }

    case "message_end": {
      const message = event.message as RenderedMessage;
      if (message.role !== "assistant") break;
      const assistant = mode.currentStreamingAssistant;
      mode.currentStreamingAssistant = undefined;
      if (event.status === "discarded" || message.stopReason === "cancelled") {
        if (assistant) mode.chatContainer.removeChild(assistant);
        break;
      }
      if (assistant) {
        updateAssistant(assistant, message);
        assistant.finalize();
        if (assistant.getContentText()) mode.latestAssistantMessage = assistant;
      }
      if (event.usage) {
        mode.updateFooterUsage(event.usage as Record<string, number>, event.contextWindow as number | undefined);
      }
      break;
    }

    case "tool_execution_start": {
      const id = String(event.toolCallId);
      const name = String(event.toolName);
      const toolComponent = new ToolExecutionComponent(
        name, id, (event.args ?? {}) as Record<string, unknown>, () => mode.ui.requestRender(),
      );
      mode.activeToolCalls.set(id, toolComponent);
      mode.chatContainer.addChild(toolComponent);
      mode.chatContainer.addChild(new Spacer(1));
      mode.showWorkingStatusIndicator(`正在执行工具 · ${name}`);
      break;
    }

    case "tool_execution_update": {
      const tool = mode.activeToolCalls.get(String(event.toolCallId));
      if (tool && event.partialResult !== undefined) tool.updatePartialResult(event.partialResult);
      if (event.phase === "awaiting_permission") mode.showWorkingStatusIndicator("等待工具审批");
      if (event.phase === "running") mode.showWorkingStatusIndicator(`正在执行工具 · ${event.toolName}`);
      break;
    }

    case "tool_execution_end": {
      const id = String(event.toolCallId);
      mode.dismissPermission(id);
      mode.activeToolCalls.get(id)?.updateResult(event.result, Boolean(event.isError));
      if (mode.isWorking) mode.showWorkingStatusIndicator("Working");
      break;
    }

    case "turn_end": {
      mode.isWorking = false;
      mode.clearStatusDisplay();
      if (event.usage) {
        mode.updateFooterUsage(event.usage as Record<string, number>, event.contextWindow as number | undefined);
      }
      break;
    }

    case "agent_end": {
      mode.isStreaming = false;
      mode.isWorking = false;
      mode.dismissPermission();
      if (mode.currentStreamingAssistant) {
        if (event.stopReason === "cancelled" || event.stopReason === "deadline_exceeded") {
          mode.chatContainer.removeChild(mode.currentStreamingAssistant);
        } else {
          mode.currentStreamingAssistant.finalize();
        }
        mode.currentStreamingAssistant = undefined;
      }
      for (const tool of mode.activeToolCalls.values()) {
        if (!tool.finished) tool.updateResult("执行中断", true);
      }
      if (event.usage) {
        mode.updateFooterUsage(event.usage as Record<string, number>, event.contextWindow as number | undefined);
      }
      mode.clearStatusDisplay();
      mode.footer.update({ isBusy: false });
      break;
    }

    case "context_compacted": {
      if (typeof event.tokensAfter === "number") mode.footer.update({ contextTokens: event.tokensAfter });
      if (typeof event.summary === "string") {
        mode.chatContainer.addChild(new CompactionSummaryMessageComponent({
          summary: event.summary,
          tokensBefore: Number(event.tokensBefore ?? 0),
        }));
      }
      break;
    }

    case "context_warning":
      mode.appendSystemNotice(String(event.message));
      break;

    case "auto_retry_start": {
      const sec = (Number(event.delayMs) / 1000).toFixed(1);
      mode.showWorkingStatusIndicator(`重试中 (${event.attempt}/${event.maxAttempts}) · ${sec}s (Esc 取消)`);
      break;
    }

    case "auto_retry_end": {
      if (event.success) {
        mode.showWorkingStatusIndicator("Working");
      } else {
        mode.clearStatusDisplay();
        if (event.finalError) {
          mode.appendErrorMessage(event.finalError);
          mode.hasRenderedTurnError = true;
        }
      }
      break;
    }

    case "permission_requested":
      mode.requestPermission(event as PermissionRequestEvent);
      break;

    case "session_changed": {
      const session = event.session as SessionInfo | null;
      mode.setSession(session?.session_id, session?.title, event.branch as BranchInfo | undefined);
      break;
    }
  }

  mode.ui.requestRender();
}
