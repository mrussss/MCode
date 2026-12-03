import { spawn } from "node:child_process";
import { getNativeClipboard, type SlashCommand } from "@earendil-works/pi-tui";
import { theme } from "../theme/theme.js";
import type { InteractiveMode } from "./interactive-mode.js";

export const BUILTIN_SLASH_COMMANDS: SlashCommand[] = [
  { name: "help", description: "查看可用命令" },
  { name: "clear", description: "清空屏幕中的聊天记录" },
  { name: "new", description: "开启空白会话", argumentHint: "[title]" },
  { name: "resume", description: "选择或恢复历史会话", argumentHint: "[session_id]" },
  { name: "session", description: "查看会话统计或恢复会话", argumentHint: "[session_id]" },
  { name: "tree", description: "查看会话树，选择节点回退" },
  { name: "branch", description: "列出或切换分支", argumentHint: "[branch_id]" },
  { name: "fork", description: "从历史节点创建并切换分支", argumentHint: "[entry_id]" },
  { name: "model", description: "指定模型", argumentHint: "<model_name>" },
  { name: "thinking", description: "查看或切换 DeepSeek 思考等级", argumentHint: "[off|low|high|max]" },
  { name: "theme", description: "切换终端配色" },
  { name: "steer", description: "向当前任务注入指令", argumentHint: "<instruction>" },
  { name: "followup", description: "排队追加后续提问", argumentHint: "<instruction>" },
  { name: "abort", description: "取消当前任务" },
  { name: "copy", description: "复制上一条智能体回复" },
  { name: "hotkeys", description: "查看快捷键" },
  { name: "quit", description: "退出 MCode" },
  { name: "exit", description: "退出 MCode" },
];

type SlashCommandContext = InteractiveMode;
type SlashCommandHandler = (mode: SlashCommandContext, args: string) => Promise<void> | void;

const MUTATION_COMMANDS = new Set(["clear", "new", "resume", "session", "tree", "branch", "fork", "model", "thinking", "theme"]);

function handleClear(mode: SlashCommandContext): void {
  mode.chatContainer.clear();
  mode.latestAssistantMessage = undefined;
  mode.ui.requestRender();
}

function handleHelp(mode: SlashCommandContext): void {
  mode.appendSystemNotice(
    "可用命令列表：\n" +
      BUILTIN_SLASH_COMMANDS.map(
        (c) => `  /${c.name.padEnd(12)} - ${c.description}`,
      ).join("\n"),
  );
}

async function handleModel(mode: SlashCommandContext, args: string): Promise<void> {
  if (!args) throw new Error("用法 /model <模型名称>");
  const result = await mode.bridge.switchModel(args);
  mode.currentModelName = result.model;
  mode.footer.update({
    modelName: result.model,
    providerName: result.provider,
    thinkingLevel: result.thinking_level ?? undefined,
  });
  mode.appendSystemNotice(`已切换模型 · ${result.model}`);
}

async function handleThinking(mode: SlashCommandContext, args: string): Promise<void> {
  const { thinking_level } = await mode.bridge.setThinking(args || undefined);
  if (thinking_level === null) {
    mode.appendSystemNotice("当前供应商未接入思考等级设置。");
    return;
  }
  mode.footer.update({ thinkingLevel: thinking_level });
  const label = thinking_level === "none" ? "off" : thinking_level;
  mode.appendSystemNotice(`${args ? "已切换思考等级" : "当前思考等级"} · ${label}`);
}

async function handleResume(mode: SlashCommandContext, args: string): Promise<void> {
  if (!args) {
    mode.showSessionSelector();
    return;
  }
  const history = await mode.bridge.resumeSession(args);
  mode.renderSessionHistory(history, `已恢复会话 · ${history.session_name || args}`);
}

async function handleSession(mode: SlashCommandContext, args: string): Promise<void> {
  if (args) {
    await handleResume(mode, args);
    return;
  }
  const stats = await mode.bridge.getSessionStats();
  mode.appendSystemNotice([
    `会话 · ${mode.footer.getSessionName() || mode.sessionId}`,
    `消息 ${stats.messages} · 历史条目 ${stats.entries} · 压缩 ${stats.compactions}`,
  ].join("\n"));
}

async function handleNew(mode: SlashCommandContext, args: string): Promise<void> {
  const history = await mode.bridge.newSession(args ? { title: args } : undefined);
  mode.footer.update({ inputTokens: 0, outputTokens: 0, totalTokens: 0, contextTokens: 0 });
  mode.renderSessionHistory(history, `已开启会话 · ${history.session_name || history.session_id}`);
}

