import * as fs from "node:fs";
import * as path from "node:path";
import * as process from "node:process";
import {
  CombinedAutocompleteProvider,
  type Component,
  Container,
  type EditorTheme,
  isViewportTUI,
  matchesKey,
  type SlashCommand,
  Spacer,
  Text,
} from "@earendil-works/pi-tui";
import type { StandardSessionEvent } from "../bridge/event-translator.js";
import { KernelBridge, type SessionHistory } from "../bridge/kernel-bridge.js";
import { AssistantMessageComponent } from "../components/assistant-message.js";
import { CustomEditor } from "../components/custom-editor.js";
import type { BranchInfo, MessageContent, MessageContentBlock, PermissionRequestEvent } from "../protocol.js";
import { FooterComponent } from "../components/footer.js";
import { HeaderComponent } from "../components/header.js";
import {
  StatusIndicator,
  WorkingStatusIndicator,
} from "../components/status-indicator.js";
import { PermissionPrompt } from "../components/permission-prompt.js";
import type { ToolExecutionComponent } from "../components/tool-execution.js";
import { UserMessageComponent } from "../components/user-message.js";
import {
  openForkSelector,
  openSessionSelector,
  openThemeSelector,
  openTreeSelector,
} from "./selector-manager.js";
import { appendSessionMessages, renderSessionHistory, updateToolResults } from "./history-renderer.js";
import {
  dispatchAgentEvent,
  displayMessageContent,
} from "./event-dispatcher.js";
import { theme } from "../theme/theme.js";
import { createChatViewport } from "./chat-viewport.js";
import {
  createInteractiveTui,
  type InteractiveTuiOptions,
} from "./tui-renderer.js";

import {
  BUILTIN_SLASH_COMMANDS,
  executeSlashCommand,
} from "./slash-commands.js";

export interface InteractiveModeOptions extends InteractiveTuiOptions {
  workspace?: string;
  model?: string;
  sessionName?: string;
  debug?: boolean;
}

export { BUILTIN_SLASH_COMMANDS };

function findFdPath(): string | undefined {
  const envPath = process.env.PATH || "";
  const paths = envPath.split(path.delimiter);
  const isWindows = process.platform === "win32";
  const names = isWindows ? ["fd.exe", "fdfind.exe"] : ["fd", "fdfind"];

  for (const dir of paths) {
    for (const name of names) {
      const fullPath = path.join(dir, name);
      try {
        if (fs.existsSync(fullPath)) {
          return fullPath;
        }
      } catch {
        // ignore
      }
    }
  }
  return undefined;
}

export class InteractiveMode {
  public readonly ui: ReturnType<typeof createInteractiveTui>;
  public readonly chatContainer: Container;
  public readonly documentContainer: Container;
  public readonly pendingMessagesContainer: Container;
  public readonly statusContainer: Container;
  public readonly editorContainer: Container;
  public readonly defaultEditor: CustomEditor;
  public readonly footer: FooterComponent;
  public readonly header: HeaderComponent;

  private activeSelectorToken?: object;
  private activeSelectorDispose?: () => void;
  public activeSelectorComponent?: Component;
  private readonly pendingPermissions: PermissionRequestEvent[] = [];
  private closePermission?: () => void;
  private removeInputListener?: () => void;

  public currentStreamingAssistant?: AssistantMessageComponent;
  public latestAssistantMessage?: AssistantMessageComponent;
  public readonly runIds = new Set<string>();
  private submittedQueuedMessage = false;
  public activeToolCalls = new Map<string, ToolExecutionComponent>();
  public transcriptScrollView?: ReturnType<typeof createChatViewport>["transcript"];
  public isStreaming = false;
  public isWorking = false;
  public isSubmitting = false;
  public pendingSteeringList: MessageContent[] = [];
  public pendingFollowupList: MessageContent[] = [];
  public currentModelName = "default";
  public workspace: string;
  public onExit?: () => Promise<void> | void;
  private unsubscribeBridge?: () => void;
  public hasRenderedTurnError = false;
  public sessionId?: string;

