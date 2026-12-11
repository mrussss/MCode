import { ChildProcess, spawn, spawnSync } from "node:child_process";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import * as readline from "node:readline";
import { EventEmitter } from "node:events";
import {
  AgentEvent,
  JsonRpcNotification,
  JsonRpcRequest,
  JsonRpcResponse,
  type BranchInfo,
  type MessageContent,
} from "./protocol.js";

const SHUTDOWN_GRACE_MS = 5_000;
const TERMINATE_GRACE_MS = 1_000;

async function within<T>(operation: Promise<T>, ms: number): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  try {
    return await Promise.race([
      operation,
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new Error("Python kernel shutdown timed out.")), ms);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

export interface SessionMessage {
  role: string;
  content: MessageContent;
  metadata?: {
    tool_calls?: Array<{
      id: string;
      name?: string;
      args?: Record<string, unknown>;
      function?: {
        name: string;
        arguments: string | Record<string, unknown>;
      };
      [key: string]: unknown;
    }>;
    tool_call_id?: string;
    is_error?: boolean;
    tool_name?: string;
    thinking?: string;
    reasoning_content?: string;
    [key: string]: unknown;
  };
}

export type CodingPermissionMode = "review" | "autonomous";
export type ThinkingLevel = "none" | "low" | "high" | "max";

export interface InitializeResult {
  status: string;
  workspace: string;
  model: string;
  provider?: string;
  thinking_level?: ThinkingLevel | null;
  mode: CodingPermissionMode;
  permission_warning?: string;
  session_id?: string;
  session_file?: string;
  session_name?: string;
  branch?: BranchInfo;
  debug?: boolean;
  messages?: SessionMessage[];
}

export interface PythonKernelClientOptions {
  workspace?: string;
  model?: string;
  mode?: CodingPermissionMode;
  pythonExecutable?: string;
  /** 包含 Python 后端项目和 src/ 目录的路径。 */
  pythonProject?: string;
  continueSession?: boolean;
  resume?: string | boolean;
  sessionName?: string;
  thinking?: string;
  noSession?: boolean;
  enableTasks?: boolean;
  contextWindow?: number;
  maxOutputTokens?: number;
  newSession?: boolean;
  debug?: boolean;
}

export class PythonKernelClient extends EventEmitter {
  private child: ChildProcess | null = null;
  private nextId = 1;
  private initialization: Promise<InitializeResult> | null = null;
  private pendingRequests = new Map<
    number | string,
    { resolve: (value: unknown) => void; reject: (error: Error) => void }
  >();
  private activeEventCallback: ((event: AgentEvent) => void) | null = null;
  private rl: readline.Interface | null = null;
  private closing: Promise<void> | null = null;

  constructor(public readonly options: PythonKernelClientOptions = {}) {
    super();
  }

  public async start(): Promise<InitializeResult> {
    if (this.closing) await this.closing;
    if (this.initialization) {
      return this.initialization;
    }

    const workspace = path.resolve(this.options.workspace || process.cwd());
    const __dirname = path.dirname(fileURLToPath(import.meta.url));
    const repoRoot = path.resolve(__dirname, "../..");
    const pythonProject = path.resolve(
      this.options.pythonProject ?? path.join(repoRoot, "python"),
    );

    const { cmd, args } = this.resolvePythonCommand(pythonProject);

    const pythonPath =
      path.join(pythonProject, "src") +
      (process.env.PYTHONPATH ? path.delimiter + process.env.PYTHONPATH : "");

    const child = spawn(cmd, args, {
      stdio: ["pipe", "pipe", "inherit"],
      cwd: pythonProject,
      windowsHide: true,
      env: {
        ...process.env,
        PYTHONPATH: pythonPath,
        PYTHONIOENCODING: "utf-8",
        PYTHONUTF8: "1",
      },
    });

    this.child = child;
    if (!child.stdout || !child.stdin) {
      throw new Error(
        "Failed to initialize stdin/stdout pipes for Python kernel.",
      );
    }

    child.stdin.on("error", (err: Error) => {
      if (this.child !== child) return;
      this.rejectRequests(err);
      if (!this.closing && this.listenerCount("error")) this.emit("error", err);
    });

    this.rl = readline.createInterface({
      input: child.stdout,
      terminal: false,
    });

    this.rl.on("line", (line: string) => {
      if (this.child === child) this.handleLine(line);
    });

    child.once("close", (code: number | null, signal: string | null) => {
      if (this.child !== child) return;
      this.detach(child, new Error(`Python kernel ended with code ${code}, signal ${signal}`));
      this.emit("exit", { code, signal });
    });

    child.on("error", (err: Error) => {
      if (this.child !== child) return;
      const error = new Error(
        `无法启动 Python 内核 (${cmd}): ${err.message}。\n` +
          "请确认 uv 可用，或使用已安装 MCode 依赖的 Python 3.15 解释器。",
      );
      this.rejectRequests(error);
      if (!this.closing && this.listenerCount("error")) this.emit("error", error);
    });

    // 初始化内核
    this.initialization = this.sendRequest<InitializeResult>("initialize", {
      workspace,
      model: this.options.model,
      mode: this.options.mode || "review",
      continue_session: this.options.continueSession,
      resume: this.options.resume,
      name: this.options.sessionName,
      thinking: this.options.thinking,
      no_session: this.options.noSession,
      enable_tasks: this.options.enableTasks,
      new_session: this.options.newSession,
      context_window: this.options.contextWindow,
      max_output_tokens: this.options.maxOutputTokens,
      debug: this.options.debug || false,
    }).catch(async (error: unknown) => {
      if (this.child === child) await this.shutdown();
      throw error;
    });
    return this.initialization;
  }

  private resolvePythonCommand(
    pythonProject: string,
  ): {
    cmd: string;
    args: string[];
  } {
    const rpcArgs = ["-m", "mcode.harness.rpc"];
    const pythonPath = [path.join(pythonProject, "src"), process.env.PYTHONPATH]
      .filter(Boolean).join(path.delimiter);
    const probe = (cmd: string): string | undefined => {
      const result = spawnSync(cmd, ["-c", [
        "import sys",
        "if sys.version_info[:2] != (3, 15) or sys.version_info.releaselevel != 'final':",
        "    sys.exit(f'需要 Python 3.15，当前为 {sys.version.split()[0]}')",
        "import mcode.harness.rpc",
      ].join("\n")], {
        cwd: pythonProject,
        env: { ...process.env, PYTHONPATH: pythonPath, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
        encoding: "utf-8",
        timeout: 10_000,
      });
      if (result.status === 0) return undefined;
      return result.error?.message || result.stderr?.trim().split("\n").at(-1) ||
        `解释器探测失败 (${result.signal ?? result.status})`;
    };

    const explicit = this.options.pythonExecutable;
    if (explicit !== undefined) {
      const cmd = explicit.includes(path.sep) ? path.resolve(explicit) : explicit;
      const error = probe(cmd);
      if (error) throw new Error(`MCode 无法使用指定的 Python 解释器 ${explicit}：${error}`);
      return { cmd, args: rpcArgs };
    }

    const uv = spawnSync("uv", ["--version"], { stdio: "ignore", timeout: 5_000 });
    if (uv.status === 0) {
      return {
        cmd: "uv",
        args: ["run", "--project", pythonProject, "--python", "3.15", "python", ...rpcArgs],
      };
    }

    for (const cmd of [path.join(pythonProject, ".venv", "bin", "python"), "python3.15", "python3", "python"]) {
      if (probe(cmd) === undefined) return { cmd, args: rpcArgs };
    }
    throw new Error("MCode 找不到可用的 Python 3.15 环境。请使用 uv，或指定已安装 MCode 项目依赖的解释器。");
  }

  private handleLine(line: string): void {
    const trimmed = line.trim();
    if (!trimmed) {
      return;
    }

    try {
      const msg = JSON.parse(trimmed);
      if (
        "id" in msg &&
        (msg.result !== undefined || msg.error !== undefined)
      ) {
        // 处理 RPC 响应。
        const res = msg as JsonRpcResponse;
        const pending = this.pendingRequests.get(res.id);
        if (pending) {
          this.pendingRequests.delete(res.id);
          if (res.error) {
            pending.reject(Object.assign(new Error(res.error.message), {
              code: res.error.code,
              data: res.error.data,
            }));
          } else {
            pending.resolve(res.result);
          }
        }
      } else if (msg.method === "event") {
        // 处理 RPC 事件通知。
        const notif = msg as JsonRpcNotification;
        // Python RPC 适配器按 AgentEvent 的协议格式序列化 params。
        const event = notif.params as unknown as AgentEvent;
        this.emit("event", event);
        if (this.activeEventCallback) {
          this.activeEventCallback(event);
        }
      }
    } catch {
      // 忽略无法解析的格式
    }
  }

  public async sendRequest<T = unknown>(
    method: string,
    params?: Record<string, unknown>,
  ): Promise<T> {
    const stdin = this.child?.stdin;
    if (!stdin?.writable) {
      throw new Error("Python kernel is not running.");
    }

    const id = this.nextId++;
    const req: JsonRpcRequest = {
      jsonrpc: "2.0",
      id,
      request_id: id,
      method,
      params,
    };
    const line = JSON.stringify(req) + "\n";

    return new Promise<T>((resolve, reject) => {
      this.pendingRequests.set(id, {
        resolve: (val) => resolve(val as T),
        reject,
      });

      const failed = (error?: Error | null) => {
        if (error && this.pendingRequests.delete(id)) reject(error);
      };
      try {
        stdin.write(line, failed);
      } catch (error) {
        failed(error instanceof Error ? error : new Error(String(error)));
      }
    });
  }

  public async prompt(
    text: MessageContent,
    onEventOrOptions?: ((event: AgentEvent) => void) | Record<string, unknown>,
  ): Promise<Record<string, unknown>> {
    const callback = typeof onEventOrOptions === "function" && !this.activeEventCallback
      ? onEventOrOptions : null;
    if (callback) {
      this.activeEventCallback = callback;
    }
    const params: Record<string, unknown> = typeof text === "string" ? { text } : { message: text };
    if (
      onEventOrOptions &&
      typeof onEventOrOptions === "object" &&
      typeof onEventOrOptions !== "function"
    ) {
      Object.assign(params, onEventOrOptions);
    }
    try {
      return await this.sendRequest("prompt", params);
    } finally {
      if (callback) {
        this.activeEventCallback = null;
      }
    }
  }

  public steer(message: MessageContent): Promise<Record<string, unknown>> {
    return this.sendRequest("steer", { message });
  }

  public followup(message: MessageContent): Promise<Record<string, unknown>> {
    return this.sendRequest("followup", { message });
  }

  public abort(): Promise<Record<string, unknown>> {
    return this.sendRequest("abort");
  }

  public clearQueue(): Promise<Record<string, unknown>> {
    return this.sendRequest("clear_queue");
  }

  public shutdown(): Promise<void> {
    this.closing ??= this.stopChild().finally(() => {
      this.closing = null;
    });
    return this.closing;
  }

  private rejectRequests(error: Error): void {
    for (const { reject } of this.pendingRequests.values()) reject(error);
    this.pendingRequests.clear();
  }

  private detach(child: ChildProcess, error: Error): void {
    if (this.child !== child) return;
    this.child = null;
    this.initialization = null;
    this.rl?.close();
    this.rl = null;
    this.rejectRequests(error);
  }

  private async stopChild(): Promise<void> {
    const child = this.child;
    if (!child) return;
    const closed = new Promise<void>((resolve) => child.once("close", () => resolve()));
    try {
      await within(this.sendRequest("shutdown"), SHUTDOWN_GRACE_MS);
    } catch {
      // RPC 发送失败或到期时，继续关闭管道并回收子进程。
    }
    child.stdin?.end();
    try {
      await within(closed, TERMINATE_GRACE_MS);
    } catch {
      child.kill();
      try {
        await within(closed, TERMINATE_GRACE_MS);
      } catch {
        child.kill("SIGKILL");
      }
    } finally {
      this.detach(child, new Error("Python kernel was shut down."));
      child.stdout?.destroy();
      child.stdin?.destroy();
      child.unref();
    }
  }
}
