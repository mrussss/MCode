import { KernelBridge } from "./bridge/kernel-bridge.js";
import { PythonKernelClient, type PythonKernelClientOptions } from "./client.js";
import {
  BUILTIN_SLASH_COMMANDS,
  InteractiveMode,
  type InteractiveModeOptions,
} from "./interactive/interactive-mode.js";

export { BUILTIN_SLASH_COMMANDS };

export interface AppOptions extends InteractiveModeOptions, PythonKernelClientOptions {
  prompt?: string;
}

export class AgentApp {
  public readonly client: PythonKernelClient;
  public readonly bridge: KernelBridge;
  public readonly interactiveMode: InteractiveMode;
  private started = false;
  private stopping?: Promise<void>;

  constructor(public readonly options: AppOptions = {}) {
    this.client = new PythonKernelClient({
      ...options,
      // A flag without an ID opens the TUI picker. An ID is restored by initialize.
      resume: options.resume === true ? undefined : options.resume,
      continueSession: options.resume === true || options.continueSession,
    });
    this.bridge = new KernelBridge(this.client);
    this.interactiveMode = new InteractiveMode(this.bridge, options);

    this.interactiveMode.onExit = () => this.stop();
    this.client.on("error", (error: Error) => {
      if (this.started && !this.stopping) this.interactiveMode.appendErrorMessage(error);
    });
    this.client.on("exit", ({ code, signal }) => {
      if (this.started && !this.stopping) {
        void this.stop().then(() => {
          console.error(`MCode Python 内核意外退出 (${signal ?? code})。`);
          process.exitCode = 1;
        });
      }
    });
  }

  public async start(): Promise<void> {
    const result = await this.client.start();
    if (this.stopping) return;

    this.interactiveMode.setWorkspace(result.workspace);
    this.interactiveMode.currentModelName = result.model;
    this.interactiveMode.footer.update({
      modelName: result.model,
      providerName: result.provider,
      thinkingLevel: result.thinking_level ?? undefined,
    });
    this.interactiveMode.renderSessionHistory({ ...result, messages: result.messages ?? [] });
    if (result.permission_warning) this.interactiveMode.appendSystemNotice(result.permission_warning);

    this.interactiveMode.init();
    this.started = true;
    this.interactiveMode.start();

    if (this.options.resume === true) {
      await this.interactiveMode.handleSlashCommand("/resume");
    } else if (this.options.prompt) {
      await this.interactiveMode.handleUserInput(this.options.prompt);
    }
    this.interactiveMode.ui.requestRender();
  }

  public stop(): Promise<void> {
    this.stopping ??= this.shutdown();
    return this.stopping;
  }

  private async shutdown(): Promise<void> {
    try {
      if (this.started) this.interactiveMode.stop();
    } finally {
      await this.client.shutdown();
    }
  }
}
