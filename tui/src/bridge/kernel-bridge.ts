import {
  EventTranslator,
  type StandardSessionEvent,
} from "./event-translator.js";
import type { SessionMessage } from "../client.js";
import type {
  BranchInfo, HistoryEntry, MessageContent, PermissionDecision, PermissionRequestEvent, SessionInfo,
} from "../protocol.js";

export interface SessionHistory extends RpcResponseData {
  session_id?: string;
  session?: SessionInfo;
  branch?: BranchInfo;
  messages: SessionMessage[];
  entries: HistoryEntry[];
}

export interface SessionTree extends RpcResponseData {
  info: SessionInfo;
  branches: BranchInfo[];
  entries: HistoryEntry[];
}

export interface PromptOptions {
  streamingBehavior?: "steer" | "followUp";
  [key: string]: unknown;
}

export interface RpcResponseData {
  [key: string]: unknown;
}

export interface ClientLike {
  request?(method: string, params?: Record<string, unknown>): Promise<unknown>;
  sendRequest?(
    method: string,
    params?: Record<string, unknown>,
  ): Promise<unknown>;
  on?(event: string, listener: (...args: any[]) => void): void;
  off?(event: string, listener: (...args: any[]) => void): void;
  removeListener?(event: string, listener: (...args: any[]) => void): void;
}

export interface TranslatorLike {
  translate(event: unknown): StandardSessionEvent | null;
}

/**
 * 在界面层和 PythonKernelClient 之间适配会话请求与事件。
 */
export class KernelBridge {
  public readonly client: ClientLike;
  public readonly translator: TranslatorLike;

  constructor(client: ClientLike, translator?: TranslatorLike) {
    this.client = client;
    this.translator = translator ?? new EventTranslator();
  }

  private async call<T = RpcResponseData>(
    method: string,
    params: Record<string, unknown> = {},
  ): Promise<T> {
    if (typeof this.client.request === "function") {
      return (await this.client.request(method, params)) as T;
    }
    if (typeof this.client.sendRequest === "function") {
      return (await this.client.sendRequest(method, params)) as T;
    }
    throw new Error(
      "KernelBridge: Provided client must implement request() or sendRequest().",
    );
  }

  public async prompt(
    text: MessageContent,
    options?: PromptOptions,
  ): Promise<RpcResponseData> {
    if (typeof (this.client as any).prompt === "function") {
      return (this.client as any).prompt(text, options);
    }
    const params: Record<string, unknown> = {
      ...(typeof text === "string" ? { text } : { message: text }),
      ...(options || {}),
    };
    return this.call<RpcResponseData>("prompt", params);
  }

  public async abort(): Promise<RpcResponseData> {
    if (typeof (this.client as any).abort === "function") {
      return (this.client as any).abort();
    }
    return this.call<RpcResponseData>("abort", {});
  }

  public replyToPermission(
    request: Pick<PermissionRequestEvent, "run_id" | "tool_call_id">,
    decision: PermissionDecision,
  ): Promise<{ accepted: boolean }> {
    return this.call("permission_reply", {
      run_id: request.run_id,
      tool_call_id: request.tool_call_id,
      decision,
    });
  }

  public async steer(text: MessageContent): Promise<RpcResponseData> {
    if (typeof (this.client as any).steer === "function") {
      return (this.client as any).steer(text);
    }
    return this.call<RpcResponseData>("steer", { message: text });
  }

  public async followUp(text: MessageContent): Promise<RpcResponseData> {
    if (typeof (this.client as any).followup === "function") {
      return (this.client as any).followup(text);
    }
    if (typeof (this.client as any).followUp === "function") {
      return (this.client as any).followUp(text);
    }
    return this.call<RpcResponseData>("followup", { message: text });
  }

  public async clearQueue(): Promise<RpcResponseData> {
    if (typeof (this.client as any).clearQueue === "function") {
      return (this.client as any).clearQueue();
    }
    return this.call<RpcResponseData>("clear_queue", {});
  }

  public async listModels(
    options: Record<string, unknown> = {},
  ): Promise<RpcResponseData> {
    return this.call<RpcResponseData>("models_list", options);
  }

  public async switchModel(
    model: string,
    provider?: string,
  ): Promise<RpcResponseData> {
    const params: Record<string, unknown> = { model };
    if (provider !== undefined) {
      params.provider = provider;
    }
    return this.call<RpcResponseData>("model_switch", params);
  }

  public async listSessions(
    options: Record<string, unknown> = {},
  ): Promise<{ sessions: SessionInfo[] }> {
    return this.call("session_list", options);
  }

  public async resumeSession(sessionId: string): Promise<SessionHistory> {
    return this.call("session_resume", {
      session_id: sessionId,
    });
  }

  public async deleteSession(sessionId: string): Promise<RpcResponseData> {
    return this.call<RpcResponseData>("session_delete", {
      session_id: sessionId,
    });
  }

  public async getSessionHistory(branchId?: string): Promise<SessionHistory> {
    return this.call("session_history", branchId === undefined ? {} : { branch_id: branchId });
  }

  public async newSession(
    options?: Record<string, unknown>,
  ): Promise<SessionHistory> {
    return this.call("session_new", options || {});
  }

  public async getTree(): Promise<SessionTree> {
    return this.call("session_tree", {});
  }

  public async getSessionStats(): Promise<RpcResponseData> {
    return this.call<RpcResponseData>("session_stats", {});
  }

  public async listBranches(): Promise<{ active_branch_id: string; branches: BranchInfo[] }> {
    return this.call("session_branch");
  }

  public async switchBranch(branchId: string): Promise<SessionHistory> {
    return this.call("session_branch", { branch_id: branchId });
  }

  public async forkSession(entryId: string, name?: string): Promise<{ branch: BranchInfo }> {
    return this.call("session_fork", { from_entry_id: entryId, name });
  }

  public async rewindSession(entryId: string): Promise<SessionHistory> {
    return this.call("session_rewind", { to_entry_id: entryId });
  }

  public async branchSession(nodeId: string): Promise<SessionHistory> {
    return this.rewindSession(nodeId);
  }

  public async setThinking(level: string): Promise<RpcResponseData> {
    return this.call<RpcResponseData>("thinking_set", { level });
  }

  public async login(provider: string, key: string): Promise<RpcResponseData> {
    return this.call<RpcResponseData>("login", { provider, key });
  }

  public async logout(provider: string): Promise<RpcResponseData> {
    return this.call<RpcResponseData>("auth_logout", { provider });
  }

  public async getSettings(): Promise<RpcResponseData> {
    return this.call<RpcResponseData>("settings_get", {});
  }

  public async setSetting(
    key: string,
    value: unknown,
  ): Promise<RpcResponseData> {
    return this.call<RpcResponseData>("settings_set", { key, value });
  }

  public subscribe(
    listener: (event: StandardSessionEvent) => void,
  ): () => void {
    const handler = (rawEvent: unknown) => {
      const translated = this.translator.translate(rawEvent);
      if (translated !== null && translated !== undefined) {
        listener(translated);
      }
    };

    if (typeof this.client.on === "function") {
      this.client.on("event", handler);
      this.client.on("notification", handler);
    }

    return () => {
      if (typeof this.client.off === "function") {
        this.client.off("event", handler);
        this.client.off("notification", handler);
      } else if (typeof this.client.removeListener === "function") {
        this.client.removeListener("event", handler);
        this.client.removeListener("notification", handler);
      }
    };
  }
}