  public get isBusy(): boolean {
    return this.isSubmitting || this.isStreaming;
  }

  constructor(
    public readonly bridge: KernelBridge,
    public readonly options: InteractiveModeOptions = {},
  ) {
    this.workspace = path.resolve(options.workspace || process.cwd());
    this.currentModelName = options.model || "default";
    // 1. 初始化终端 UI 宿主
    this.ui = createInteractiveTui({
      tuiMode: options.tuiMode || "regular",
      showHardwareCursor: options.showHardwareCursor ?? false,
      logDirectory: options.logDirectory || "",
      terminal: options.terminal,
    });

    // 2. 初始化核心布局容器
    this.documentContainer = new Container();
    this.chatContainer = new Container();
    this.header = new HeaderComponent("0.1.0");

    this.documentContainer.addChild(this.header);
    this.documentContainer.addChild(new Spacer(1));
    this.documentContainer.addChild(this.chatContainer);

    this.pendingMessagesContainer = new Container();
    this.statusContainer = new Container();
    this.editorContainer = new Container();

    // 3. 初始化 Footer
    this.footer = new FooterComponent(
      {
        workspace: this.workspace,
        modelName: this.currentModelName,
        sessionName: options.sessionName,
        debugMode: Boolean(options.debug),
      },
      () => this.ui.requestRender(),
    );

    // 4. 初始化 Editor 与 Autocomplete
    this.defaultEditor = this.createEditor();
    this.editorContainer.addChild(this.defaultEditor);

    // 5. 挂载视口与组件 (对齐 Pi 原厂 mountInteractiveTui 架构规范)
    if (isViewportTUI(this.ui)) {
      const viewport = createChatViewport({
        document: this.documentContainer,
        pendingMessages: this.pendingMessagesContainer,
        status: this.statusContainer,
        editor: this.editorContainer,
        footer: this.footer,
      });
      this.transcriptScrollView = viewport.transcript;
      this.ui.setLayoutRoot(viewport.root);
    } else {
      this.ui.addChild(this.documentContainer);
      this.ui.addChild(this.pendingMessagesContainer);
      this.ui.addChild(this.statusContainer);
      this.ui.addChild(this.editorContainer);
      this.ui.addChild(this.footer);
    }
    this.ui.setFocus(this.defaultEditor);
  }

  public init(): void {
    // 1. 订阅 KernelBridge 事件
    this.subscribeToBridge();

    // 2. 注册终端按键拦截
    this.setupKeybindings();

    // 3. 首次启动刷新
    this.ui.requestRender();
  }

  public start(): void {
    this.ui.start();
  }

  public stop(): void {
    this.removeInputListener?.();
    this.removeInputListener = undefined;
    this.pendingPermissions.length = 0;
    this.closePermission?.();
    this.closePermission = undefined;
    this.disposeActiveSelector();
    this.clearStatusDisplay();
    for (const tool of this.activeToolCalls.values()) {
      tool.dispose();
    }
    this.footer.dispose();
    if (this.unsubscribeBridge) {
      this.unsubscribeBridge();
      this.unsubscribeBridge = undefined;
    }
    this.ui.stop();
  }

  public dispose(): void {
    this.stop();
  }

  // --------------------------------------------------------------------------
  // 事件处理与流式分发
  // --------------------------------------------------------------------------

  private subscribeToBridge(): void {
    this.unsubscribeBridge = this.bridge.subscribe((event) => {
      this.handleAgentEvent(event);
    });
  }

  public updatePendingMessagesDisplay(): void {
    this.pendingMessagesContainer.clear();
    if (this.pendingSteeringList.length === 0 && this.pendingFollowupList.length === 0) {
      this.ui.requestRender();
      return;
    }

    for (const text of this.pendingSteeringList) {
      this.pendingMessagesContainer.addChild(
        new Text(theme.dim(`Steering: ${displayMessageContent(text)}`), 0, 0),
      );
    }
    for (const text of this.pendingFollowupList) {
      this.pendingMessagesContainer.addChild(
        new Text(theme.dim(`Follow-up: ${displayMessageContent(text)}`), 0, 0),
      );
    }
    this.pendingMessagesContainer.addChild(
      new Text(theme.dim("  ↳ Alt+Q to edit all queued messages"), 0, 0),
    );
    this.ui.requestRender();
  }