async function handleFork(mode: SlashCommandContext, args: string): Promise<void> {
  if (!args) {
    await mode.showForkSelector();
    return;
  }
  const { branch } = await mode.bridge.forkSession(args);
  const history = await mode.bridge.switchBranch(branch.branch_id);
  mode.renderSessionHistory(history, `已创建并切换至分支 · ${branch.name}`);
}

async function handleBranch(mode: SlashCommandContext, args: string): Promise<void> {
  if (args) {
    const history = await mode.bridge.switchBranch(args);
    mode.renderSessionHistory(history, `已切换分支 · ${history.branch?.name || args}`);
    return;
  }
  const { active_branch_id, branches } = await mode.bridge.listBranches();
  mode.appendSystemNotice(branches.map((branch) =>
    `${branch.branch_id === active_branch_id ? "* " : "  "}${branch.name}  ${branch.branch_id}`).join("\n"));
}

async function handleCopy(mode: SlashCommandContext): Promise<void> {
  const target = mode.currentStreamingAssistant || mode.latestAssistantMessage;
  const text = target?.getContentText();
  if (!text) throw new Error("当前暂无智能体消息可供复制。");
  const clipboard = getNativeClipboard();
  if (clipboard?.setText) {
    await clipboard.setText(text);
  } else {
    const command = process.platform === "darwin" ? "pbcopy" : process.env.WAYLAND_DISPLAY ? "wl-copy" : "xclip";
    const args = command === "xclip" ? ["-selection", "clipboard"] : [];
    await new Promise<void>((resolve, reject) => {
      const child = spawn(command, args, { stdio: ["pipe", "ignore", "ignore"] });
      child.on("error", reject);
      child.stdin.on("error", reject);
      child.on("close", (code) => code === 0 ? resolve() : reject(new Error(`${command} 退出码 ${code}`)));
      child.stdin.end(text);
    });
  }
  mode.appendSystemNotice("已复制最后一条智能体回复。");
}

function handleHotkeys(mode: SlashCommandContext): void {
  mode.appendSystemNotice([
    theme.bold("快捷键"),
    "  Enter          提交输入。执行中提交会进入 Steering 队列",
    "  Ctrl+Q         排队追问",
    "  Alt+Q/Alt+Up   召回待发消息",
    "  Ctrl+O         展开或折叠思考与工具结果",
    "  Ctrl+V         粘贴剪贴板图片",
    "  Esc            取消当前任务或关闭选择器",
    "  Ctrl+C         中断任务、清空输入或退出",
    "  Ctrl+D         输入为空时退出",
    "  /              显示命令补全",
  ].join("\n"));
}

const COMMAND_DISPATCH: Record<string, SlashCommandHandler> = {
  clear: handleClear,
  help: handleHelp,
  model: handleModel,
  thinking: handleThinking,
  session: handleSession,
  resume: handleResume,
  theme: (mode) => mode.showThemeSelector(),
  tree: (mode) => mode.showTreeSelector(),
  new: handleNew,
  fork: handleFork,
  branch: handleBranch,
  steer: (mode, args) => {
    if (!args) throw new Error("用法 /steer <指令>");
    return mode.queueMessage("steer", args);
  },
  followup: (mode, args) => {
    if (!args) throw new Error("用法 /followup <指令>");
    return mode.queueMessage("followup", args);
  },
  abort: (mode) => mode.abort(true),
  copy: handleCopy,
  hotkeys: handleHotkeys,
  quit: (mode) => mode.handleExit(),
  exit: (mode) => mode.handleExit(),
};

/**
 * 执行斜杠命令的主分发入口。
 */
export async function executeSlashCommand(mode: SlashCommandContext, input: string): Promise<void> {
  const parts = input.slice(1).trim().split(/\s+/);
  const cmd = (parts[0] || "").toLowerCase();
  const args = parts.slice(1).join(" ").trim();

  if (mode.isBusy && MUTATION_COMMANDS.has(cmd)) {
    mode.appendErrorMessage(`当前智能体正在执行中，无法执行 /${cmd} 操作。`);
    return;
  }

  const handler = Object.hasOwn(COMMAND_DISPATCH, cmd) ? COMMAND_DISPATCH[cmd] : undefined;
  if (!handler) {
    mode.appendErrorMessage(`未知命令 /${cmd}，输入 /help 查看可用命令。`);
    return;
  }

  try {
    await handler(mode, args);
  } catch (error) {
    mode.appendErrorMessage(error);
  }
}