  public async handleFollowUp(): Promise<void> {
    const text = this.defaultEditor.getExpandedText().trim();
    if (this.defaultEditor.disableSubmit || !text) return;

    const content = this.defaultEditor.getMessageContent(text);
    this.defaultEditor.addToHistory(text);
    this.defaultEditor.setText("");
    this.defaultEditor.clearImageAttachments();

    if (this.isBusy) {
      await this.queueMessage("followup", content);
    } else {
      await this.handleUserInput(text, typeof content === "string" ? undefined : content);
    }
  }

  public async queueMessage(kind: "steer" | "followup", content: MessageContent): Promise<void> {
    if (!this.isBusy) {
      this.appendErrorMessage("当前没有正在执行的任务。");
      return;
    }
    const pending = kind === "steer" ? this.pendingSteeringList : this.pendingFollowupList;
    pending.push(content);
    this.updatePendingMessagesDisplay();
    try {
      const result = await (kind === "steer" ? this.bridge.steer(content) : this.bridge.followUp(content));
      if (!result.queued) throw new Error("当前任务已结束。");
      this.submittedQueuedMessage = true;
    } catch (error) {
      const index = pending.indexOf(content);
      if (index !== -1) pending.splice(index, 1);
      this.updatePendingMessagesDisplay();
      this.appendErrorMessage(error);
    }
  }

  public async restoreQueuedMessagesToEditor(): Promise<void> {
    const allPending = [...this.pendingSteeringList, ...this.pendingFollowupList];
    if (allPending.length === 0) return;

    this.pendingSteeringList = [];
    this.pendingFollowupList = [];
    this.updatePendingMessagesDisplay();

    const current = this.defaultEditor.getMessageContent();
    const inputs = current.length > 0 ? [current, ...allPending] : allPending;
    const blocks: MessageContentBlock[] = [];
    inputs.forEach((content, index) => {
      if (index > 0) blocks.push({ type: "text", text: "\n\n" });
      if (typeof content === "string") blocks.push({ type: "text", text: content });
      else blocks.push(...content);
    });
    this.defaultEditor.setMessageContent(blocks);

    try {
      await this.bridge.clearQueue();
    } catch (error) {
      this.appendErrorMessage(error);
    }
  }

  public handleAgentEvent(event: StandardSessionEvent): void {
    dispatchAgentEvent(this, event);
  }

  public requestPermission(request: PermissionRequestEvent): void {
    this.pendingPermissions.push(request);
    this.showNextPermission();
  }

  public dismissPermission(toolCallId?: string): void {
    const index = toolCallId === undefined
      ? 0 : this.pendingPermissions.findIndex((request) => request.tool_call_id === toolCallId);
    if (index < 0 || this.pendingPermissions.length === 0) return;

    if (toolCallId === undefined) this.pendingPermissions.length = 0;
    else this.pendingPermissions.splice(index, 1);
    if (index === 0) {
      this.closePermission?.();
      this.closePermission = undefined;
      this.showNextPermission();
    }
  }

  private showNextPermission(): void {
    const request = this.pendingPermissions[0];
    if (!request || this.closePermission) return;
    this.showSelector((done) => {
      this.closePermission = done;
      const prompt = new PermissionPrompt(request, (decision) => {
        this.dismissPermission(request.tool_call_id);
        void this.bridge.replyToPermission(request, decision).then(({ accepted }) => {
          if (!accepted) this.appendErrorMessage("该审批请求已失效。");
        }).catch((error: unknown) => this.appendErrorMessage(error));
      });
      return { component: prompt, focus: prompt };
    });
  }

  public updateFooterUsage(
    usage: Record<string, unknown>,
    contextWindow?: number,
  ): void {
    if (!usage) return;
    const u = usage as Record<string, number | undefined>;
    this.footer.update({
      inputTokens: u.input ?? u.prompt_tokens,
      outputTokens: u.output ?? u.completion_tokens,
      cacheReadTokens: u.cacheRead ?? u.cache_read,
      cacheWriteTokens: u.cacheWrite ?? u.cache_write,
      cacheHitRate: u.cacheHitRate ?? u.latestCacheHitRate,
      costUsd: u.cost ?? u.cost_usd,
      totalTokens: u.total ?? u.total_tokens,
      contextTokens: u.contextTokens ?? u.total ?? u.total_tokens,
      contextWindow: contextWindow ?? this.footer.getContextWindow(),
    });
  }

  // --------------------------------------------------------------------------
  // 编辑器与输入提交
  // --------------------------------------------------------------------------

  private createEditor(): CustomEditor {
    const editorTheme: EditorTheme = {
      borderColor: (str: string) => theme.fg("borderMuted", str),
      selectList: {
        selectedPrefix: (s: string) => theme.fg("accent", s),
        selectedText: (s: string) => theme.bold(theme.fg("accent", s)),
        description: (s: string) => theme.fg("muted", s),
        scrollInfo: (s: string) => theme.dim(s),
        noMatch: (_text: string) => theme.dim("无匹配项"),
      },
    };

    const editor = new CustomEditor(this.ui, editorTheme, {
      embedWorkingStatus: true,
    });

    editor.setAutocompleteProvider(this.createAutocompleteProvider());

    editor.onSubmit = async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed) return;
      const content = editor.getMessageContent(text);
      editor.addToHistory(trimmed);
      editor.setText("");
      editor.clearImageAttachments();
      await this.handleUserInput(trimmed, typeof content === "string" ? undefined : content);
    };

    return editor;
  }

  private createAutocompleteProvider(): CombinedAutocompleteProvider {
    const commands: SlashCommand[] = BUILTIN_SLASH_COMMANDS;
    return new CombinedAutocompleteProvider(commands, this.workspace, findFdPath());
  }

  public setWorkspace(workspace: string): void {
    this.workspace = workspace;
    this.footer.update({ workspace });
    this.defaultEditor.setAutocompleteProvider(this.createAutocompleteProvider());
  }

  public async handleUserInput(input: string, content?: MessageContentBlock[]): Promise<void> {
    if (!content && input.startsWith("/")) {
      await this.handleSlashCommand(input);
      return;
    }

    if (this.isBusy) {
      await this.queueMessage("steer", content ?? input);
      return;
    }

    this.isSubmitting = true;
    const transcriptStart = this.chatContainer.children.length;
    this.chatContainer.addChild(new UserMessageComponent(input));
    this.chatContainer.addChild(new Spacer(1));
    this.ui.requestRender();

    try {
      this.footer.update({ isBusy: true });
      const historyStart = this.sessionId ? 0 : (await this.bridge.getSessionHistory()).messages.length;
      const result = await this.bridge.prompt(content ?? input);
      if (this.activeToolCalls.size || this.submittedQueuedMessage) {
        const history = await this.bridge.getSessionHistory();
        const entries = history.entries.filter((entry) =>
          "run_id" in entry && typeof entry.run_id === "string" && this.runIds.has(entry.run_id));
        const messages = history.session_id
          ? entries.flatMap((entry) => entry.message ? [entry.message] : [])
          : history.messages.slice(historyStart);
        if (this.submittedQueuedMessage && messages.filter((message) => message.role === "user").length > 1) {
          for (const child of this.chatContainer.children.slice(transcriptStart)) {
            this.chatContainer.removeChild(child);
          }
          appendSessionMessages(this, messages);
        } else {
          updateToolResults(this.activeToolCalls, messages);
        }
      }
      if (result.error && !this.hasRenderedTurnError) this.appendErrorMessage(result.error);
      if (result.status === "cancelled") this.appendSystemNotice("执行已中断。");
    } catch (error) {
      this.appendErrorMessage(error);
    } finally {
      this.isSubmitting = false;
      this.isStreaming = false;
      this.isWorking = false;
      this.activeToolCalls.clear();
      this.runIds.clear();
      this.submittedQueuedMessage = false;
      this.pendingSteeringList = [];
      this.pendingFollowupList = [];
      this.updatePendingMessagesDisplay();
      this.clearStatusDisplay();
      this.footer.update({ isBusy: false });
      this.ui.requestRender();
    }
  }

  public refreshToolResults(): void {
    if (!this.sessionId || ![...this.activeToolCalls.values()].some((tool) => tool.finished)) return;
    const tools = new Map(this.activeToolCalls);
    const runIds = new Set(this.runIds);
    void this.bridge.getSessionHistory().then(({ entries }) => {
      const messages = entries.flatMap((entry) =>
        entry.message && "run_id" in entry && typeof entry.run_id === "string" && runIds.has(entry.run_id)
          ? [entry.message] : []);
      updateToolResults(tools, messages);
      this.ui.requestRender();
    }).catch(() => {
      // A later model turn or the final prompt response can refresh the results.
    });
  }

  public async abort(restoreQueue = false): Promise<void> {
    try {
      const result = await this.bridge.abort();
      if (result.aborted && restoreQueue) await this.restoreQueuedMessagesToEditor();
    } catch (error) {
      this.appendErrorMessage(error);
    }
  }

  public async handleExit(): Promise<void> {
    if (this.onExit) await this.onExit();
    else this.stop();
  }

  // --------------------------------------------------------------------------
  // 快捷键拦截与生命周期
  // --------------------------------------------------------------------------

  private setupKeybindings(): void {
    this.removeInputListener = this.ui.addInputListener((data: string) => {
      if (matchesKey(data, "ctrl+c") && this.isBusy) {
        void this.abort();
        return { consume: true };
      }
      // 若当前挂载了活动的 Selector，直接委托给 Selector 处理键盘事件并消费
      if (this.activeSelectorComponent) {
        this.activeSelectorComponent.handleInput?.(data);
        this.ui.requestRender();
        return { consume: true };
      }

      if (matchesKey(data, "ctrl+v") || matchesKey(data, "ctrl+shift+v")) {
        void this.defaultEditor.pasteImageFromClipboard().then((pasted) => {
          if (!pasted) {
            this.defaultEditor.handleInput?.(data);
          }
          this.ui.requestRender();
        });
        return { consume: true };
      } else if (matchesKey(data, "ctrl+c")) {
        if (this.defaultEditor.getText().length > 0) {
          this.defaultEditor.setText("");
          this.defaultEditor.clearImageAttachments();
          this.ui.requestRender();
          return { consume: true };
        }
        void this.handleExit();
        return { consume: true };
      } else if (matchesKey(data, "ctrl+d")) {
        if (this.defaultEditor.getText().length === 0 && !this.isBusy) {
          void this.handleExit();
          return { consume: true };
        }
      } else if (matchesKey(data, "ctrl+q")) {
        void this.handleFollowUp();
        return { consume: true };
      } else if (matchesKey(data, "escape")) {
        if (this.isBusy) {
          void this.abort(true);
          return { consume: true };
        }
      } else if (matchesKey(data, "alt+up") || matchesKey(data, "alt+q")) {
        if (this.pendingSteeringList.length > 0 || this.pendingFollowupList.length > 0) {
          void this.restoreQueuedMessagesToEditor();
          this.ui.requestRender();
          return { consume: true };
        }
      } else if (matchesKey(data, "ctrl+o")) {
        const targetAssistant =
          this.currentStreamingAssistant || this.latestAssistantMessage;
        if (targetAssistant) {
          targetAssistant.toggleThinking();
        }
        for (const child of this.chatContainer.children) {
          if ("toggleExpanded" in child && typeof child.toggleExpanded === "function") {
            child.toggleExpanded();
          }
        }
        this.ui.requestRender();
        return { consume: true };
      }
      return undefined;
    });
  }

  // --------------------------------------------------------------------------
  // 动态选择器与视口抽换 (showSelector)
  // --------------------------------------------------------------------------

  public showSelector(
    create: (done: () => void) => {
      component: Component;
      focus: Component;
      dispose?: () => void;
    },
  ): void {
    const token = {};
    let dispose: (() => void) | undefined;

    const done = () => {
      dispose?.();
      if (this.activeSelectorToken !== token) return;
      this.activeSelectorToken = undefined;
      this.activeSelectorDispose = undefined;
      this.activeSelectorComponent = undefined;
      this.editorContainer.clear();
      this.editorContainer.addChild(this.defaultEditor);
      this.ui.setFocus(this.defaultEditor);
      this.ui.requestRender();
    };

    const created = create(done);
    dispose = created.dispose;

    this.disposeActiveSelector();
    this.activeSelectorToken = token;
    this.activeSelectorDispose = dispose;
    this.activeSelectorComponent = created.component;

    this.editorContainer.clear();
    this.editorContainer.addChild(created.component);
    this.ui.setFocus(created.focus);
    this.ui.requestRender();
  }

  private disposeActiveSelector(): void {
    this.activeSelectorDispose?.();
    this.activeSelectorDispose = undefined;
    this.activeSelectorToken = undefined;
    this.activeSelectorComponent = undefined;
  }

  // --------------------------------------------------------------------------
  // 常用选择器封装
  // --------------------------------------------------------------------------

  public showSessionSelector(): void {
    openSessionSelector(this);
  }

  public showThemeSelector(): void {
    openThemeSelector(this);
  }

  public showTreeSelector(): void {
    openTreeSelector(this);
  }

  public async showForkSelector(): Promise<void> {
    await openForkSelector(this);
  }

  public async handleSlashCommand(input: string): Promise<void> {
    await executeSlashCommand(this, input);
  }

  public renderSessionHistory(history: Pick<SessionHistory, "messages"> & Partial<SessionHistory>, banner?: string): void {
    this.setSession(history.session_id, history.session_name, history.branch);
    renderSessionHistory(this, history.messages, banner, history.entries);
  }

  public setSession(id?: string, title?: string, branch?: BranchInfo): void {
    this.sessionId = id;
    this.footer.update({
      sessionName: [title || id, branch?.name].filter(Boolean).join(" · "),
    });
  }

  // --------------------------------------------------------------------------
  // 辅助渲染方法
  // --------------------------------------------------------------------------

  public appendSystemNotice(text: string): void {
    const notice = new Text(theme.fg("accent", text), 1, 0);
    this.chatContainer.addChild(notice);
    this.ui.requestRender();
  }

  public appendErrorMessage(text: unknown): void {
    const str =
      typeof text === "string"
        ? text
        : Array.isArray(text)
          ? text
              .map((b: any) =>
                typeof b === "string" ? b : b?.text || b?.thinking || "",
              )
              .join("")
          : typeof text === "object" && text !== null
            ? (text as any).message || JSON.stringify(text)
            : String(text ?? "");
    const errorNotice = new Text(theme.fg("error", `⚠ ${str}`), 1, 0);
    this.chatContainer.addChild(errorNotice);
    this.ui.requestRender();
  }

  public activeStatusIndicator: StatusIndicator | null = null;

  public showWorkingStatusIndicator(message = "Working"): void {
    this.clearStatusDisplay();
    const colorFn = (str: string) => theme.fg("accent", str);
    const indicator = new WorkingStatusIndicator(
      this.ui,
      message,
      undefined,
      colorFn,
    );
    indicator.start();
    this.activeStatusIndicator = indicator;
    this.defaultEditor.setWorkingStatusIndicator(indicator);
    this.footer.update({ isBusy: true });
    this.ui.requestRender();
  }

  public clearStatusDisplay(): void {
    if (this.activeStatusIndicator) {
      this.activeStatusIndicator.dispose();
      this.activeStatusIndicator = null;
    }
    this.defaultEditor.setWorkingStatusIndicator(undefined);
    this.statusContainer.clear();
    this.ui.requestRender();
  }
}
